"""Put one station's readings on its cadence grid (causal; missing slots become NaN rows)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def orient(values: pd.Series, level_kind: str) -> pd.Series:
    """Internal convention: y increases as the water table gets deeper (depth mbgl, or -elevation)."""
    return -values if level_kind == "elevation" else values


def regularize(df: pd.DataFrame, cadence_s: int, level_kind: str = "depth") -> pd.DataFrame:
    """df: one station, arrival order, columns timestamp, water_level_m[, rainfall_mm].

    Returns grid frame: ts, y, value_m, rainfall_mm, n_dup, out_of_order, observed.
    Out-of-order is judged on arrival order; duplicates in one slot keep the first arrival.
    """
    d = df.reset_index(drop=True)
    ts = pd.to_datetime(d["timestamp"], utc=True)
    prev_max = ts.cummax().shift(1)
    ooo = (ts < prev_max).fillna(False).to_numpy()
    t0 = ts.min()
    slot = np.round((ts - t0).dt.total_seconds().to_numpy() / cadence_s).astype(np.int64)
    work = pd.DataFrame({"slot": slot, "value_m": pd.to_numeric(d["water_level_m"], errors="coerce").to_numpy(),
                         "rainfall_mm": pd.to_numeric(d["rainfall_mm"], errors="coerce").to_numpy()
                         if "rainfall_mm" in d else np.nan, "ooo": ooo})
    grp = work.groupby("slot", sort=True)
    first = grp.first()                                  # first arrival per slot (NaN-skipping per column)
    n_dup = grp.size() - 1
    ooo_slot = grp["ooo"].any()
    n_slots = int(slot.max()) + 1 if len(slot) else 0
    idx = pd.RangeIndex(n_slots)
    out = pd.DataFrame({
        "ts": t0 + pd.to_timedelta(idx.to_numpy() * cadence_s, unit="s"),
        "value_m": first["value_m"].reindex(idx).to_numpy(),
        "rainfall_mm": first["rainfall_mm"].reindex(idx).to_numpy(),
        "n_dup": n_dup.reindex(idx, fill_value=0).to_numpy(),
        "out_of_order": ooo_slot.reindex(idx, fill_value=False).to_numpy().astype(bool),
    })
    out["observed"] = out["value_m"].notna()
    out["y"] = orient(out["value_m"], level_kind)
    return out
