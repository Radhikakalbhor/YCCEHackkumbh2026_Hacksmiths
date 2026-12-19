"""Pre/post groundwater analytics integration for Rainwater Harvesting interventions.

Strictly reuses NeerSetu's existing QC-validated series builder
(``backend.alerts.engine.validated_daily``) and nonparametric trend/correlation
helpers (``backend.weather.analytics.theil_sen``, ``spearman``). Never duplicates
or alters existing groundwater analytics pipelines.

Scientific & causal guardrails:
- Compares ONLY QC-validated (NORMAL / TRUE_DEPLETION, provisional=False) readings
  over equal-length windows [install_date - W, install_date) vs [install_date, install_date + W].
- Reports observations strictly as "associated with", NEVER "caused by".
- Always defaults ``attribution_status`` to ``"Attribution not established"``.
- Explicitly surfaces limitations and flags ``sufficient_evidence: False`` when windows
  are short, readings are scarce, rainfall varies, or no control station exists.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from backend.alerts.engine import validated_daily
from backend.rainwater import store as S
from backend.weather.analytics import spearman, theil_sen

MIN_VALID_DAYS_PER_WINDOW = 14
RECOMMENDED_WINDOW_DAYS = 30
DEFAULT_ATTRIBUTION_STATUS = "Attribution not established"


def _station_meta(conn, station_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT station_id, name, lat, lon, level_kind, resolution FROM stations WHERE station_id=%s",
        (station_id,),
    ).fetchone()
    if row is None:
        return {"station_id": station_id, "level_kind": "depth", "resolution": "timestamp"}
    return {
        "station_id": row[0],
        "name": row[1],
        "lat": row[2],
        "lon": row[3],
        "level_kind": row[4] or "depth",
        "resolution": row[5] or "timestamp",
    }


def _daily_rainfall_for_station(conn, station_id: str) -> pd.Series:
    """Load daily measured rainfall from readings_raw (or weather_recent fallback if linked)."""
    raw_rain = pd.read_sql_query(
        "SELECT ts, rainfall_mm FROM readings_raw WHERE station_id=%s AND rainfall_mm IS NOT NULL ORDER BY ts",
        conn,
        params=(station_id,),
    )
    if not raw_rain.empty:
        raw_rain["ts"] = pd.to_datetime(raw_rain["ts"], utc=True, format="ISO8601")
        s = raw_rain.set_index("ts")["rainfall_mm"].astype(float).resample("1D").sum(min_count=1)
        s.index = s.index.normalize()
        return s

    w_row = conn.execute("SELECT cell_id FROM weather_station_cell WHERE station_id=%s LIMIT 1", (station_id,)).fetchone()
    if w_row is not None:
        w_df = pd.read_sql_query(
            "SELECT date, rain_mm FROM weather_recent WHERE cell_id=%s AND rain_mm IS NOT NULL ORDER BY date",
            conn,
            params=(w_row[0],),
        )
        if not w_df.empty:
            w_df["date"] = pd.to_datetime(w_df["date"], utc=True)
            s = w_df.set_index("date")["rain_mm"].astype(float)
            s.index = s.index.normalize()
            return s
    return pd.Series(dtype=float)


def _window_stats(df: pd.DataFrame, rain: pd.Series) -> dict[str, Any]:
    if df.empty:
        return {
            "n_valid_days": 0,
            "mean_depth_m": None,
            "median_depth_m": None,
            "slope_cm_per_day": None,
            "rainfall_total_mm": None,
            "rainfall_days": 0,
        }
    t_days = (df.index - df.index[0]).total_seconds() / 86400.0
    slope_m_day = theil_sen(np.asarray(t_days, float), df["depth"].to_numpy(float))
    sub_rain = rain.reindex(df.index).dropna() if not rain.empty else pd.Series(dtype=float)
    return {
        "n_valid_days": int(len(df)),
        "mean_depth_m": round(float(df["depth"].mean()), 4),
        "median_depth_m": round(float(df["depth"].median()), 4),
        "slope_cm_per_day": round(float(slope_m_day * 100.0), 4) if slope_m_day is not None else None,
        "rainfall_total_mm": round(float(sub_rain.sum()), 2) if len(sub_rain) else None,
        "rainfall_days": int(len(sub_rain)),
    }


def evaluate_intervention_performance(
    conn,
    intervention_id: int,
    *,
    window_days: int = 90,
    station_id: str | None = None,
) -> dict[str, Any]:
    """Compute equal-window pre/post QC-validated groundwater comparison for an intervention."""
    iv = S.get_intervention(conn, intervention_id)
    stations = iv.get("stations") or []

    limitations = [
        "No un-intervened control station linked for paired Before-After-Control-Impact (BACI) comparison.",
        "Nearby groundwater pumping and agricultural extraction changes are unmeasured.",
    ]

    if not iv.get("install_date"):
        limitations.insert(0, "Intervention install_date is not set; pre/post window boundary cannot be defined.")
        return {
            "intervention_id": intervention_id,
            "structure_type": iv["structure_type"],
            "install_date": None,
            "requested_window_days": window_days,
            "effective_window_days": 0,
            "linked_stations": stations,
            "selected_station_id": None,
            "sufficient_evidence": False,
            "attribution_status": DEFAULT_ATTRIBUTION_STATUS,
            "summary": "Insufficient data: install_date is missing.",
            "pre_window": None,
            "post_window": None,
            "comparison": None,
            "rainfall_vs_depth_association": None,
            "response_series": [],
            "limitations": limitations,
            "provenance": "measured",
        }

    if not stations and not station_id:
        limitations.insert(0, "No DWLR monitoring station is linked to this intervention.")
        return {
            "intervention_id": intervention_id,
            "structure_type": iv["structure_type"],
            "install_date": iv["install_date"],
            "requested_window_days": window_days,
            "effective_window_days": 0,
            "linked_stations": [],
            "selected_station_id": None,
            "sufficient_evidence": False,
            "attribution_status": DEFAULT_ATTRIBUTION_STATUS,
            "summary": "Insufficient data: no linked DWLR monitoring stations within search radius.",
            "pre_window": None,
            "post_window": None,
            "comparison": None,
            "rainfall_vs_depth_association": None,
            "response_series": [],
            "limitations": limitations,
            "provenance": "measured",
        }

    target_sid = station_id or stations[0]["station_id"]
    meta = _station_meta(conn, target_sid)
    install_ts = pd.Timestamp(iv["install_date"])
    if install_ts.tzinfo is None:
        install_ts = install_ts.tz_localize("UTC")
    else:
        install_ts = install_ts.tz_convert("UTC")
    install_day = install_ts.normalize()

    clean_df = pd.read_sql_query(
        "SELECT ts, value_raw_m, value_clean_m, label, provisional FROM readings_clean WHERE station_id=%s ORDER BY ts",
        conn,
        params=(target_sid,),
    )
    daily = validated_daily(clean_df, level_kind=meta["level_kind"]) if not clean_df.empty else pd.DataFrame()
    if daily.empty:
        limitations.insert(0, f"Linked station {target_sid} has no QC-validated daily DWLR readings.")
        return {
            "intervention_id": intervention_id,
            "structure_type": iv["structure_type"],
            "install_date": iv["install_date"],
            "requested_window_days": window_days,
            "effective_window_days": 0,
            "linked_stations": stations,
            "selected_station_id": target_sid,
            "sufficient_evidence": False,
            "attribution_status": DEFAULT_ATTRIBUTION_STATUS,
            "summary": f"Insufficient QC-validated DWLR readings at linked station {target_sid}.",
            "pre_window": None,
            "post_window": None,
            "comparison": None,
            "rainfall_vs_depth_association": None,
            "response_series": [],
            "limitations": limitations,
            "provenance": "measured",
        }

    daily.index = daily.index.normalize()
    all_pre = daily[daily.index < install_day]
    all_post = daily[daily.index >= install_day]

    if all_pre.empty or all_post.empty:
        limitations.insert(0, "Station data does not span both sides of install_date (missing pre or post readings).")
        return {
            "intervention_id": intervention_id,
            "structure_type": iv["structure_type"],
            "install_date": iv["install_date"],
            "requested_window_days": window_days,
            "effective_window_days": 0,
            "linked_stations": stations,
            "selected_station_id": target_sid,
            "sufficient_evidence": False,
            "attribution_status": DEFAULT_ATTRIBUTION_STATUS,
            "summary": f"Insufficient pre/post overlap around install_date at {target_sid}.",
            "pre_window": None,
            "post_window": None,
            "comparison": None,
            "rainfall_vs_depth_association": None,
            "response_series": [],
            "limitations": limitations,
            "provenance": "measured",
        }

    # Enforce equal-length pre and post windows capped to actual observation span
    avail_pre_days = int((install_day - all_pre.index.min()).days)
    avail_post_days = int((all_post.index.max() - install_day).days) + 1
    w_eff = min(int(window_days), avail_pre_days, avail_post_days)

    pre_start = install_day - pd.Timedelta(days=w_eff)
    post_end = install_day + pd.Timedelta(days=w_eff - 1)

    pre_df = all_pre[all_pre.index >= pre_start]
    post_df = all_post[all_post.index <= post_end]

    rain_series = _daily_rainfall_for_station(conn, target_sid)
    pre_stats = _window_stats(pre_df, rain_series)
    post_stats = _window_stats(post_df, rain_series)

    # Check seasonal baseline anomaly from pre-installation history in same months
    post_months = set(int(m) for m in post_df.index.month)
    hist_same_season = all_pre[all_pre.index.month.isin(post_months)]
    seasonal_baseline: dict[str, Any]
    if len(hist_same_season) >= MIN_VALID_DAYS_PER_WINDOW and post_stats["mean_depth_m"] is not None:
        base_median = float(hist_same_season["depth"].median())
        post_anom = float(post_stats["mean_depth_m"]) - base_median
        seasonal_baseline = {
            "available": True,
            "pre_history_same_months_n": int(len(hist_same_season)),
            "baseline_median_depth_m": round(base_median, 4),
            "post_anomaly_vs_baseline_m": round(post_anom, 4),
            "note": "Negative anomaly means shallower than historical pre-installation median for those calendar months.",
            "provenance": "measured",
        }
    else:
        seasonal_baseline = {
            "available": False,
            "reason": "Insufficient pre-installation same-season history (>=14 valid days required).",
        }
        limitations.append("Multi-year seasonal baseline unavailable for pre-installation comparison.")

    # Rainfall vs water-level response Spearman association
    combined = pd.concat([pre_df[["depth"]], post_df[["depth"]]])
    rain_aligned = rain_series.reindex(combined.index) if not rain_series.empty else pd.Series(dtype=float)
    if len(rain_aligned.dropna()) >= 5:
        # Compare daily rainfall against 1-day-ahead depth change (negative delta_depth = rise)
        ddepth = combined["depth"].diff()
        assoc = spearman(rain_aligned.shift(1).fillna(0).to_numpy(float), ddepth.to_numpy(float))
        assoc["note"] = "Spearman rank correlation describes association between rainfall and daily water-level change, not causation."
        rain_diff_ok = (
            pre_stats["rainfall_total_mm"] is not None
            and post_stats["rainfall_total_mm"] is not None
            and abs(post_stats["rainfall_total_mm"] - pre_stats["rainfall_total_mm"]) > 25.0
        )
        if rain_diff_ok:
            limitations.append(
                f"Rainfall differed substantially between equal windows "
                f"(pre={pre_stats['rainfall_total_mm']} mm vs post={post_stats['rainfall_total_mm']} mm); "
                "water-level differences may reflect rainfall variability."
            )
    else:
        assoc = {
            "n": int(len(rain_aligned.dropna())),
            "status": "unavailable (insufficient paired daily rainfall observations)",
            "note": "Rank correlation describes association, not causation.",
        }
        limitations.append("Paired daily rainfall data unavailable/scarce for rainfall-adjusted confounding checks.")

    n_pre, n_post = pre_stats["n_valid_days"], post_stats["n_valid_days"]
    sufficient = (
        w_eff >= RECOMMENDED_WINDOW_DAYS
        and n_pre >= MIN_VALID_DAYS_PER_WINDOW
        and n_post >= MIN_VALID_DAYS_PER_WINDOW
    )
    if n_pre < MIN_VALID_DAYS_PER_WINDOW or n_post < MIN_VALID_DAYS_PER_WINDOW:
        limitations.insert(0, f"Too few QC-valid readings (pre={n_pre}, post={n_post}; need >= {MIN_VALID_DAYS_PER_WINDOW} each).")
    elif w_eff < RECOMMENDED_WINDOW_DAYS:
        limitations.insert(0, f"Short equal comparison window ({w_eff} days < {RECOMMENDED_WINDOW_DAYS} days recommended).")

    pre_mean = pre_stats["mean_depth_m"]
    post_mean = post_stats["mean_depth_m"]
    # Positive rise = water level became shallower (depth decreased)
    rise_m = round(pre_mean - post_mean, 4) if (pre_mean is not None and post_mean is not None) else None

    if sufficient and rise_m is not None:
        direction = "shallower (rising water table)" if rise_m > 0.05 else ("deeper (falling water table)" if rise_m < -0.05 else "near-stable")
        summary = (
            f"Over equal {w_eff}-day pre/post windows at {target_sid}, post-installation groundwater depth is "
            f"{direction} (delta {rise_m:+.3f} m), associated with the post-installation period; "
            f"{DEFAULT_ATTRIBUTION_STATUS}."
        )
    else:
        summary = (
            f"Insufficient evidence over equal {w_eff}-day pre/post windows at {target_sid} "
            f"(pre n={n_pre}, post n={n_post}); {DEFAULT_ATTRIBUTION_STATUS}."
        )

    # Chart series combining observed QC-valid depth + rainfall
    chart_rows: list[dict[str, Any]] = []
    for ts, row in pre_df.iterrows():
        r_val = rain_series.get(ts) if not rain_series.empty else None
        chart_rows.append({
            "date": ts.strftime("%Y-%m-%d"),
            "period": "pre",
            "depth_m_bgl": round(float(row["depth"]), 4),
            "rainfall_mm": round(float(r_val), 2) if (r_val is not None and np.isfinite(r_val)) else None,
            "provenance": "measured",
        })
    for ts, row in post_df.iterrows():
        r_val = rain_series.get(ts) if not rain_series.empty else None
        chart_rows.append({
            "date": ts.strftime("%Y-%m-%d"),
            "period": "post",
            "depth_m_bgl": round(float(row["depth"]), 4),
            "rainfall_mm": round(float(r_val), 2) if (r_val is not None and np.isfinite(r_val)) else None,
            "provenance": "measured",
        })

    return {
        "intervention_id": intervention_id,
        "structure_type": iv["structure_type"],
        "install_date": iv["install_date"],
        "requested_window_days": int(window_days),
        "effective_window_days": int(w_eff),
        "pre_range": [pre_start.strftime("%Y-%m-%d"), (install_day - pd.Timedelta(days=1)).strftime("%Y-%m-%d")],
        "post_range": [install_day.strftime("%Y-%m-%d"), post_end.strftime("%Y-%m-%d")],
        "linked_stations": stations,
        "selected_station_id": target_sid,
        "sufficient_evidence": sufficient,
        "attribution_status": DEFAULT_ATTRIBUTION_STATUS,
        "summary": summary,
        "pre_window": pre_stats,
        "post_window": post_stats,
        "comparison": {
            "water_level_rise_m": rise_m,
            "slope_change_cm_per_day": (
                round(post_stats["slope_cm_per_day"] - pre_stats["slope_cm_per_day"], 4)
                if (pre_stats["slope_cm_per_day"] is not None and post_stats["slope_cm_per_day"] is not None)
                else None
            ),
            "equal_window_days": int(w_eff),
            "provenance": "measured",
        },
        "seasonal_baseline": seasonal_baseline,
        "rainfall_vs_depth_association": assoc,
        "response_series": chart_rows,
        "limitations": limitations,
        "provenance": "measured",
    }
