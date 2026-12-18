"""Evidence-fusion features (§3.2) per reading, station-normalized so the model is station-agnostic.

Three groups:
  CAUSAL   uses readings <= i                       -> provisional decision at time i
  POST     uses readings i+1 .. i+k (k = confirm)    -> confirmed decision emitted at time i+k
  NEIGHBOR neighbor stations' readings <= i (prov) / <= i+k (confirmed); NaN when there are no neighbors
Nothing ever looks beyond i+k, so the confirmed label for i is final at i+k (tests/test_no_leakage.py).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend import config
from backend.qc.engine import LayerResult
from backend.qc.stats import EPS_M

CAUSAL = ["dz", "hampel_z", "stl_z", "iforest_score", "log_var_ratio", "flat_days", "gap_days", "rate_ratio",
          "l1_range", "l1_unit_jump", "cusum_pos", "cusum_neg", "ph_up", "ph_down", "slope7", "slope7_z",
          "slope_plaus", "health", "ac1", "rain_anom", "has_rain", "observed", "dev"]
POST = ["p_dev", "p_persist", "p_revert", "p_slope", "p_slope_plaus", "p_sign_cons", "p_dz_absmax", "p_flat_days",
        "p_gap_any", "p_cusum", "p_log_var", "p_ac1", "p_stl_absmax", "p_rate_ratio_max"]
NEIGHBOR = ["has_nb", "nb_count", "nb_slope7_med", "nb_slope7_z_med", "nb_slope_diff", "nb_corr", "nb_dev_med"]
PROV_FEATURES = CAUSAL + NEIGHBOR
CONF_FEATURES = CAUSAL + POST + NEIGHBOR


def _per_day(cadence_s: int) -> int:
    return max(1, int(round(86400 / cadence_s)))


def base_series(res: LayerResult) -> pd.DataFrame:
    """Per-station robust baselines and slopes (all causal)."""
    g, l1, l2 = res.grid, res.l1, res.l2
    pd_ = _per_day(res.cadence_s)
    ws, wl = max(8, 2 * pd_), max(30, 30 * pd_)
    y = g["y"].astype(float)
    lmed = y.rolling(ws, min_periods=3).median().shift(1)
    scale = (1.4826 * (y - lmed).abs().rolling(wl, min_periods=5).median().shift(1)).clip(lower=EPS_M)
    yf = y.ffill()
    w7 = 7 * pd_
    slope7 = (yf - yf.shift(w7)) / 7.0                                          # m/day over the last week
    s_med = slope7.rolling(90 * pd_, min_periods=w7).median().shift(w7)
    s_mad = (slope7 - s_med).abs().rolling(90 * pd_, min_periods=w7).median().shift(w7)
    slope7_z = (slope7 - s_med) / (1.4826 * s_mad).clip(lower=0.002)
    dy = l2["dy"]
    return pd.DataFrame({"y": y, "lmed": lmed, "scale": scale, "slope7": slope7, "slope7_z": slope7_z,
                         "dev": (y - lmed) / scale, "dy": dy})


def causal_features(res: LayerResult, b: pd.DataFrame) -> pd.DataFrame:
    g, l1, l2 = res.grid, res.l1, res.l2
    pd_ = _per_day(res.cadence_s)
    ws, wl = max(8, 2 * pd_), max(30, 30 * pd_)
    f = pd.DataFrame(index=g.index)
    for c in ("dz", "hampel_z", "stl_z"):
        f[c] = l2[c].clip(-100, 100)
    f["iforest_score"] = res.l3["iforest_score"] if res.l3 is not None else np.nan
    f["log_var_ratio"] = np.log10(l2["var_ratio"].clip(lower=1e-4))
    f["flat_days"] = l1["flat_run"] / pd_
    f["gap_days"] = l1["gap_run"] / pd_
    f["rate_ratio"] = (l1["rate_m_per_h"] / config.MAX_RATE_M_PER_H).clip(upper=100)
    f["l1_range"] = l1["l1_range"].astype(float)
    f["l1_unit_jump"] = l1["l1_unit_jump"].astype(float)
    for c in ("cusum_pos", "cusum_neg", "ph_up", "ph_down"):
        f[c] = l2[c]
    f["slope7"] = b["slope7"].clip(-5, 5)
    f["slope7_z"] = b["slope7_z"].clip(-100, 100)
    f["slope_plaus"] = (b["slope7"] / (config.MAX_DEPLETION_RATE_M_PER_H * 24)).clip(-50, 50)
    hard = (l1["l1_rate"] | l1["l1_flatline"] | l1["l1_range"] | l1["l1_unit_jump"]).astype(float)
    f["health"] = hard.rolling(wl, min_periods=1).mean().shift(ws)              # prior-fault history
    f["ac1"] = b["dy"].rolling(2 * ws, min_periods=6).corr(b["dy"].shift(1))
    rain = g["rainfall_mm"]
    if rain.notna().mean() > 0.5:
        r30 = rain.fillna(0).rolling(30 * pd_, min_periods=7 * pd_).sum()
        ref = r30.rolling(365 * pd_, min_periods=60 * pd_).mean().shift(1)
        f["rain_anom"] = ((r30 - ref) / (ref + 10.0)).clip(-5, 5)
        f["has_rain"] = 1.0
    else:
        f["rain_anom"] = np.nan
        f["has_rain"] = 0.0
    f["observed"] = g["observed"].astype(float)
    f["dev"] = b["dev"].clip(-100, 100)
    return f


def post_features(res: LayerResult, b: pd.DataFrame, k: int) -> pd.DataFrame:
    l1, l2 = res.l1, res.l2
    pd_ = _per_day(res.cadence_s)
    y, base, sc = b["y"], b["lmed"], b["scale"]
    P = np.column_stack([y.shift(-j).to_numpy() for j in range(1, k + 1)])     # readings i+1..i+k
    devs = (P - base.to_numpy()[:, None]) / sc.to_numpy()[:, None]
    f = pd.DataFrame(index=y.index)
    import warnings
    with np.errstate(all="ignore"):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            dev_i = b["dev"].to_numpy()
            p_dev = np.nanmedian(devs, axis=1)
            f["p_dev"] = np.clip(p_dev, -100, 100)
            f["p_persist"] = np.clip(p_dev * np.sign(dev_i) / (np.abs(dev_i) + 1.0), -5, 5)
            f["p_revert"] = np.nanmean(np.where(np.isnan(devs), np.nan, np.abs(devs) < 3), axis=1)
            W = np.column_stack([y.to_numpy()] + [P[:, j] for j in range(k)])   # window i..i+k
            j = np.arange(k + 1, dtype=float)
            m = ~np.isnan(W)
            jm = np.where(m, j, np.nan)
            jbar = np.nanmean(jm, axis=1, keepdims=True)
            ybar = np.nanmean(W, axis=1, keepdims=True)
            num = np.nansum((jm - jbar) * (W - ybar), axis=1)
            den = np.nansum((jm - jbar) ** 2, axis=1)
            slope = np.where(den > 0, num / den, np.nan) * pd_                    # m/day
            f["p_slope"] = np.clip(slope, -20, 20)
            f["p_slope_plaus"] = np.clip(slope / (config.MAX_DEPLETION_RATE_M_PER_H * 24), -100, 100)
            dW = np.diff(W, axis=1)
            tot = np.sign(W[:, -1] - W[:, 0])
            f["p_sign_cons"] = np.nanmean(np.where(np.isnan(dW), np.nan, np.sign(dW) == tot[:, None]), axis=1)
            dz = np.column_stack([l2["dz"].shift(-jj).to_numpy() for jj in range(1, k + 1)])
            f["p_dz_absmax"] = np.clip(np.nanmax(np.abs(dz), axis=1), 0, 100)
            stl = np.column_stack([l2["stl_z"].shift(-jj).to_numpy() for jj in range(1, k + 1)])
            f["p_stl_absmax"] = np.clip(np.nanmax(np.abs(stl), axis=1), 0, 100)
            rr = np.column_stack([l1["rate_m_per_h"].shift(-jj).to_numpy() for jj in range(1, k + 1)])
            f["p_rate_ratio_max"] = np.clip(np.nanmax(rr, axis=1) / config.MAX_RATE_M_PER_H, 0, 100)
    f["p_flat_days"] = l1["flat_run"].shift(-k) / pd_
    obs = res.grid["observed"]
    f["p_gap_any"] = pd.concat([~obs.shift(-jj, fill_value=True) for jj in range(1, k + 1)], axis=1).any(axis=1) \
        .astype(float)
    f["p_cusum"] = l2[["cusum_pos", "cusum_neg"]].max(axis=1).shift(-k)
    f["p_log_var"] = np.log10(l2["var_ratio"].clip(lower=1e-4)).shift(-k)
    f["p_ac1"] = b["dy"].rolling(k + 4, min_periods=4).corr(b["dy"].shift(1)).shift(-k)
    # positions whose post window extends past the data end are undecidable here
    f.iloc[max(0, len(f) - k):] = np.nan
    return f


def neighbor_features(res: LayerResult, b: pd.DataFrame, nbrs: list[tuple[LayerResult, pd.DataFrame]],
                      shift: int) -> pd.DataFrame:
    """Neighbor evidence evaluated at i+shift (shift=0 provisional, shift=k confirmed)."""
    idx = res.grid.index
    f = pd.DataFrame(np.nan, index=idx, columns=NEIGHBOR)
    f["has_nb"] = 0.0
    f["nb_count"] = 0.0
    if not nbrs:
        return f
    pd_ = _per_day(res.cadence_s)
    ws = max(8, 2 * pd_)
    left = pd.DataFrame({"ts": res.grid["ts"]}).reset_index()
    tol = pd.Timedelta(seconds=res.cadence_s / 2)
    s7, s7z, dyn, devn = [], [], [], []
    for nres, nb in nbrs:
        right = pd.DataFrame({"ts": nres.grid["ts"], "s7": nb["slope7"].to_numpy(), "s7z": nb["slope7_z"].to_numpy(),
                              "dy": nb["dy"].to_numpy(), "dev": nb["dev"].to_numpy()})
        m = pd.merge_asof(left.sort_values("ts"), right.sort_values("ts"), on="ts", direction="backward",
                          tolerance=tol).set_index("index").reindex(idx)
        s7.append(m["s7"]), s7z.append(m["s7z"]), dyn.append(m["dy"]), devn.append(m["dev"])
    S7, S7Z, DY, DEV = (pd.concat(x, axis=1) for x in (s7, s7z, dyn, devn))
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        cnt = S7.notna().sum(axis=1).astype(float)
        nb_s7 = S7.median(axis=1)
        nb_dy = DY.median(axis=1)
        out = pd.DataFrame(index=idx)
        out["has_nb"] = (cnt > 0).astype(float)
        out["nb_count"] = cnt
        out["nb_slope7_med"] = nb_s7.clip(-5, 5)
        out["nb_slope7_z_med"] = S7Z.median(axis=1).clip(-100, 100)
        out["nb_slope_diff"] = (b["slope7"] - nb_s7).clip(-5, 5)
        out["nb_corr"] = b["dy"].rolling(4 * ws, min_periods=8).corr(nb_dy)
        out["nb_dev_med"] = DEV.median(axis=1).clip(-100, 100)
    if shift:
        out = out.shift(-shift)
        out[["has_nb", "nb_count"]] = out[["has_nb", "nb_count"]].fillna(0.0)
    return out[NEIGHBOR]


def evidence(res: LayerResult, nbr_results: list[LayerResult], k: int = config.CONFIRM_K) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (provisional_features, confirmed_features) indexed by grid position."""
    b = base_series(res)
    nb = [(r, base_series(r)) for r in nbr_results]
    c = causal_features(res, b)
    prov = pd.concat([c, neighbor_features(res, b, nb, 0)], axis=1)[PROV_FEATURES]
    conf = pd.concat([c, post_features(res, b, k), neighbor_features(res, b, nb, k)], axis=1)[CONF_FEATURES]
    return prov.astype(float), conf.astype(float)
