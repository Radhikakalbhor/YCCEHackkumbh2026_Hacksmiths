"""Forecast features (§3.4). Every feature for origin t uses only panel data with date <= t.

Known-in-advance inputs are limited to calendar terms and CLIMATOLOGY (fit on train) — never observed future
rainfall / ET / temperature, for any horizon.
Station-agnostic: the target is the change depth(t+h) - depth(t); levels enter as anomalies/differences.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

LAGS = [1, 2, 3, 7, 14, 30, 60, 90, 180, 365]
ROLL = [7, 30, 90]
RAIN_ACC = [7, 30, 90, 180]
SEQ_LEN = 90


def _circ_smooth(v: np.ndarray, w: int = 31) -> np.ndarray:
    k = np.ones(w) / w
    pad = np.concatenate([v[-w:], v, v[:w]])
    return np.convolve(pad, k, mode="same")[w:-w]


def _doy_clim(dates: pd.Series, vals: pd.Series, min_n: int = 2) -> np.ndarray | None:
    doy = np.clip(dates.dt.dayofyear.to_numpy() - 1, 0, 364)
    v = vals.to_numpy(dtype=float)
    ok = np.isfinite(v)
    if ok.sum() < 120:
        return None
    s = np.bincount(doy[ok], weights=v[ok], minlength=365)
    n = np.bincount(doy[ok], minlength=365)
    m = np.where(n >= 1, s / np.maximum(n, 1), np.nan)
    m = pd.Series(m).interpolate(limit_direction="both").to_numpy()
    if n.sum() < min_n * 120:
        return None
    return _circ_smooth(m)


class FeatureBuilder:
    """fit() learns climatologies / SPI stats from TRAIN rows only; transform() is causal per origin."""

    def __init__(self, horizons: dict[str, int], neighbors: dict[str, list[str]] | None = None):
        self.horizons = horizons
        self.neighbors = neighbors or {}
        self.depth_clim: dict[str, np.ndarray] = {}
        self.rain_clim: dict[str, np.ndarray] = {}
        self.global_rain_clim: np.ndarray | None = None
        self.spi: dict[tuple, tuple[float, float]] = {}
        self.depth_mean: dict[str, float] = {}
        self.fitted_until: pd.Timestamp | None = None

    # ------------------------------------------------------------------ fit (train only)
    def fit(self, panel: pd.DataFrame, train_end: pd.Timestamp) -> "FeatureBuilder":
        tr = panel[panel.date <= train_end]
        self.fitted_until = train_end
        rc_all = []
        for sid, g in tr.groupby("station_id"):
            c = _doy_clim(g.date, g.depth)
            if c is not None:
                self.depth_clim[sid] = c
            self.depth_mean[sid] = float(g.depth.mean())
            if "rainfall_mm" in g and g.rainfall_mm.notna().sum() > 120:
                rc = _doy_clim(g.date, g.rainfall_mm)
                if rc is not None:
                    self.rain_clim[sid] = rc
                    rc_all.append(rc)
            if "rainfall_mm" in g:
                r = g.set_index("date").rainfall_mm
                for w in (30, 90):
                    acc = np.log1p(r.rolling(w, min_periods=w // 2).sum())
                    for mth, a in acc.groupby(acc.index.month):
                        a = a.dropna()
                        if len(a) > 10:
                            self.spi[(sid, w, mth)] = (float(a.mean()), float(a.std() + 1e-6))
        if rc_all:
            self.global_rain_clim = np.mean(rc_all, axis=0)
        return self

    # ------------------------------------------------------------------ helpers
    def _rain_clim(self, sid):
        return self.rain_clim.get(sid, self.global_rain_clim)

    @staticmethod
    def _clim_window_sum(clim: np.ndarray, doy0: np.ndarray, h: int) -> np.ndarray:
        cs = np.concatenate([[0.0], np.cumsum(np.tile(clim, 3))])
        start = doy0 + 1                      # strictly after the origin: (t, t+h]
        return cs[start + h] - cs[start]

    # ------------------------------------------------------------------ transform
    def station_frame(self, panel: pd.DataFrame, sid: str) -> pd.DataFrame:
        g = panel[panel.station_id == sid].set_index("date").sort_index()
        y = g["depth"].astype(float)
        yf = y.ffill()
        f = pd.DataFrame(index=g.index)
        f["station_id"] = sid
        f["observed"] = y.notna().astype(float)
        f["days_since_obs"] = (~y.notna()).groupby(y.notna().cumsum()).cumsum().astype(float)
        f["depth_now"] = yf
        for L in LAGS:
            f[f"d_lag{L}"] = yf - yf.shift(L)                   # change over the past L days
        for w in ROLL:
            r = yf.rolling(w, min_periods=max(2, w // 3))
            f[f"roll_mean{w}_dev"] = yf - r.mean()
            f[f"roll_std{w}"] = r.std()
            f[f"roll_range{w}"] = r.max() - r.min()
        f["dep_from_station_mean"] = yf - self.depth_mean.get(sid, np.nan)
        doy = np.clip(g.index.dayofyear.to_numpy() - 1, 0, 364)
        f["doy_sin"], f["doy_cos"] = np.sin(2 * np.pi * doy / 365.25), np.cos(2 * np.pi * doy / 365.25)
        clim = self.depth_clim.get(sid)
        f["has_clim"] = float(clim is not None)
        f["clim_anom"] = yf - clim[doy] if clim is not None else np.nan
        for name, h in self.horizons.items():
            td = (doy + h) % 365
            f[f"clim_change_{name}"] = clim[td] - clim[doy] if clim is not None else np.nan
            f[f"tdoy_sin_{name}"] = np.sin(2 * np.pi * td / 365.25)
            f[f"tdoy_cos_{name}"] = np.cos(2 * np.pi * td / 365.25)
            rc = self._rain_clim(sid)
            f[f"rain_clim_next_{name}"] = self._clim_window_sum(rc, doy, h) if rc is not None else np.nan
        if "rainfall_mm" in g:
            r = g["rainfall_mm"]
            for w in RAIN_ACC:
                f[f"rain_{w}d"] = r.rolling(w, min_periods=w // 2).sum()
            rc = self._rain_clim(sid)
            if rc is not None:
                f["rain_90d_anom"] = f["rain_90d"] - pd.Series(rc[doy], index=g.index).rolling(90, min_periods=45).sum()
            for w in (30, 90):
                acc = np.log1p(r.rolling(w, min_periods=w // 2).sum())
                mu_sd = [self.spi.get((sid, w, m), (np.nan, np.nan)) for m in g.index.month]
                mu, sd = np.array(mu_sd).T
                f[f"spi{w}_proxy"] = (acc.to_numpy() - mu) / sd
        for col in ("et_mm", "temp_c"):
            if col in g:
                for w in (7, 30):
                    f[f"{col}_{w}d"] = g[col].rolling(w, min_periods=w // 2).mean()
        return f

    def neighbor_frame(self, panel: pd.DataFrame, sid: str, index: pd.DatetimeIndex) -> pd.DataFrame:
        nb = [n for n in self.neighbors.get(sid, []) if n in set(panel.station_id)]
        out = pd.DataFrame(index=index)
        out["nb_count"] = float(len(nb))
        if not nb:
            out["nb_anom"] = np.nan
            out["nb_chg30"] = np.nan
            return out
        anoms, chg = [], []
        for n in nb:
            s = panel[panel.station_id == n].set_index("date")["depth"].reindex(index).ffill()
            anoms.append(s - self.depth_mean.get(n, np.nan))
            chg.append(s - s.shift(30))
        out["nb_anom"] = pd.concat(anoms, axis=1).mean(axis=1)
        out["nb_chg30"] = pd.concat(chg, axis=1).mean(axis=1)
        return out

    def transform(self, panel: pd.DataFrame, static: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Returns (X, Y). X index = (station_id, origin date); Y = target deltas per horizon (NaN if unknown)."""
        Xs, Ys = [], []
        for sid in panel.station_id.unique():
            f = self.station_frame(panel, sid)
            f = f.join(self.neighbor_frame(panel, sid, f.index))
            if static is not None and sid in static.index:
                for c, v in static.loc[sid].items():
                    f[f"static_{c}"] = v
            y = panel[panel.station_id == sid].set_index("date")["depth"].sort_index()
            Y = pd.DataFrame({name: y.shift(-h) - y.ffill() for name, h in self.horizons.items()}, index=f.index)
            f = f[f["observed"] > 0]                            # an origin needs a validated reading
            Xs.append(f.reset_index().rename(columns={"index": "date"}))
            Ys.append(Y.loc[f.index].reset_index(drop=True))
        X = pd.concat(Xs, ignore_index=True)
        Y = pd.concat(Ys, ignore_index=True)
        X["feature_max_ts"] = X["date"]                          # by construction: only data <= origin
        return X, Y

    def sequences(self, panel: pd.DataFrame, X: pd.DataFrame, seq_len: int = SEQ_LEN) -> np.ndarray:
        """GRU encoder input for each X row: last `seq_len` days up to and including the origin.
        Channels: depth - depth(origin), log1p(rain), observed mask."""
        out = np.zeros((len(X), seq_len, 3), dtype=np.float32)
        for sid, rows in X.groupby("station_id").groups.items():
            g = panel[panel.station_id == sid].set_index("date").sort_index()
            y = g["depth"].ffill().to_numpy(dtype=float)
            obs = g["depth"].notna().to_numpy(dtype=float)
            rain = np.log1p(g["rainfall_mm"].fillna(0).to_numpy(dtype=float)) if "rainfall_mm" in g else np.zeros(len(g))
            pos = g.index.get_indexer(pd.DatetimeIndex(X.loc[rows, "date"]))
            for r, p in zip(rows, pos):
                lo = p - seq_len + 1
                sl = slice(max(0, lo), p + 1)
                w = len(range(*sl.indices(len(g))))
                out[r, seq_len - w:, 0] = np.nan_to_num(y[sl] - y[p])
                out[r, seq_len - w:, 1] = rain[sl]
                out[r, seq_len - w:, 2] = obs[sl]
        return out


FEATURE_EXCLUDE = {"station_id", "date", "feature_max_ts", "depth_now"}


def feature_columns(X: pd.DataFrame) -> list[str]:
    return [c for c in X.columns if c not in FEATURE_EXCLUDE]
