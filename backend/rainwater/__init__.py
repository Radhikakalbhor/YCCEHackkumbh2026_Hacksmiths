"""Rainwater Harvesting & Recharge Planner package."""
from backend.rainwater.calculator import (
    CoefficientResolution,
    RainwaterCalculationInput,
    ValidationError,
    calculate_harvestable_volume_m3,
    calculate_rainwater_harvesting,
    litres_to_m3,
    m3_to_litres,
    resolve_runoff_coefficient,
)
from backend.rainwater.config import (
    load_rainwater_norms,
    normalize_roof_type,
    supported_roof_types,
)
from backend.rainwater.recommender import (
    SiteConditions,
    load_rules_config,
    recommend_structures,
)

__all__ = [
    "CoefficientResolution",
    "RainwaterCalculationInput",
    "SiteConditions",
    "ValidationError",
    "calculate_harvestable_volume_m3",
    "calculate_rainwater_harvesting",
    "litres_to_m3",
    "load_rainwater_norms",
    "load_rules_config",
    "m3_to_litres",
    "normalize_roof_type",
    "recommend_structures",
    "resolve_runoff_coefficient",
    "supported_roof_types",
]
