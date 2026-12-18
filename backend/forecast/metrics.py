"""Forecast metrics (§3.4) and split-conformal intervals."""
from __future__ import annotations

import numpy as np


def _ok(y, p):
    y, p = np.asarray(y, float), np.asarray(p, float)
    m = np.isfinite(y) & np.isfinite(p)
    return y[m], p[m]


def rmse(y, p):
    y, p = _ok(y, p)
    return float(np.sqrt(np.mean((y - p) ** 2))) if len(y) else float("nan")


def mae(y, p):
    y, p = _ok(y, p)
    return float(np.mean(np.abs(y - p))) if len(y) else float("nan")


def nse(y, p):
    y, p = _ok(y, p)
    d = np.sum((y - y.mean()) ** 2)
    return float(1 - np.sum((y - p) ** 2) / d) if len(y) and d > 0 else float("nan")


def kge(y, p):
    y, p = _ok(y, p)
    if len(y) < 3 or y.std() == 0 or p.std() == 0 or y.mean() == 0:
        return float("nan")
    r = np.corrcoef(y, p)[0, 1]
    return float(1 - np.sqrt((r - 1) ** 2 + (p.std() / y.std() - 1) ** 2 + (p.mean() / y.mean() - 1) ** 2))


def skill(y, p, p_ref):
    """1 - MSE(model)/MSE(persistence); > 0 beats persistence."""
    y, p, r = np.asarray(y, float), np.asarray(p, float), np.asarray(p_ref, float)
    m = np.isfinite(y) & np.isfinite(p) & np.isfinite(r)
    den = np.mean((y[m] - r[m]) ** 2)
    return float(1 - np.mean((y[m] - p[m]) ** 2) / den) if m.any() and den > 0 else float("nan")


def all_metrics(level_true, level_pred, level_persist) -> dict:
    """Metrics on LEVELS (depth m bgl) so NSE/KGE are in their usual hydrological sense."""
    return {"rmse": rmse(level_true, level_pred), "mae": mae(level_true, level_pred),
            "nse": nse(level_true, level_pred), "kge": kge(level_true, level_pred),
            "skill_vs_persistence": skill(level_true, level_pred, level_persist)}


def conformal_q(residuals, alpha: float = 0.1) -> float:
    """Split-conformal half-width from calibration (dev) residuals."""
    r = np.abs(np.asarray(residuals, float))
    r = r[np.isfinite(r)]
    if not len(r):
        return float("nan")
    k = min(len(r), int(np.ceil((len(r) + 1) * (1 - alpha))))
    return float(np.sort(r)[k - 1])


def coverage(y, lo, hi) -> float:
    y, lo, hi = (np.asarray(a, float) for a in (y, lo, hi))
    m = np.isfinite(y) & np.isfinite(lo) & np.isfinite(hi)
    return float(np.mean((y[m] >= lo[m]) & (y[m] <= hi[m]))) if m.any() else float("nan")
