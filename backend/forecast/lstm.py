"""Multivariate PyTorch LSTM model for groundwater depth forecasting.

Reuses NeerSetu's existing PostgreSQL/SQLite tables (``stations``, ``readings_clean``,
``readings_raw``, ``weather_recent``, ``rainwater_interventions``) and hydrological
metrics (``backend.forecast.metrics``).

Scientific & honesty guarantees:
- Preprocessing (imputation + StandardScaler) is fit strictly on the chronological
  TRAINING split to prevent future data leakage.
- Only QC-validated readings (``NORMAL`` / ``TRUE_DEPLETION``, ``provisional=False``)
  are used when training on real station data.
- Missing weather/extraction/intervention features are handled transparently with
  explicit availability metadata — never fabricated.
- Explicit ``demo_mode=True`` uses deterministic synthetic data strictly tagged
  ``provenance='simulated'`` and is never saved or served as real measurements.
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from sklearn.metrics import r2_score
from sklearn.preprocessing import StandardScaler
from torch.utils.data import DataLoader, TensorDataset

from backend import config
from backend.forecast.metrics import conformal_q, kge, mae, nse, rmse, skill

LSTM_DIR = config.MODELS_DIR / "forecast" / "lstm"
DEFAULT_SEQ_LEN = 30
DEFAULT_MAX_HORIZON = 30
MIN_DAYS_FOR_TRAINING = 120
FEATURE_COLUMNS = (
    "depth_m",
    "rain_mm",
    "tmax_c",
    "tmin_c",
    "et0_mm",
    "soil_moisture_0_7cm",
    "sin_doy",
    "cos_doy",
    "intervention_active",
)


# --------------------------------------------------------------------------- model
class GroundwaterLSTM(nn.Module):
    """Stacked multivariate LSTM encoder predicting multi-step depth changes Δ(t+1..t+H)."""

    def __init__(
        self,
        n_features: int,
        horizon_days: int = DEFAULT_MAX_HORIZON,
        hidden_size: int = 48,
        num_layers: int = 2,
        dropout: float = 0.2,
    ):
        super().__init__()
        self.n_features = n_features
        self.horizon_days = horizon_days
        self.hidden_size = hidden_size
        self.num_layers = num_layers
        self.dropout_rate = dropout

        self.lstm = nn.LSTM(
            input_size=n_features,
            hidden_size=hidden_size,
            num_layers=num_layers,
            batch_first=True,
            dropout=dropout if num_layers > 1 else 0.0,
        )
        self.dropout = nn.Dropout(dropout)
        self.head = nn.Linear(hidden_size, horizon_days)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out, _ = self.lstm(x)
        last = out[:, -1, :]
        return self.head(self.dropout(last))


# --------------------------------------------------------------------------- data loading
def list_eligible_stations(conn, min_days: int = MIN_DAYS_FOR_TRAINING) -> list[dict[str, Any]]:
    """Return real monitoring stations with QC-validated daily depth counts and eligibility."""
    df = pd.read_sql_query(
        "SELECT s.station_id, s.name, s.district, s.state, s.lat, s.lon, s.resolution, "
        "MIN(c.ts) AS min_ts, MAX(c.ts) AS max_ts, COUNT(c.ts) AS raw_valid_rows "
        "FROM stations s LEFT JOIN readings_clean c "
        "ON c.station_id=s.station_id AND c.label IN ('NORMAL','TRUE_DEPLETION') AND NOT c.provisional "
        "WHERE s.resolution != 'seasonal' OR s.resolution IS NULL "
        "GROUP BY s.station_id, s.name, s.district, s.state, s.lat, s.lon, s.resolution "
        "ORDER BY COUNT(c.ts) DESC, s.station_id",
        conn,
    )
    out: list[dict[str, Any]] = []
    for r in df.to_dict(orient="records"):
        n_rows = int(r["raw_valid_rows"] or 0)
        span_days = 0
        has_dates = pd.notna(r["min_ts"]) and pd.notna(r["max_ts"])
        if has_dates:
            t0 = pd.to_datetime(r["min_ts"], utc=True, format="ISO8601")
            t1 = pd.to_datetime(r["max_ts"], utc=True, format="ISO8601")
            span_days = int((t1 - t0).days) + 1
        out.append({
            "station_id": r["station_id"],
            "name": r["name"] or r["station_id"],
            "district": r["district"] or "Unassigned",
            "state": r["state"] or "Unknown",
            "lat": float(r["lat"]) if pd.notna(r["lat"]) else None,
            "lon": float(r["lon"]) if pd.notna(r["lon"]) else None,
            "valid_readings": n_rows,
            "span_days": span_days,
            "min_date": str(r["min_ts"])[:10] if has_dates else None,
            "max_date": str(r["max_ts"])[:10] if has_dates else None,
            "eligible": n_rows >= min_days and span_days >= min_days,
        })
    return out


def _add_causal_depth_features(df: pd.DataFrame) -> pd.DataFrame:
    """Add strictly causal depth dynamics features (never look ahead)."""
    d = df["depth_m"].astype(float)
    df["depth_diff1"] = d.diff(1).fillna(0.0)
    df["depth_diff7"] = d.diff(7).fillna(0.0)
    roll30 = d.rolling(30, min_periods=1).mean()
    df["depth_anom30"] = (d - roll30).fillna(0.0)
    return df


def _add_seasonal_encoding(df: pd.DataFrame) -> pd.DataFrame:
    doy = df.index.dayofyear.to_numpy(dtype=float)
    df["sin_doy"] = np.sin(2.0 * np.pi * doy / 365.25)
    df["cos_doy"] = np.cos(2.0 * np.pi * doy / 365.25)
    return df


def load_station_daily_dataframe(conn, station_id: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Build clean, deduplicated, daily multivariate frame for one real station.

    Never fabricates missing weather values: absent covariates stay NaN until
    train-only median imputation inside ``preprocess_and_window()``.
    """
    clean = pd.read_sql_query(
        "SELECT ts, value_raw_m, value_clean_m, label, provisional "
        "FROM readings_clean WHERE station_id=%s "
        "AND label IN ('NORMAL','TRUE_DEPLETION') AND NOT provisional ORDER BY ts",
        conn,
        params=(station_id,),
    )
    if clean.empty:
        return pd.DataFrame(), {"station_id": station_id, "available": False, "reason": "No QC-validated readings"}

    clean["ts"] = pd.to_datetime(clean["ts"], utc=True, format="ISO8601")
    clean = clean.drop_duplicates(subset=["ts"], keep="last").sort_values("ts")
    clean["depth_m"] = clean["value_clean_m"].combine_first(clean["value_raw_m"]).astype(float)
    clean = clean.dropna(subset=["depth_m"])
    if clean.empty:
        return pd.DataFrame(), {"station_id": station_id, "available": False, "reason": "All readings are NaN"}

    daily = clean.set_index("ts")[["depth_m"]].resample("1D").mean()
    daily.index = daily.index.normalize()
    daily["observed_depth"] = daily["depth_m"].notna()

    # Causal short-gap forward fill only (max 7 days); never backward-fill future values!
    daily["depth_m"] = daily["depth_m"].ffill(limit=7)

    # Optional rainfall from station gauge (readings_raw)
    rain_available = False
    raw_rain = pd.read_sql_query(
        "SELECT ts, rainfall_mm FROM readings_raw WHERE station_id=%s AND rainfall_mm IS NOT NULL ORDER BY ts",
        conn,
        params=(station_id,),
    )
    if not raw_rain.empty:
        raw_rain["ts"] = pd.to_datetime(raw_rain["ts"], utc=True, format="ISO8601")
        r_day = raw_rain.set_index("ts")["rainfall_mm"].astype(float).resample("1D").sum(min_count=1)
        r_day.index = r_day.index.normalize()
        daily["rain_mm"] = r_day.reindex(daily.index)
        rain_available = bool(daily["rain_mm"].notna().any())
    else:
        daily["rain_mm"] = np.nan

    # Optional weather covariates from weather_recent (real IMD / Open-Meteo rows when linked)
    for col in ("tmax_c", "tmin_c", "et0_mm", "soil_moisture_0_7cm"):
        daily[col] = np.nan
    weather_available = False
    try:
        w_cell = conn.execute(
            "SELECT cell_id FROM weather_station_cell WHERE station_id=%s LIMIT 1",
            (station_id,),
        ).fetchone()
        if w_cell is not None:
            w_df = pd.read_sql_query(
                "SELECT date, rain_mm, tmax_c, tmin_c, et0_mm, soil_moisture_0_7cm "
                "FROM weather_recent WHERE cell_id=%s ORDER BY date",
                conn,
                params=(w_cell[0],),
            )
            if not w_df.empty:
                w_df["date"] = pd.to_datetime(w_df["date"], utc=True).dt.normalize()
                w_df = w_df.drop_duplicates(subset=["date"], keep="last").set_index("date")
                if not rain_available and "rain_mm" in w_df:
                    daily["rain_mm"] = w_df["rain_mm"].astype(float).reindex(daily.index)
                    rain_available = bool(daily["rain_mm"].notna().any())
                for col in ("tmax_c", "tmin_c", "et0_mm", "soil_moisture_0_7cm"):
                    if col in w_df:
                        daily[col] = w_df[col].astype(float).reindex(daily.index)
                weather_available = True
    except Exception:
        pass

    # Optional recharge intervention active flag from rainwater_interventions
    daily["intervention_active"] = 0.0
    intervention_count = 0
    try:
        iv_rows = conn.execute(
            "SELECT i.install_date FROM rainwater_interventions i "
            "JOIN rainwater_intervention_stations l ON l.intervention_id=i.id "
            "WHERE l.station_id=%s AND i.install_date IS NOT NULL",
            (station_id,),
        ).fetchall()
        for (inst_date,) in iv_rows:
            if inst_date:
                t_inst = pd.Timestamp(inst_date)
                t_inst = t_inst.tz_localize("UTC") if t_inst.tzinfo is None else t_inst.tz_convert("UTC")
                daily.loc[daily.index >= t_inst.normalize(), "intervention_active"] = 1.0
                intervention_count += 1
    except Exception:
        pass

    daily = _add_seasonal_encoding(daily)
    daily["station_id"] = station_id
    meta = {
        "station_id": station_id,
        "available": True,
        "n_days": int(len(daily)),
        "observed_days": int(daily["observed_depth"].sum()),
        "min_date": daily.index.min().strftime("%Y-%m-%d"),
        "max_date": daily.index.max().strftime("%Y-%m-%d"),
        "has_rainfall": rain_available,
        "has_weather_covariates": weather_available,
        "linked_interventions": intervention_count,
        "extraction_data_available": False,
        "provenance": "measured",
    }
    return daily, meta


