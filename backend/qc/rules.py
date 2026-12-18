"""L1 rule-based checks (§3.2). All checks are causal (use only current and past readings)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend import config

_UNIT_FACTORS = np.log10([10.0, 100.0, 1000.0, 3.28084, 12.0, 25.4, 30.48, 304.8])


def run_lengths(mask: np.ndarray) -> np.ndarray:
    """Length of the current run of True ending at each index (0 where False)."""
    out = np.zeros(len(mask), dtype=np.int64)
    c = 0
    for i, m in enumerate(mask):
        c = c + 1 if m else 0
        out[i] = c
    return out


def l1_rules(g: pd.DataFrame, cadence_s: int, level_kind: str = "depth",
             max_rate_m_per_h: float = config.MAX_RATE_M_PER_H) -> pd.DataFrame:
    y = g["y"]
    valid = y.notna()
    per_day = max(1, int(round(86400 / cadence_s)))
    out = pd.DataFrame(index=g.index)

    # physical range (only meaningful for depth below ground)
    if level_kind == "depth":
        out["l1_range"] = valid & ((y < config.DEPTH_MIN_M) | (y > config.DEPTH_MAX_M))
    else:
        out["l1_range"] = False

    # rate of change vs last valid reading, per hour
    last_y = y.ffill().shift(1)
    last_t = g["ts"].where(valid).ffill().shift(1)
    dt_h = (g["ts"] - last_t).dt.total_seconds() / 3600.0
    rate = (y - last_y).abs() / dt_h.where(dt_h > 0)
    out["rate_m_per_h"] = rate
    out["l1_rate"] = (rate > max_rate_m_per_h).fillna(False)

    # flatline: identical consecutive valid values; a gap breaks the run
    same = (y.diff().abs() < 1e-9) & valid & valid.shift(1, fill_value=False)
    flat_run = run_lengths(same.to_numpy()) + 0
    out["flat_run"] = flat_run
    n_flat = max(config.FLATLINE_N, per_day)
    out["l1_flatline"] = flat_run >= (n_flat - 1)

    # missing slots against the cadence + run length of the gap
    out["l1_gap"] = ~valid
    out["gap_run"] = run_lengths((~valid).to_numpy())
    out["l1_duplicate"] = g["n_dup"] > 0
    out["l1_out_of_order"] = g["out_of_order"].astype(bool)

    # unit jumps: value ratio to trailing median ≈ a unit conversion factor
    med = y.rolling(max(8, 2 * per_day), min_periods=3).median().shift(1)
    ratio = (y.abs() / med.abs().where(med.abs() > 0.2)).replace(0, np.nan)
    lr = np.abs(np.log10(ratio.to_numpy(dtype=float)))
    near = np.zeros(len(g), dtype=bool)
    with np.errstate(invalid="ignore"):
        for f in _UNIT_FACTORS:
            near |= np.abs(lr - f) < 0.03
    out["l1_unit_jump"] = near & valid.to_numpy()
    out["l1_any"] = out[["l1_range", "l1_rate", "l1_flatline", "l1_gap", "l1_unit_jump"]].any(axis=1)
    return out
