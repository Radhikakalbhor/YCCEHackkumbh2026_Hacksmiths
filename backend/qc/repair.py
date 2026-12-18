"""Causal repair (§3.2): keep the raw value + flag; impute flagged/missing readings from PAST clean data only."""
from __future__ import annotations

import numpy as np

KEEP = {"NORMAL", "TRUE_DEPLETION"}


def causal_repair(y: np.ndarray, labels: np.ndarray, history: int = 16, damping: float = 0.9) -> tuple[np.ndarray, np.ndarray]:
    """Damped-trend extrapolation from the last `history` trusted readings strictly before i."""
    n = len(y)
    clean = np.full(n, np.nan)
    repaired = np.zeros(n, dtype=bool)
    good_idx: list[int] = []
    for i in range(n):
        if labels[i] in KEEP and np.isfinite(y[i]):
            clean[i] = y[i]
            good_idx.append(i)
            continue
        repaired[i] = True
        if not good_idx:
            continue
        last = good_idx[-1]
        hist = good_idx[-history:]
        slope = 0.0
        if len(hist) >= 4:
            hv = y[hist]
            hi = np.asarray(hist, dtype=float)
            pairs = [(hv[b] - hv[a]) / (hi[b] - hi[a]) for a in range(len(hist)) for b in range(a + 1, len(hist))]
            slope = float(np.median(pairs))                               # Theil-Sen slope per step
        h = i - last
        damp_sum = damping * (1 - damping ** h) / (1 - damping)
        clean[i] = y[last] + slope * damp_sum
    return clean, repaired