def generate_demo_series(n_days: int = 730, seed: int = 42) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Deterministic synthetic series for explicit DEMO MODE ONLY (never treated as real)."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2023-01-01", periods=n_days, freq="D", tz="UTC")
    doy = idx.dayofyear.to_numpy(dtype=float)
    # Realistic monsoon rainfall pulse (Jun-Sep)
    rain = np.where((doy >= 155) & (doy <= 275), rng.gamma(shape=1.6, scale=7.5, size=n_days), rng.exponential(0.3, size=n_days))
    rain = np.round(rain, 2)
    tmax = 33.0 + 7.5 * np.sin(2.0 * np.pi * (doy - 50) / 365.25) + rng.normal(0, 1.1, size=n_days)
    tmin = tmax - 11.0 + rng.normal(0, 0.8, size=n_days)
    et0 = np.clip(3.2 + 0.18 * (tmax - 28.0) + rng.normal(0, 0.3, size=n_days), 1.0, 9.5)
    sm = np.clip(0.18 + 0.012 * pd.Series(rain).rolling(10, min_periods=1).mean().to_numpy(), 0.08, 0.45)

    # Depth (m bgl): deepens in dry summer, recovers following monsoon rainfall + slow secular depletion
    depth = np.zeros(n_days, dtype=float)
    depth[0] = 10.5
    iv_active = (idx >= pd.Timestamp("2024-06-01", tz="UTC")).astype(float)
    for t in range(1, n_days):
        recharge = 0.0085 * rain[t - 1]
        pumping = 0.038 + 0.0018 * max(0.0, tmax[t] - 32.0)
        iv_effect = -0.006 * iv_active[t]
        depth[t] = max(2.0, depth[t - 1] + pumping - recharge + iv_effect + rng.normal(0, 0.025))

    df = pd.DataFrame({
        "depth_m": depth,
        "rain_mm": rain,
        "tmax_c": tmax,
        "tmin_c": tmin,
        "et0_mm": et0,
        "soil_moisture_0_7cm": sm,
        "intervention_active": iv_active,
        "observed_depth": True,
        "station_id": "DEMO_SYNTH_01",
    }, index=idx)
    df = _add_seasonal_encoding(df)
    meta = {
        "station_id": "DEMO_SYNTH_01",
        "available": True,
        "n_days": n_days,
        "observed_days": n_days,
        "min_date": idx.min().strftime("%Y-%m-%d"),
        "max_date": idx.max().strftime("%Y-%m-%d"),
        "has_rainfall": True,
        "has_weather_covariates": True,
        "linked_interventions": 1,
        "extraction_data_available": False,
        "provenance": "simulated",
    }
    return df, meta


