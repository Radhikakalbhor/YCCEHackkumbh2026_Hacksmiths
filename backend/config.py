"""Central configuration (env-overridable)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("NEERSETU_DB", ROOT / "data" / "processed" / "neersetu.db"))
MODELS_DIR = Path(os.environ.get("NEERSETU_MODELS", ROOT / "models"))
RAW_DIR = ROOT / "data" / "raw"

# Physical / QC defaults (§3.2). Rates are expressed per hour so they scale with any cadence.
DEPTH_MIN_M = 0.0
DEPTH_MAX_M = float(os.environ.get("NEERSETU_DEPTH_MAX", 150.0))
MAX_RATE_M_PER_H = 2.0 / 6.0          # >2 m per 6 h is physically implausible for an aquifer
MAX_DEPLETION_RATE_M_PER_H = 0.5 / 24  # plausible pumping drawdown upper bound (~0.5 m/day)
DEFAULT_CADENCE_S = 6 * 3600
FLATLINE_N = 4
CONFIRM_K = 4                          # confirmation window (readings)
NEIGHBOR_RADIUS_KM = 25.0
