"""Recharge and extraction analytics (§3.3).

Conventions: `depth` is depth-to-water in m below ground (larger = deeper = depletion). All inputs are
QC-validated values (readings_clean). Every function works on any cadence; series are resampled to daily.
Numeric norms come from norms.json (unverified, see TODO there).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

NORMS_PATH = Path(__file__).with_name("norms.json")


@lru_cache(maxsize=4)
def load_norms(path: str | None = None) -> dict:
    return json.loads(Path(path or NORMS_PATH).read_text())


def load_cgwb_assessment(data_dir: Path | None = None) -> pd.DataFrame | None:
    """Load an official annual CGWB block-level assessment CSV from data/ if present; never fabricate norms."""
    root = Path(data_dir) if data_dir is not None else Path(__file__).resolve().parents[2] / "data"
    if not root.exists():
        return None
    for pat in ("cgwb_block_assessment*.csv", "block_assessment*.csv", "*cgwb*assessment*.csv"):
        for p in sorted(root.rglob(pat)):
            if p.is_file():
                return pd.read_csv(p)
    return None


def match_cgwb_assessment(district: str | None = None, block: str | None = None,
                          data_dir: Path | None = None) -> dict | None:
    df = load_cgwb_assessment(data_dir)
    if df is None or df.empty:
        return None
    cols = {c.lower(): c for c in df.columns}
    sub = df
    if block and "block" in cols:
        m = sub[sub[cols["block"]].astype(str).str.strip().str.lower() == block.strip().lower()]
        if not m.empty:
            sub = m
    if district and "district" in cols:
        m = sub[sub[cols["district"]].astype(str).str.strip().str.lower() == district.strip().lower()]
        if not m.empty:
            sub = m
    if sub is df and (block or district):
        return None
    row = sub.iloc[0].to_dict()
    row["source"] = "cgwb_annual_assessment"
    return row


def _sy(aquifer: str, norms: dict) -> dict:
    return norms["specific_yield"].get(aquifer, norms["specific_yield"]["unknown"])


def to_daily(df: pd.DataFrame) -> pd.DataFrame:
    """df: timestamp, depth[, rainfall_mm, extraction_m3]. Daily mean depth, daily rainfall sum."""
    d = df.copy()
    d["timestamp"] = pd.to_datetime(d["timestamp"], utc=True)
    d = d.set_index("timestamp").sort_index()
    agg = {"depth": "mean"}
    for c in ("rainfall_mm", "extraction_m3"):
        if c in d:
            agg[c] = lambda s: s.sum(min_count=1)
    out = d[list(agg)].resample("1D").agg(agg)
    return out


# ---------------------------------------------------------------- slopes
def theil_sen_rolling(y: pd.Series, window_days: int, min_frac: float = 0.6) -> pd.Series:
    """Causal rolling Theil-Sen slope (m/day) on a daily series; NaN where coverage < min_frac."""
    v = y.to_numpy(dtype=float)
    out = np.full(len(v), np.nan)
    t = np.arange(window_days, dtype=float)
    iu = np.triu_indices(window_days, k=1)
    dt = (t[None, :] - t[:, None])[iu]
    for i in range(window_days - 1, len(v)):
        w = v[i - window_days + 1:i + 1]
        ok = np.isfinite(w)
        if ok.mean() < min_frac:
            continue
        dv = (w[None, :] - w[:, None])[iu]
        m = np.isfinite(dv)
        out[i] = np.median(dv[m] / dt[m])
    return pd.Series(out, index=y.index)


def slopes(daily: pd.DataFrame, windows=(7, 30, 90)) -> pd.DataFrame:
    return pd.DataFrame({f"slope_{w}d_m_per_day": theil_sen_rolling(daily["depth"], w) for w in windows})


def long_term_trend_m_per_year(daily: pd.DataFrame) -> float:
    """Theil-Sen over the whole record on monthly medians (robust to seasonal sampling)."""
    m = daily["depth"].resample("MS").median().dropna()
    if len(m) < 6:
        return float("nan")
    from scipy.stats import theilslopes

    x = (m.index - m.index[0]).days.to_numpy(dtype=float)
    return float(theilslopes(m.to_numpy(), x)[0] * 365.25)


# ---------------------------------------------------------------- recharge (WTF + RIF)
def water_year(idx: pd.DatetimeIndex, start_month: int) -> np.ndarray:
    return np.where(idx.month >= start_month, idx.year, idx.year - 1)


def wtf_recharge(daily: pd.DataFrame, aquifer: str = "unknown", norms: dict | None = None) -> pd.DataFrame:
    """Per water year: Δh = pre-monsoon deepest level - monsoon/post-monsoon shallowest level (m, rise > 0),
    R = Sy × Δh. Cross-check with rainfall-infiltration-factor recharge = RIF × monsoon rainfall."""
    norms = norms or load_norms()
    mon = norms["monsoon_months"]
    sy = _sy(aquifer, norms)
    rif = norms["rainfall_infiltration_factor"].get(aquifer, norms["rainfall_infiltration_factor"]["unknown"])
    d = daily.copy()
    d["wy"] = water_year(d.index, mon[0])
    rows = []
    for wy, g in d.groupby("wy"):
        pre = daily.loc[(daily.index >= pd.Timestamp(year=wy, month=max(1, mon[0] - 2), day=1, tz="UTC")) &
                        (daily.index < pd.Timestamp(year=wy, month=mon[0], day=15, tz="UTC")), "depth"]
        post = g.loc[g.index.month.isin(mon + [mon[-1] % 12 + 1]), "depth"]
        if pre.notna().sum() < 5 or post.notna().sum() < 10:
            continue
        pre_deep, post_shallow = float(pre.max()), float(post.min())
        dh = max(0.0, pre_deep - post_shallow)
        rain = g.loc[g.index.month.isin(mon), "rainfall_mm"].sum() if "rainfall_mm" in g else np.nan
        r_wtf = sy["default"] * dh * 1000.0
        r_rif = rif * rain if np.isfinite(rain) else np.nan
        rows.append({"water_year": int(wy), "pre_monsoon_depth_m": pre_deep, "post_monsoon_depth_m": post_shallow,
                     "delta_h_m": dh, "sy": sy["default"], "recharge_wtf_mm": r_wtf,
                     "recharge_wtf_mm_lo": sy["min"] * dh * 1000, "recharge_wtf_mm_hi": sy["max"] * dh * 1000,
                     "monsoon_rain_mm": rain, "recharge_rif_mm": r_rif,
                     "wtf_rif_ratio": r_wtf / r_rif if r_rif and np.isfinite(r_rif) and r_rif > 0 else np.nan,
                     "recharge_per_rain": r_wtf / rain if np.isfinite(rain) and rain > 0 else np.nan,
                     "norms_verified": bool(norms.get("_verified", False))})
    out = pd.DataFrame(rows)
    if len(out):
        # seasonal recharge index: percentile of this year's recharge within the station's own history
        out["recharge_index_pct"] = out["recharge_wtf_mm"].rank(pct=True) * 100
    return out


def daily_recharge_index(daily: pd.DataFrame, aquifer: str = "unknown", norms: dict | None = None,
                         window: int = 30) -> pd.DataFrame:
    """Daily recharge proxy = Sy × rise (m→mm); index = 30-day recharge / 30-day rainfall, and its causal
    percentile against the station's own history (expanding)."""
    norms = norms or load_norms()
    sy = _sy(aquifer, norms)["default"]
    rise = (-daily["depth"].diff()).clip(lower=0) * sy * 1000
    r30 = rise.rolling(window, min_periods=window // 2).sum()
    out = pd.DataFrame({"recharge_mm_day": rise, f"recharge_{window}d_mm": r30})
    if "rainfall_mm" in daily:
        p30 = daily["rainfall_mm"].rolling(window, min_periods=window // 2).sum()
        out["recharge_per_rain_30d"] = r30 / p30.where(p30 > 1)
    out["recharge_index_pct"] = r30.expanding(min_periods=window).rank(pct=True) * 100
    return out


# ---------------------------------------------------------------- rainfall response
def rainfall_correlation(daily: pd.DataFrame, max_lag_days: int = 60, acc_days: int = 7,
                         roll_days: int = 90) -> dict:
    """Lagged cross-correlation between accumulated rainfall and water-table rise; rolling Spearman at best lag."""
    if "rainfall_mm" not in daily or daily["rainfall_mm"].notna().sum() < 60:
        return {"best_lag_days": None, "best_corr": None, "lags": {}, "rolling_spearman": pd.Series(dtype=float)}
    rain = daily["rainfall_mm"].fillna(0).rolling(acc_days, min_periods=1).sum()
    rise = -daily["depth"].diff(acc_days)
    lags = {}
    for L in range(0, max_lag_days + 1):
        c = rain.shift(L).corr(rise)
        if np.isfinite(c):
            lags[L] = float(c)
    if not lags:
        return {"best_lag_days": None, "best_corr": None, "lags": {}, "rolling_spearman": pd.Series(dtype=float)}
    best = max(lags, key=lags.get)
    a, b = rain.shift(best), rise
    rs = a.rolling(roll_days, min_periods=roll_days // 2).rank().rolling(roll_days, min_periods=roll_days // 2) \
        .corr(b.rolling(roll_days, min_periods=roll_days // 2).rank())
    return {"best_lag_days": int(best), "best_corr": lags[best], "lags": lags, "rolling_spearman": rs}


# ---------------------------------------------------------------- stage of extraction
def stage_category(stage_pct: float, norms: dict | None = None) -> str | None:
    if stage_pct is None or not np.isfinite(stage_pct):
        return None
    c = (norms or load_norms())["stage_of_extraction_categories"]
    if stage_pct < c["safe_max"]:
        return "Safe"
    if stage_pct < c["semi_critical_max"]:
        return "Semi-critical"
    if stage_pct <= c["critical_max"]:
        return "Critical"
    return "Over-exploited"


def stage_of_extraction_proxy(daily: pd.DataFrame, aquifer: str = "unknown", norms: dict | None = None,
                              window_days: int = 365, area_m2: float | None = None) -> pd.DataFrame:
    """Rolling 12-month DYNAMIC stage of extraction — a PROXY, not the GEC assessment.

    availability ≈ Σ Sy × rises (recharge proxy); extraction ≈ Σ Sy × non-monsoon declines (draft proxy), or
    metered extraction (extraction_m3 / area) when records exist. stage = extraction / availability × 100.
    """
    norms = norms or load_norms()
    sy = _sy(aquifer, norms)["default"]
    mon = norms["monsoon_months"]
    dh = daily["depth"].diff()
    rise = (-dh).clip(lower=0) * sy * 1000
    non_mon = ~daily.index.month.isin(mon)
    draft = (dh.clip(lower=0) * sy * 1000).where(non_mon, 0.0)
    source = "level_decline_proxy"
    if "extraction_m3" in daily and daily["extraction_m3"].notna().mean() > 0.5 and area_m2:
        draft = daily["extraction_m3"].fillna(0) / area_m2 * 1000
        source = "metered_extraction"
    mp = int(window_days * 0.8)
    avail = rise.rolling(window_days, min_periods=mp).sum()
    extr = draft.rolling(window_days, min_periods=mp).sum()
    stage = 100 * extr / avail.where(avail > 1.0)
    return pd.DataFrame({"availability_proxy_mm": avail, "extraction_proxy_mm": extr,
                         "stage_of_extraction_pct_proxy": stage,
                         "stage_category_proxy": stage.map(lambda s: stage_category(s, norms)),
                         "is_proxy": True, "extraction_source": source})


# ---------------------------------------------------------------- risk
@dataclass
class Risk:
    level: str
    score: int
    reasons: list[str] = field(default_factory=list)
    inputs: dict = field(default_factory=dict)


def classify_risk(stage_pct: float | None, trend_m_per_year: float | None, depth_percentile: float | None,
                  slope_30d_m_per_day: float | None) -> Risk:
    """Transparent additive rules → Low/Moderate/High/Critical. Each rule adds points and a reason."""
    pts, why = 0, []

    def add(p, msg):
        nonlocal pts
        pts += p
        why.append(f"+{p}: {msg}")

    cat = stage_category(stage_pct) if stage_pct is not None else None
    if cat == "Over-exploited":
        add(3, f"stage of extraction proxy {stage_pct:.0f}% (Over-exploited)")
    elif cat == "Critical":
        add(2, f"stage of extraction proxy {stage_pct:.0f}% (Critical)")
    elif cat == "Semi-critical":
        add(1, f"stage of extraction proxy {stage_pct:.0f}% (Semi-critical)")
    if trend_m_per_year is not None and np.isfinite(trend_m_per_year):
        if trend_m_per_year > 0.5:
            add(2, f"long-term decline {trend_m_per_year:.2f} m/yr")
        elif trend_m_per_year > 0.1:
            add(1, f"long-term decline {trend_m_per_year:.2f} m/yr")
    if depth_percentile is not None and np.isfinite(depth_percentile):
        if depth_percentile >= 95:
            add(2, f"current depth at {depth_percentile:.0f}th percentile of station history")
        elif depth_percentile >= 80:
            add(1, f"current depth at {depth_percentile:.0f}th percentile of station history")
    if slope_30d_m_per_day is not None and np.isfinite(slope_30d_m_per_day):
        if slope_30d_m_per_day > 0.05:
            add(2, f"30-day slope deepening {slope_30d_m_per_day * 100:.1f} cm/day")
        elif slope_30d_m_per_day > 0.01:
            add(1, f"30-day slope deepening {slope_30d_m_per_day * 100:.1f} cm/day")
    level = "Low" if pts <= 1 else "Moderate" if pts <= 3 else "High" if pts <= 5 else "Critical"
    return Risk(level, pts, why or ["no risk factor triggered"],
                {"stage_pct_proxy": stage_pct, "trend_m_per_year": trend_m_per_year,
                 "depth_percentile": depth_percentile, "slope_30d_m_per_day": slope_30d_m_per_day})


def analyze_station(df: pd.DataFrame, aquifer: str = "unknown") -> dict:
    """Full §3.3 summary for one station from QC-validated readings (timestamp, depth[, rainfall_mm])."""
    daily = to_daily(df)
    sl = slopes(daily)
    stage = stage_of_extraction_proxy(daily, aquifer)
    last = daily["depth"].last_valid_index()
    hist = daily["depth"].loc[:last].dropna()
    pct = float((hist < hist.iloc[-1]).mean() * 100) if len(hist) > 30 else None
    st = stage["stage_of_extraction_pct_proxy"].loc[:last].dropna()
    trend = long_term_trend_m_per_year(daily)
    s30 = sl["slope_30d_m_per_day"].loc[:last].dropna()
    risk = classify_risk(float(st.iloc[-1]) if len(st) else None, trend, pct,
                         float(s30.iloc[-1]) if len(s30) else None)
    rc = rainfall_correlation(daily)
    return {"daily": daily, "slopes": sl, "recharge_wtf": wtf_recharge(daily, aquifer),
            "recharge_daily": daily_recharge_index(daily, aquifer), "stage": stage,
            "rain_corr": {k: v for k, v in rc.items() if k != "rolling_spearman"},
            "rolling_spearman": rc["rolling_spearman"], "trend_m_per_year": trend, "depth_percentile": pct,
            "risk": risk}