# --------------------------------------------------------------------------- windowing (leakage-safe)
def _build_windows(
    X_scaled: np.ndarray,
    depth_raw: np.ndarray,
    dates: pd.DatetimeIndex,
    station_id: str,
    seq_len: int,
    horizon_days: int,
    split_tag: np.ndarray | None = None,
):
    """Build sliding windows predicting Δ = depth(t+1..t+H) - depth(t).

    If ``split_tag`` is supplied, only windows whose FULL target span [t+1..t+H]
    stays inside the same split as origin t are kept (strict zero leakage).
    """
    n = len(depth_raw)
    xs, ys, base_d, origin_dates, sids = [], [], [], [], []
    for t in range(seq_len - 1, n - horizon_days):
        seq = X_scaled[t - seq_len + 1 : t + 1]
        if not np.isfinite(seq).all():
            continue
        tgt = depth_raw[t + 1 : t + 1 + horizon_days] - depth_raw[t]
        if not np.isfinite(depth_raw[t]) or not np.isfinite(tgt).all():
            continue
        if split_tag is not None:
            if not (split_tag[t] == split_tag[t + horizon_days]):
                continue
        xs.append(seq)
        ys.append(tgt)
        base_d.append(depth_raw[t])
        origin_dates.append(dates[t].strftime("%Y-%m-%d"))
        sids.append(station_id)
    if not xs:
        return (
            np.empty((0, seq_len, X_scaled.shape[1]), dtype=np.float32),
            np.empty((0, horizon_days), dtype=np.float32),
            np.empty((0,), dtype=np.float32),
            [],
            [],
        )
    return (
        np.asarray(xs, dtype=np.float32),
        np.asarray(ys, dtype=np.float32),
        np.asarray(base_d, dtype=np.float32),
        origin_dates,
        sids,
    )


