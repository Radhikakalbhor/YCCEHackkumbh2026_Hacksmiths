"""L2 statistical checks (§3.2): Hampel, STL residual z, CUSUM / Page-Hinkley drift, rolling variance collapse.

Every statistic at index i uses only readings <= i (baselines are shifted by one step).
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

EPS_M = 1e-3   # 1 mm floor on robust scales (sensor resolution)


def _windows(cadence_s: int) -> tuple[int, int, int]:
    per_day = max(1, int(round(86400 / cadence_s)))
    return per_day, max(8, 2 * per_day), max(30, 30 * per_day)


def robust_z(x: pd.Series, window: int, min_periods: int = 5, center: pd.Series | None = None) -> pd.Series:
    med = x.rolling(window, min_periods=min_periods).median().shift(1) if center is None else center
    mad = (x - med).abs().rolling(window, min_periods=min_periods).median().shift(1)
    return (x - med) / (1.4826 * mad).clip(lower=EPS_M)


def causal_stl_residual(y: np.ndarray, period: int, refit: int, fit_len: int,
                        alpha: float = 0.3, beta: float = 0.05) -> np.ndarray:
    """Causal STL-style decomposition: seasonal profile from STL refit on the trailing window only,
    trend via robust Holt smoothing; residual = one-step-ahead innovation of the deseasonalized series."""
    n = len(y)
    prof = np.zeros(max(period, 1))
    resid = np.full(n, np.nan)
    level = trend = np.nan
    scale = np.nan
    stl_cls = None
    if period > 1:
        try:
            from statsmodels.tsa.seasonal import STL as stl_cls  # noqa: N811
        except ImportError:
            stl_cls = None
    for i in range(n):
        if period > 1 and i >= fit_len and (i - fit_len) % refit == 0:
            w = pd.Series(y[i - fit_len:i]).interpolate(limit_direction="both").to_numpy()
            if np.isfinite(w).all():
                if stl_cls is not None:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        seas = stl_cls(w, period=period, robust=True).fit().seasonal
                else:
                    detr = w - pd.Series(w).rolling(period, center=False, min_periods=1).mean().to_numpy()
                    seas = detr
                ph = (np.arange(i - fit_len, i)) % period
                prof = np.array([np.median(seas[ph == k]) for k in range(period)])
        yi = y[i]
        if not np.isfinite(yi):
            if np.isfinite(level):
                level += trend
            continue
        d = yi - prof[i % period] if period > 1 else yi
        if not np.isfinite(level):
            level, trend = d, 0.0
            continue
        f = level + trend
        e = d - f
        resid[i] = e
        # robust update: clip the innovation so faults don't drag the state
        scale = abs(e) if not np.isfinite(scale) else 0.95 * scale + 0.05 * abs(e)
        lim = 3.0 * max(scale, EPS_M)
        ec = float(np.clip(e, -lim, lim))
        new_level = f + alpha * ec
        trend = trend + beta * (new_level - level - trend)
        level = new_level
    return resid


def page_hinkley(z: np.ndarray, delta: float = 0.5, lam: float = 25.0) -> tuple[np.ndarray, np.ndarray]:
    """Two-sided Page-Hinkley on a standardized stream; returns (up, down) statistics / lam. Resets on alarm."""
    up = np.zeros(len(z))
    dn = np.zeros(len(z))
    mu, k = 0.0, 0
    mp = mn = 0.0
    mp_min = mn_max = 0.0
    for i, v in enumerate(z):
        if not np.isfinite(v):
            up[i], dn[i] = up[i - 1] if i else 0, dn[i - 1] if i else 0
            continue
        v = float(np.clip(v, -10, 10))
        k += 1
        mu += (v - mu) / k
        mp += v - mu - delta
        mn += v - mu + delta
        mp_min = min(mp_min, mp)
        mn_max = max(mn_max, mn)
        up[i] = (mp - mp_min) / lam
        dn[i] = (mn_max - mn) / lam
        if up[i] > 1 or dn[i] > 1:
            mu, k, mp, mn, mp_min, mn_max = 0.0, 0, 0.0, 0.0, 0.0, 0.0
    return up, dn


def cusum(z: np.ndarray, k: float = 0.5, h: float = 10.0) -> tuple[np.ndarray, np.ndarray]:
    sp = np.zeros(len(z))
    sn = np.zeros(len(z))
    a = b = 0.0
    for i, v in enumerate(z):
        if np.isfinite(v):
            v = float(np.clip(v, -10, 10))
            a = max(0.0, a + v - k)
            b = max(0.0, b - v - k)
        sp[i], sn[i] = a / h, b / h
        if a > 4 * h:
            a = 4 * h
        if b > 4 * h:
            b = 4 * h
    return sp, sn


def l2_stats(g: pd.DataFrame, cadence_s: int) -> pd.DataFrame:
    y = g["y"].astype(float)
    per_day, ws, wl = _windows(cadence_s)
    out = pd.DataFrame(index=g.index)
    dy = y.diff()
    out["dy"] = dy
    out["dz"] = robust_z(dy, wl)                                   # robust z of the step change
    out["hampel_z"] = robust_z(y, ws)                              # level vs trailing short-window median
    out["hampel_flag"] = out["hampel_z"].abs() > 3.5
    period = per_day if per_day > 1 else 1
    resid = causal_stl_residual(y.to_numpy(), period, refit=max(4 * period, 28), fit_len=max(8 * period, 56))
    out["stl_resid"] = resid
    rs = pd.Series(resid, index=g.index)
    out["stl_z"] = rs / (1.4826 * rs.abs().rolling(wl, min_periods=5).median().shift(1)).clip(lower=EPS_M)
    # drift detectors run on day-scale changes (diurnal / sub-daily noise averages out)
    dday = y - y.ffill().shift(per_day)
    # reference window ends wl steps ago so a slow drift cannot absorb itself into the baseline
    ref_med = dday.rolling(wl, min_periods=5).median().shift(wl)
    out["dday_z"] = robust_z(dday, wl, center=ref_med)
    dzv = out["dday_z"].to_numpy(dtype=float) / max(1.0, np.sqrt(per_day))   # de-weight overlapping windows
    out["ph_up"], out["ph_down"] = page_hinkley(dzv, delta=0.25, lam=15.0)
    out["cusum_pos"], out["cusum_neg"] = cusum(dzv, k=0.25, h=6.0)
    s_short = dy.rolling(ws, min_periods=3).std()
    s_long = dy.rolling(wl, min_periods=5).std().shift(ws)
    out["var_ratio"] = (s_short / s_long.clip(lower=EPS_M)).astype(float)
    out["var_collapse"] = (out["var_ratio"] < 0.05) | (s_short < 1e-6)
    out["l2_any"] = out["hampel_flag"] | (out["stl_z"].abs() > 4) | out["var_collapse"] | \
        (out[["ph_up", "ph_down", "cusum_pos", "cusum_neg"]].max(axis=1) > 1)
    return out
