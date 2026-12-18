"""§3.3 analytics for SEASONAL series (year + season readings, usable/QC-NORMAL only).

- WTF recharge per year: rise = pre-monsoon depth − post-monsoon depth of the same year (positive = water table
  rose over the monsoon); recharge ≈ rise × Sy (norms.json, UNVERIFIED placeholders). Rises are a lower bound: the
  recession that would have happened without recharge is not observable from two readings a year.
- Long-term trend: Theil–Sen slope (m/yr, positive = deepening) on each season's annual series + Mann–Kendall
  (Kendall tau vs year) p-value.
- Risk: decline-rate class of the pre-monsoon series (falls back to post-monsoon) using
  config.SEASONAL_RISK_SLOPE_M_PER_YR, only when significant (p ≤ SEASONAL_TREND_P), plus transparent extra
  points for repeated recharge failure, a record-deep latest reading and recent dry/beyond-depth surveys.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from backend import config
from backend.analytics.recharge import load_norms

LEVELS = ["Low", "Moderate", "High", "Critical"]
MIN_TREND_YEARS = 4
Z95 = 1.6448536269514722          # one-sided 95% normal quantile → two-sided 90% CI


def trend(years: np.ndarray, depth: np.ndarray) -> dict:
    ok = np.isfinite(depth)
    y, d = years[ok].astype(float), depth[ok].astype(float)
    n = len(d)
    if n < MIN_TREND_YEARS or np.ptp(y) == 0:
        return {"n": int(n), "slope_m_per_yr": None}
    i, j = np.triu_indices(n, 1)
    dx, dy = y[j] - y[i], d[j] - d[i]
    sl = np.sort(dy[dx != 0] / dx[dx != 0])
    s = float(np.median(sl))
    # Mann–Kendall S statistic with tie-corrected variance; Theil–Sen 90% CI from the same variance (Sen 1968)
    S = float(np.sum(np.sign(dx) * np.sign(dy)))
    _, tc = np.unique(d, return_counts=True)
    var = (n * (n - 1) * (2 * n + 5) - np.sum(tc * (tc - 1) * (2 * tc + 5))) / 18.0
    z = 0.0 if var <= 0 else (S - np.sign(S)) / np.sqrt(var)
    p = math.erfc(abs(z) / math.sqrt(2)) if var > 0 else 1.0
    c = Z95 * math.sqrt(max(var, 0.0))
    N = len(sl)
    lo_i, hi_i = int(np.clip(np.round((N - c) / 2) - 1, 0, N - 1)), int(np.clip(np.round((N + c) / 2), 0, N - 1))
    tau = S / (n * (n - 1) / 2)
    return {"n": int(n), "slope_m_per_yr": s, "slope_lo": float(sl[lo_i]), "slope_hi": float(sl[hi_i]),
            "mk_tau": float(tau), "mk_p": p, "first_year": int(y.min()), "last_year": int(y.max())}


def decline_class(t: dict) -> str:
    s, p = t.get("slope_m_per_yr"), t.get("mk_p")
    if s is None or p is None or p > config.SEASONAL_TREND_P or s <= 0:
        return "Low"
    out = "Low"
    for lvl, thr in config.SEASONAL_RISK_SLOPE_M_PER_YR.items():
        if s >= thr:
            out = lvl
    return out


def analyze(g: pd.DataFrame, norms: dict | None = None, aquifer: str = "unknown") -> dict:
    """One station's readings_seasonal_clean rows → analytics payload (JSON-safe)."""
    return _analyze_arrays(g["year"].to_numpy(int), g["season"].to_numpy(object),
                           pd.to_numeric(g["value_clean_m"], errors="coerce").to_numpy(float),
                           g["usable"].astype(bool).to_numpy(), g["quality_flag"].to_numpy(object),
                           g["label"].to_numpy(object), norms or load_norms(), aquifer)