def _fit_train_preprocessors(train_dfs: list[pd.DataFrame], feat_cols: tuple[str, ...]) -> tuple[dict[str, float], StandardScaler]:
    """Fit median imputers & StandardScaler STRICTLY on training rows."""
    cat = pd.concat([d[list(feat_cols)] for d in train_dfs], axis=0)
    medians: dict[str, float] = {}
    for c in feat_cols:
        col_vals = pd.to_numeric(cat[c], errors="coerce")
        med = float(col_vals.median()) if col_vals.notna().any() else 0.0
        medians[c] = med if math.isfinite(med) else 0.0
    filled = cat.copy()
    for c in feat_cols:
        filled[c] = pd.to_numeric(filled[c], errors="coerce").fillna(medians[c])
    scaler = StandardScaler().fit(filled.to_numpy(dtype=np.float64))
    return medians, scaler


def _transform_features(df: pd.DataFrame, feat_cols: tuple[str, ...], medians: dict[str, float], scaler: StandardScaler) -> np.ndarray:
    sub = pd.DataFrame(index=df.index)
    for c in feat_cols:
        vals = pd.to_numeric(df[c], errors="coerce") if c in df else pd.Series(np.nan, index=df.index)
        sub[c] = vals.fillna(medians[c])
    return scaler.transform(sub.to_numpy(dtype=np.float64)).astype(np.float32)


def _eval_horizon(y_true_level: np.ndarray, y_pred_level: np.ndarray, y_persist_level: np.ndarray) -> dict[str, Any]:
    ok = np.isfinite(y_true_level) & np.isfinite(y_pred_level)
    if ok.sum() < 2:
        return {"mae": None, "rmse": None, "r2": None, "nse": None, "kge": None, "skill_vs_persistence": None, "n": int(ok.sum())}
    yt, yp, yr = y_true_level[ok], y_pred_level[ok], y_persist_level[ok]
    r2_val = float(r2_score(yt, yp)) if np.std(yt) > 0 else None
    return {
        "mae": round(mae(yt, yp), 4),
        "rmse": round(rmse(yt, yp), 4),
        "r2": round(r2_val, 4) if r2_val is not None else None,
        "nse": round(nse(yt, yp), 4) if math.isfinite(nse(yt, yp)) else None,
        "kge": round(kge(yt, yp), 4) if math.isfinite(kge(yt, yp)) else None,
        "skill_vs_persistence": round(skill(yt, yp, yr), 4) if math.isfinite(skill(yt, yp, yr)) else None,
        "n": int(ok.sum()),
    }


