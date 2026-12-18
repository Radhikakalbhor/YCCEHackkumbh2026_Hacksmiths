"""QC engine: run L1 → L2 → L3 on one station's readings (§3.2)."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from backend.ingest.mapper import detect_cadence_s
from backend.qc import iforest
from backend.qc.regularize import regularize
from backend.qc.rules import l1_rules
from backend.qc.stats import l2_stats


@dataclass
class LayerResult:
    grid: pd.DataFrame
    l1: pd.DataFrame
    l2: pd.DataFrame
    l3: pd.DataFrame | None
    cadence_s: int
    level_kind: str

    def frame(self) -> pd.DataFrame:
        parts = [self.grid, self.l1, self.l2] + ([self.l3] if self.l3 is not None else [])
        return pd.concat(parts, axis=1)


def run_layers(df: pd.DataFrame, cadence_s: int | None = None, level_kind: str = "depth",
               with_l3: bool = True) -> LayerResult:
    """df: one station in arrival order with columns timestamp, water_level_m[, rainfall_mm]."""
    cadence_s = int(cadence_s or detect_cadence_s(df["timestamp"]))
    g = regularize(df, cadence_s, level_kind)
    l1 = l1_rules(g, cadence_s, level_kind)
    l2 = l2_stats(g, cadence_s)
    l3 = None
    if with_l3:
        feats = iforest.window_features(l1, l2, cadence_s)
        s = iforest.score(feats)
        l3 = pd.DataFrame({"iforest_score": s, "l3_flag": s > 0.1}, index=g.index)
        l3.loc[~g["observed"], ["iforest_score", "l3_flag"]] = [0.0, False]
    return LayerResult(g, l1, l2, l3, cadence_s, level_kind)