def _analyze_arrays(year, season, val, usable, flag, label, norms: dict, aquifer: str = "unknown") -> dict:
    sy = norms["specific_yield"].get(aquifer, norms["specific_yield"]["unknown"])
    uy = year[usable]
    yrs = sorted(set(uy.tolist()))
    piv: dict[str, dict[int, float]] = {}
    for y, s, v in zip(uy, season[usable], val[usable]):
        piv.setdefault(s, {})[int(y)] = float(v)
    seasons = [s for s in sorted(config.SEASONS, key=lambda k: config.SEASONS[k]["order"]) if s in piv]
    slopes = {}
    for s in seasons:
        ys = np.array(sorted(piv[s]))
        slopes[s] = trend(ys, np.array([piv[s][y] for y in ys]))
    recharge = []
    if "pre" in piv and "post" in piv:
        for y in sorted(set(piv["pre"]) & set(piv["post"])):
            pre, post = piv["pre"][y], piv["post"][y]
            rise = pre - post
            pos = max(rise, 0.0)
            recharge.append({"year": int(y), "pre_m": pre, "post_m": post, "rise_m": rise,
                             "recharge_wtf_mm": pos * sy["default"] * 1000, "recharge_wtf_mm_lo": pos * sy["min"] * 1000,
                             "recharge_wtf_mm_hi": pos * sy["max"] * 1000})
    latest = {}
    for s in seasons:
        ys = sorted(piv[s])
        prior = np.array([piv[s][y] for y in ys[:-1]])
        x = piv[s][ys[-1]]
        latest[s] = {"year": int(ys[-1]), "depth_m": x,
                     "pct_of_own_history": (float(100.0 * (np.mean(prior < x) + 0.5 * np.mean(prior == x)))
                                            if len(prior) >= config.SEASONAL_MIN_YEARS_CONFIDENT else None)}
    last_year = int(year.max()) if len(year) else None
    dry_mask = np.isin(flag, ["DRY", "CENSORED_DEEP"])
    dry_years = year[dry_mask]
    lab, cnt = np.unique(label.astype(str), return_counts=True)
    labels = {str(k): int(v) for k, v in zip(lab, cnt)}

    # ---- risk (transparent points)
    primary = "pre" if slopes.get("pre", {}).get("slope_m_per_yr") is not None else \
        next((s for s in seasons if slopes[s].get("slope_m_per_yr") is not None), None)
    reasons, pts = [], 0
    if primary is None:
        risk = {"level": "Insufficient data", "score": 0,
                "reasons": [f"fewer than {MIN_TREND_YEARS} usable years in every season"]}
    else:
        t = slopes[primary]
        cls = decline_class(t)
        pts = LEVELS.index(cls)
        if pts:
            reasons.append(f"+{pts}: {config.SEASONS[primary]['label']} deepening {t['slope_m_per_yr']:.2f} m/yr "
                           f"(Theil-Sen, Mann-Kendall p={t['mk_p']:.3f}, n={t['n']})")
        else:
            reasons.append(f"+0: {config.SEASONS[primary]['label']} trend {t['slope_m_per_yr']:+.2f} m/yr "
                           f"(p={t['mk_p'] if t['mk_p'] is not None else float('nan'):.3f}) not a significant decline")
        fails = [r for r in recharge[-3:] if r["rise_m"] < 0]
        if len(fails) >= 2:
            pts += 1
            reasons.append(f"+1: no monsoon rise in {len(fails)} of the last {len(recharge[-3:])} years")
        pl = latest.get(primary, {}).get("pct_of_own_history")
        if pl is not None and pl >= 90:
            pts += 1
            reasons.append(f"+1: latest {config.SEASONS[primary]['label']} depth at {pl:.0f}th percentile of history")
        if last_year is not None and (dry_years >= last_year - 1).any():
            pts += 1
            reasons.append("+1: well surveyed dry / water below well depth in the last 2 years")
        risk = {"level": LEVELS[min(pts, 3)], "score": int(pts), "reasons": reasons}
    trend_txt = "insufficient data"
    if primary is not None:
        t = slopes[primary]
        sig = t.get("mk_p") is not None and t["mk_p"] <= config.SEASONAL_TREND_P
        trend_txt = ("deepening" if t["slope_m_per_yr"] > 0 else "rising") + (" (significant)" if sig else
                                                                             " (not significant)")
    return {
        "resolution": "seasonal", "n_readings": int(len(year)), "n_usable": int(usable.sum()),
        "usable_years": len(yrs), "years": [int(year.min()), int(year.max())] if len(year) else None,
        "seasons": seasons, "slopes": slopes, "trend_season": primary, "depletion_trend": trend_txt,
        "recharge": recharge, "recharge_method": "WTF on pre→post-monsoon rise (lower bound)",
        "sy": sy, "aquifer": aquifer, "norms_verified": bool(norms.get("_verified")),
        "latest": latest, "dry_or_beyond_depth_surveys": int(dry_mask.sum()), "qc_labels": labels,
        "risk": risk, "low_confidence": len(yrs) < config.SEASONAL_MIN_YEARS_CONFIDENT,
    }


def analyze_all(clean: pd.DataFrame, aquifers: dict[str, str] | None = None) -> dict[str, dict]:
    norms = load_norms()
    aquifers = aquifers or {}
    if clean.empty:
        return {}
    c = clean.sort_values("station_id", kind="stable")
    sid = c["station_id"].astype(str).to_numpy()
    cols = (c["year"].to_numpy(int), c["season"].to_numpy(object),
            pd.to_numeric(c["value_clean_m"], errors="coerce").to_numpy(float), c["usable"].astype(bool).to_numpy(),
            c["quality_flag"].to_numpy(object), c["label"].to_numpy(object))
    starts = np.flatnonzero(np.r_[True, sid[1:] != sid[:-1]])
    ends = np.r_[starts[1:], len(sid)]
    return {sid[a]: _analyze_arrays(*(x[a:b] for x in cols), norms, aquifers.get(sid[a], "unknown"))
            for a, b in zip(starts, ends)}