# --------------------------------------------------------------------------- training
def train_lstm(
    conn=None,
    *,
    station_ids: list[str] | None = None,
    seq_len: int = DEFAULT_SEQ_LEN,
    horizon_days: int = DEFAULT_MAX_HORIZON,
    hidden_size: int = 48,
    num_layers: int = 2,
    dropout: float = 0.2,
    epochs: int = 22,
    batch_size: int = 64,
    lr: float = 2e-3,
    seed: int = 42,
    demo_mode: bool = False,
    save_dir: Path | None = None,
) -> dict[str, Any]:
    """Train multivariate LSTM strictly chronologically on real data (or explicit demo_mode)."""
    t0 = time.perf_counter()
    torch.manual_seed(seed)
    np.random.seed(seed)

    series_list: list[tuple[str, pd.DataFrame, dict[str, Any]]] = []
    if demo_mode:
        df_demo, m_demo = generate_demo_series(n_days=900, seed=seed)
        series_list.append(("DEMO_SYNTH_01", df_demo, m_demo))
    else:
        if conn is None:
            raise ValueError("Database connection required for real-data LSTM training.")
        eligible = list_eligible_stations(conn, min_days=max(MIN_DAYS_FOR_TRAINING, seq_len + horizon_days + 40))
        wanted = set(station_ids) if station_ids else None
        for st in eligible:
            if not st["eligible"]:
                continue
            if wanted and st["station_id"] not in wanted:
                continue
            df_s, m_s = load_station_daily_dataframe(conn, st["station_id"])
            if len(df_s) >= (seq_len + horizon_days + 40):
                series_list.append((st["station_id"], df_s, m_s))

    if not series_list:
        raise ValueError("Insufficient real QC-validated DWLR data to train LSTM (need >= 120 daily readings per station).")

    # Chronological 70 / 15 / 15 split per station BEFORE fitting any scaler or imputer
    train_dfs, val_dfs, test_dfs = [], [], []
    split_records: list[tuple[str, pd.DataFrame, np.ndarray]] = []
    for sid, df_s, _ in series_list:
        n = len(df_s)
        i_tr = int(n * 0.70)
        i_va = int(n * 0.85)
        tags = np.zeros(n, dtype=np.int8)
        tags[i_tr:i_va] = 1
        tags[i_va:] = 2
        train_dfs.append(df_s.iloc[:i_tr])
        val_dfs.append(df_s.iloc[i_tr:i_va])
        test_dfs.append(df_s.iloc[i_va:])
        split_records.append((sid, df_s, tags))

    medians, scaler = _fit_train_preprocessors(train_dfs, FEATURE_COLUMNS)

    X_tr_l, y_tr_l, b_tr_l = [], [], []
    X_va_l, y_va_l, b_va_l = [], [], []
    X_te_l, y_te_l, b_te_l, d_te_l, s_te_l = [], [], [], [], []

    for sid, df_s, tags in split_records:
        X_sc = _transform_features(df_s, FEATURE_COLUMNS, medians, scaler)
        d_raw = df_s["depth_m"].to_numpy(dtype=np.float32)
        for tag_id, bucket_x, bucket_y, bucket_b in ((0, X_tr_l, y_tr_l, b_tr_l), (1, X_va_l, y_va_l, b_va_l)):
            # Build windows strictly confined to tag_id
            mask_idx = np.where(tags == tag_id)[0]
            if len(mask_idx) < seq_len + horizon_days:
                continue
            lo, hi = int(mask_idx[0]), int(mask_idx[-1]) + 1
            xw, yw, bw, _, _ = _build_windows(X_sc[lo:hi], d_raw[lo:hi], df_s.index[lo:hi], sid, seq_len, horizon_days)
            if len(xw):
                bucket_x.append(xw); bucket_y.append(yw); bucket_b.append(bw)
        # Test windows allowed to look back into end of validation (causal history), target strictly in test!
        te_mask = np.where(tags == 2)[0]
        if len(te_mask) >= horizon_days + 2:
            lo = max(0, int(te_mask[0]) - seq_len + 1)
            hi = int(te_mask[-1]) + 1
            sub_tags = np.where(tags[lo:hi] == 2, 2, 1)
            # Build test samples only when origin t >= te_mask[0]
            xw_all, yw_all, bw_all, dw_all, sw_all = _build_windows(
                X_sc[lo:hi], d_raw[lo:hi], df_s.index[lo:hi], sid, seq_len, horizon_days
            )
            test_start_str = df_s.index[int(te_mask[0])].strftime("%Y-%m-%d")
            keep = [i for i, dt_s in enumerate(dw_all) if dt_s >= test_start_str]
            if keep:
                X_te_l.append(xw_all[keep])
                y_te_l.append(yw_all[keep])
                b_te_l.append(bw_all[keep])
                d_te_l.extend([dw_all[i] for i in keep])
                s_te_l.extend([sw_all[i] for i in keep])

    if not X_tr_l or not X_va_l or not X_te_l:
        raise ValueError("Not enough contiguous daily sequences after chronological 70/15/15 split.")

    X_tr = np.concatenate(X_tr_l, axis=0)
    y_tr = np.concatenate(y_tr_l, axis=0)
    X_va = np.concatenate(X_va_l, axis=0)
    y_va = np.concatenate(y_va_l, axis=0)
    b_va = np.concatenate(b_va_l, axis=0)
    X_te = np.concatenate(X_te_l, axis=0)
    y_te = np.concatenate(y_te_l, axis=0)
    b_te = np.concatenate(b_te_l, axis=0)

    y_mu = float(np.mean(y_tr))
    y_sd = float(np.std(y_tr))
    if not math.isfinite(y_sd) or y_sd < 1e-6:
        y_sd = 1.0
    y_tr_n = ((y_tr - y_mu) / y_sd).astype(np.float32)

    model = GroundwaterLSTM(
        n_features=len(FEATURE_COLUMNS),
        horizon_days=horizon_days,
        hidden_size=hidden_size,
        num_layers=num_layers,
        dropout=dropout,
    )
    opt = torch.optim.Adam(model.parameters(), lr=lr, weight_decay=1e-5)
    loss_fn = nn.SmoothL1Loss()

    loader = DataLoader(TensorDataset(torch.from_numpy(X_tr), torch.from_numpy(y_tr_n)), batch_size=batch_size, shuffle=True)
    va_x_t = torch.from_numpy(X_va)

    best_val_loss = float("inf")
    best_state = None
    history_loss: list[dict[str, float]] = []

    for ep in range(1, epochs + 1):
        model.train()
        tr_losses = []
        for bx, by in loader:
            opt.zero_grad()
            pred = model(bx)
            loss = loss_fn(pred, by)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            tr_losses.append(float(loss.item()))
        model.eval()
        with torch.no_grad():
            va_pred = model(va_x_t).numpy() * y_sd + y_mu
            va_mse = float(np.mean((va_pred - y_va) ** 2))
        history_loss.append({"epoch": ep, "train_smooth_l1": round(float(np.mean(tr_losses)), 5), "val_rmse_m": round(math.sqrt(va_mse), 4)})
        if va_mse < best_val_loss:
            best_val_loss = va_mse
            best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()

    # Split-conformal 90% half-width calibrated strictly on VALIDATION residuals
    with torch.no_grad():
        va_pred_delta = model(va_x_t).numpy() * y_sd + y_mu
        te_pred_delta = model(torch.from_numpy(X_te)).numpy() * y_sd + y_mu

    eval_horizons = [h for h in (1, 7, 14, 30) if h <= horizon_days]
    conformal_90: dict[str, float] = {}
    metrics_by_horizon: dict[str, dict[str, Any]] = {}
    for h in eval_horizons:
        idx = h - 1
        va_res = (b_va + y_va[:, idx]) - (b_va + va_pred_delta[:, idx])
        q90 = conformal_q(va_res, alpha=0.10)
        conformal_90[f"{h}d"] = round(float(q90), 4) if math.isfinite(q90) else 0.0

        yt_lvl = b_te + y_te[:, idx]
        yp_lvl = b_te + te_pred_delta[:, idx]
        yp_pers = b_te  # Persistence: depth(t+h) = depth(t)
        metrics_by_horizon[f"{h}d"] = {
            "lstm": _eval_horizon(yt_lvl, yp_lvl, yp_pers),
            "persistence": _eval_horizon(yt_lvl, yp_pers, yp_pers),
        }

    # Build sample test actual-vs-predicted lookup per station (for dashboard comparison chart)
    test_comparison: dict[str, list[dict[str, Any]]] = {}
    h_cmp = min(7, horizon_days) - 1
    for i in range(len(s_te_l)):
        sid = s_te_l[i]
        test_comparison.setdefault(sid, []).append({
            "origin_date": d_te_l[i],
            "horizon_days": h_cmp + 1,
            "actual_depth_m": round(float(b_te[i] + y_te[i, h_cmp]), 4),
            "predicted_depth_m": round(float(b_te[i] + te_pred_delta[i, h_cmp]), 4),
            "persistence_depth_m": round(float(b_te[i]), 4),
            "provenance": "simulated" if demo_mode else "measured",
        })

    provenance = "simulated" if demo_mode else "measured"
    out_dir = save_dir or (LSTM_DIR / "demo" if demo_mode else LSTM_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), out_dir / "lstm_model.pt")

    meta = {
        "framework": f"PyTorch {torch.__version__}",
        "architecture": {
            "type": "Stacked Multivariate LSTM (direct multi-step delta head)",
            "features": list(FEATURE_COLUMNS),
            "seq_len": seq_len,
            "horizon_days": horizon_days,
            "hidden_size": hidden_size,
            "num_layers": num_layers,
            "dropout": dropout,
        },
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "train_seconds": round(time.perf_counter() - t0, 2),
        "demo_mode": demo_mode,
        "provenance": provenance,
        "stations_trained": [sid for sid, _, _ in series_list],
        "n_train_sequences": int(len(X_tr)),
        "n_val_sequences": int(len(X_va)),
        "n_test_sequences": int(len(X_te)),
        "epochs": epochs,
        "best_val_rmse_m": round(math.sqrt(best_val_loss), 4),
        "conformal_90_halfwidth_m": conformal_90,
        "metrics": metrics_by_horizon,
        "training_curve": history_loss,
        "y_mu": y_mu,
        "y_sd": y_sd,
        "preprocessing": {
            "split": "chronological 70% train / 15% val / 15% test (zero leakage)",
            "scaler": "StandardScaler fit on train split only",
            "imputation": "causal ffill(limit=7) on depth + train-only median on missing covariates",
            "medians": medians,
        },
    }
    joblib.dump({"scaler": scaler, "medians": medians, "meta": meta, "test_comparison": test_comparison}, out_dir / "lstm_bundle.joblib")
    (out_dir / "lstm_report.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


# --------------------------------------------------------------------------- inference
def load_lstm_bundle(demo_mode: bool = False, model_dir: Path | None = None) -> tuple[GroundwaterLSTM, dict[str, Any]] | None:
    target = model_dir or (LSTM_DIR / "demo" if demo_mode else LSTM_DIR)
    pt = target / "lstm_model.pt"
    jb = target / "lstm_bundle.joblib"
    if not pt.exists() or not jb.exists():
        return None
    bundle = joblib.load(jb)
    arch = bundle["meta"]["architecture"]
    model = GroundwaterLSTM(
        n_features=len(arch["features"]),
        horizon_days=int(arch["horizon_days"]),
        hidden_size=int(arch["hidden_size"]),
        num_layers=int(arch["num_layers"]),
        dropout=float(arch["dropout"]),
    )
    model.load_state_dict(torch.load(pt, map_location="cpu", weights_only=True))
    model.eval()
    return model, bundle


def get_lstm_status(demo_mode: bool = False) -> dict[str, Any]:
    loaded = load_lstm_bundle(demo_mode=demo_mode)
    if loaded is None:
        return {
            "trained": False,
            "demo_mode": demo_mode,
            "message": f"No {'demo' if demo_mode else 'real-data'} LSTM model trained yet.",
        }
    _, bundle = loaded
    m = bundle["meta"]
    return {
        "trained": True,
        "demo_mode": bool(m["demo_mode"]),
        "provenance": m["provenance"],
        "trained_at": m["trained_at"],
        "framework": m["framework"],
        "architecture": m["architecture"],
        "stations_trained": m["stations_trained"],
        "n_train_sequences": m["n_train_sequences"],
        "n_val_sequences": m["n_val_sequences"],
        "n_test_sequences": m["n_test_sequences"],
        "best_val_rmse_m": m["best_val_rmse_m"],
        "conformal_90_halfwidth_m": m["conformal_90_halfwidth_m"],
        "metrics": m["metrics"],
    }


def predict_station_lstm(
    conn,
    station_id: str,
    *,
    horizon_days: int = 30,
    demo_mode: bool = False,
) -> dict[str, Any]:
    """Generate multi-step LSTM depth forecast, decline alert & RWH stress context."""
    loaded = load_lstm_bundle(demo_mode=demo_mode)
    if loaded is None:
        return {
            "available": False,
            "station_id": station_id,
            "demo_mode": demo_mode,
            "reason": f"LSTM model ({'demo' if demo_mode else 'real'}) is not trained yet. Run training first.",
        }
    model, bundle = loaded
    meta = bundle["meta"]
    arch = meta["architecture"]
    seq_len = int(arch["seq_len"])
    max_h = int(arch["horizon_days"])
    h_use = max(1, min(int(horizon_days), max_h))

    if demo_mode:
        df_s, s_meta = generate_demo_series(n_days=900, seed=42)
        station_id = "DEMO_SYNTH_01"
    else:
        df_s, s_meta = load_station_daily_dataframe(conn, station_id)

    if df_s.empty or len(df_s) < seq_len:
        return {
            "available": False,
            "station_id": station_id,
            "demo_mode": demo_mode,
            "provenance": s_meta.get("provenance", "measured"),
            "reason": f"Insufficient observed history for LSTM forecast (have {len(df_s)} days, need >= {seq_len}).",
        }

    X_sc = _transform_features(df_s, tuple(arch["features"]), bundle["medians"], bundle["scaler"])
    last_seq = X_sc[-seq_len:]
    if not np.isfinite(last_seq).all():
        return {
            "available": False,
            "station_id": station_id,
            "demo_mode": demo_mode,
            "reason": "Latest sequence window contains non-finite values.",
        }

    y_mu_arr = np.asarray(meta["y_mu"], dtype=np.float32)
    y_sd_arr = np.asarray(meta["y_sd"], dtype=np.float32)
    with torch.no_grad():
        pred_delta = model(torch.from_numpy(last_seq[None, :, :])).numpy()[0] * y_sd_arr + y_mu_arr

    current_depth = float(df_s["depth_m"].iloc[-1])
    last_date = df_s.index[-1]
    q_map = meta["conformal_90_halfwidth_m"]
    q_default = float(q_map.get("30d") or q_map.get("14d") or q_map.get("7d") or 0.0)

    def _band_for_day(d: int) -> float:
        if d <= 1 and "1d" in q_map:
            return float(q_map["1d"])
        if d <= 7 and "7d" in q_map:
            return float(q_map["7d"])
        if d <= 14 and "14d" in q_map:
            return float(q_map["14d"])
        return q_default

    forecast_points = []
    for d in range(1, h_use + 1):
        yhat = current_depth + float(pred_delta[d - 1])
        hw = _band_for_day(d)
        forecast_points.append({
            "day": d,
            "date": (last_date + pd.Timedelta(days=d)).strftime("%Y-%m-%d"),
            "predicted_depth_m": round(yhat, 4),
            "lo_90_m": round(yhat - hw, 4),
            "hi_90_m": round(yhat + hw, 4),
        })

    # Recent 90-day observed history for trend plotting
    hist_slice = df_s.iloc[-90:]
    historical_points = [
        {
            "date": idx.strftime("%Y-%m-%d"),
            "observed_depth_m": round(float(r["depth_m"]), 4) if np.isfinite(r["depth_m"]) else None,
            "rainfall_mm": round(float(r["rain_mm"]), 2) if np.isfinite(r["rain_mm"]) else None,
            "provenance": "simulated" if demo_mode else "measured",
        }
        for idx, r in hist_slice.iterrows()
    ]

    end_depth = forecast_points[-1]["predicted_depth_m"]
    delta_m = round(end_depth - current_depth, 4)
    # Groundwater decline alert (positive delta = water table deepening)
    if delta_m >= 1.0:
        decline_alert, stress_level = "Critical", "High Stress"
    elif delta_m >= 0.4:
        decline_alert, stress_level = "Warning", "Moderate Stress"
    elif delta_m >= 0.15:
        decline_alert, stress_level = "Watch", "Mild Deepening"
    else:
        decline_alert, stress_level = "Stable", "Stable / Recovering"

    cmp_rows = bundle.get("test_comparison", {}).get(station_id, [])

    # Rainwater harvesting link (formula calculator stays separate & physical!)
    rwh_context: dict[str, Any] = {
        "stress_level": stress_level,
        "linked_interventions": [],
        "recommendation": (
            "Predicted deepening indicates potential groundwater stress — prioritize roof-to-recharge "
            "screening (filter pit / recharge shaft) in the formula-based Rainwater Harvesting Planner."
            if delta_m >= 0.15
            else "Water table appears stable/recovering over the forecast horizon; maintain existing "
            "catchment filtration and monitor post-monsoon levels."
        ),
        "calculator_note": "Physical rainwater harvesting volumes remain formula-based (V = R × A × C / 1000); LSTM is used strictly for groundwater trend/stress context.",
    }
    if not demo_mode and conn is not None:
        try:
            iv_rows = conn.execute(
                "SELECT i.id, i.title, i.structure_type, i.status, i.install_date "
                "FROM rainwater_interventions i JOIN rainwater_intervention_stations l "
                "ON l.intervention_id=i.id WHERE l.station_id=%s ORDER BY i.id DESC",
                (station_id,),
            ).fetchall()
            rwh_context["linked_interventions"] = [
                {"id": int(r[0]), "title": r[1], "structure_type": r[2], "status": r[3], "install_date": r[4]}
                for r in iv_rows
            ]
        except Exception:
            pass

    return {
        "available": True,
        "station_id": station_id,
        "demo_mode": demo_mode,
        "provenance": "simulated" if demo_mode else "measured",
        "prediction_provenance": "simulated" if demo_mode else "estimated",
        "as_of_date": last_date.strftime("%Y-%m-%d"),
        "horizon_days": h_use,
        "current_observed_depth_m": round(current_depth, 4),
        "predicted_depth_m": round(end_depth, 4),
        "projected_change_m": delta_m,
        "decline_alert": decline_alert,
        "station_data_meta": s_meta,
        "forecast": forecast_points,
        "history": historical_points,
        "test_comparison": cmp_rows[-90:],
        "metrics": meta["metrics"],
        "conformal_90_halfwidth_m": meta["conformal_90_halfwidth_m"],
        "rainwater_context": rwh_context,
    }
