"""Central configuration (env-overridable)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_PUBLISHABLE_KEY = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")
SUPABASE_SECRET_KEY = os.environ.get("SUPABASE_SECRET_KEY", "")
SUPABASE_JWKS_URL = os.environ.get("SUPABASE_JWKS_URL", "")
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

# ---------------------------------------------------------------- seasonal (manual-survey) series
# CGWB manual monitoring schedule: pre-monsoon (May), monsoon (August), post-monsoon kharif (November),
# post-monsoon rabi (January of the following year). Exact survey dates are NOT known for seasonal files, so each
# reading carries a NOMINAL period [start, end] (MM-DD, year offset) and is never interpolated to finer cadence.
SEASONS: dict[str, dict] = {
    "pre":       {"label": "pre-monsoon",             "start": "04-01", "end": "05-31", "year_offset": 0, "order": 0},
    "monsoon":   {"label": "monsoon",                 "start": "08-01", "end": "08-31", "year_offset": 0, "order": 1},
    "post":      {"label": "post-monsoon (kharif)",   "start": "10-01", "end": "11-30", "year_offset": 0, "order": 2},
    "post_rabi": {"label": "post-monsoon (rabi)",     "start": "01-01", "end": "01-31", "year_offset": 1, "order": 3},
}
SEASON_ALIASES: dict[str, list[str]] = {
    "pre": ["pre", "pre_monsoon", "premonsoon", "pre_mon", "premon", "may", "summer"],
    "monsoon": ["monsoon", "mon", "during_monsoon", "aug", "august"],
    "post": ["post", "post_monsoon", "postmonsoon", "post_mon", "postmon", "post_monsoon_kharif", "kharif", "nov",
             "november"],
    "post_rabi": ["post_rabi", "post_monsoon_rabi", "rabi", "jan", "january"],
}
# Survey status → reading quality flag. Anything not listed becomes UNKNOWN_STATUS (kept, flagged, never dropped).
STATUS_FLAGS: dict[str, str] = {
    "measured": "OK", "ok": "OK", "observed": "OK", "valid": "OK",
    "missing": "MISSING", "na": "MISSING", "n_a": "MISSING", "nan": "MISSING", "not_measured": "MISSING",
    "dry": "DRY",
    "exceeds_well_depth": "CENSORED_DEEP",
    "negative": "NEGATIVE",
    "damage": "WELL_UNUSABLE", "damaged": "WELL_UNUSABLE", "collapsed": "WELL_UNUSABLE",
    "abandoned": "WELL_UNUSABLE", "closed": "WELL_UNUSABLE", "buried": "WELL_UNUSABLE", "filled_up": "WELL_UNUSABLE",
}
SEASONAL_DEPTH_MAX_M = float(os.environ.get("NEERSETU_SEASONAL_DEPTH_MAX", 300.0))
SEASONAL_OUTLIER_Z = 5.0             # robust z vs the station's own PRIOR same-season values
SEASONAL_OUTLIER_MIN_M = 5.0         # ... and at least this far from their median
SEASONAL_MAD_FLOOR_M = 1.0
SEASONAL_JUMP_MIN_M = 10.0           # year-over-year same-season change AND change from previous reading
SEASONAL_JUMP_FRAC = 0.5             # ... must both exceed max(MIN_M, FRAC × previous depth)
SEASONAL_MIN_YEARS_CONFIDENT = 5     # forecasts / anomaly alerts need this many usable years
# Long-term decline categories (m/yr deepening) ≈ CGWB decadal-fluctuation bins of 2 m and 4 m per decade.
SEASONAL_RISK_SLOPE_M_PER_YR = {"Moderate": 0.1, "High": 0.2, "Critical": 0.4}
SEASONAL_TREND_P = 0.1               # Mann-Kendall significance for a trend to count

# ---------------------------------------------------------------- weather intelligence (all values configurable)
WEATHER = {
    "cell_deg": 0.25,                      # station -> grid cell snapping
    "cycle": ["pre", "post"],              # seasons whose inter-survey intervals drive level change
    "history_start": int(os.environ.get("NEERSETU_WEATHER_START", 2015)),   # covers Atal 2015-2022 + Vidarbha
    "daily_store_start": int(os.environ.get("NEERSETU_WEATHER_DAILY_START", 2021)),  # daily rows kept in DB from here
    "normals_baseline": (1991, 2020),      # WMO standard period, from IMD gridded data
    "normals_min_years": 10,               # fewer years -> low_confidence
    "dry_day_mm": 2.5,                     # rain < this = dry day (IMD rainy-day threshold)
    "heat_day_c": 40.0,                    # Tmax >= this = heat day
    "deficit_pct": -20.0,                  # seasonal rainfall <= normal - 20% = "deficient" (IMD category boundary)
    "large_deficit_pct": -60.0,
    "dry_spell_days": (15, 21, 30),        # consecutive dry days -> Watch / Warning / Critical (outside monsoon x2)
    "stale_days": 10,                      # observed weather older than this -> weather alerts suppressed
    "forecast_stale_hours": 36,
    "min_n_corr": 5,                       # correlations with n < this are reported as insufficient
    "local_dir": str(ROOT / "data" / "weather_local"),   # full daily history + forecast archive (Parquet/DuckDB)
    "supabase_cap_mb": float(os.environ.get("NEERSETU_WEATHER_CAP_MB", 20)),  # hard cap for ALL weather tables
    "forecast_features_on": [],           # horizons where weather features beat groundwater-only (set from eval)
    "archive_pause_s": 65.0,               # 1 cell/request ~83 weighted calls -> stay < 5,000/h
}
