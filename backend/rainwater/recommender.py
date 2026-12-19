"""Pure-Python rule-based Rainwater Harvesting & Recharge structure recommender.

No web framework or database imports are permitted in this module. Reuses outputs
already produced by ``backend.rainwater.calculator`` without recomputing harvestable
volumes, enforces explicit missing-input confidence penalties, never fabricates
missing site characteristics, and cites CGWB / BIS / ICAR rules declaratively from
``backend/rainwater/rules_config.json``.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from backend.rainwater.calculator import ValidationError

RULES_CONFIG_PATH = Path(__file__).resolve().with_name("rules_config.json")

SUITABILITY_RANK = {
    "High": 3,
    "Medium": 2,
    "Low": 1,
    "Not recommended": 0,
}

ALL_DOMAIN_INPUTS: tuple[str, ...] = (
    "annual_rainfall_mm",
    "roof_area_m2",
    "soil_permeability",
    "slope_pct",
    "geology_aquifer",
    "open_land_area_m2",
    "groundwater_depth_m_bgl",
    "water_quality",
)

PERMEABLE_AQUIFERS = {"alluvial", "weathered_basalt", "fractured_hard_rock", "sedimentary"}
LOW_PERMEABILITY_AQUIFERS = {"clay_aquitard", "massive_unfractured_rock"}


@lru_cache(maxsize=1)
def load_rules_config() -> dict[str, Any]:
    """Load and cache declarative structure recommendation rules and thresholds."""
    return json.loads(RULES_CONFIG_PATH.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class SiteConditions:
    """Optional hydrogeological & site context for structure screening.

    Any omitted field remains ``None`` (never guessed) and lowers confidence.
    Optional ``channel_width_m`` and ``catchment_area_ha`` enable hydraulic
    check-dam geometry only when supplied.
    """

    soil_permeability: str | None = None
    soil_infiltration_mm_per_hr: float | None = None
    slope_pct: float | None = None
    geology_aquifer: str | None = None
    open_land_area_m2: float | None = None
    groundwater_depth_m_bgl: float | None = None
    water_quality: str | None = None
    channel_width_m: float | None = None
    catchment_area_ha: float | None = None


def _opt_finite(value: Any, name: str, lo: float | None = None, hi: float | None = None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValidationError(f"{name} must be numeric, got bool.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{name} must be numeric.") from exc
    if not math.isfinite(num):
        raise ValidationError(f"{name} must be finite, got {value!r}.")
    if lo is not None and num < lo:
        raise ValidationError(f"{name} must be >= {lo}, got {num}.")
    if hi is not None and num > hi:
        raise ValidationError(f"{name} must be <= {hi}, got {num}.")
    return num


def _normalize_permeability(site: SiteConditions, cfg: dict[str, Any]) -> str | None:
    if site.soil_infiltration_mm_per_hr is not None:
        inf = _opt_finite(site.soil_infiltration_mm_per_hr, "soil_infiltration_mm_per_hr", lo=0.0)
        assert inf is not None
        th = cfg["soil_infiltration_thresholds_mm_per_hr"]
        if inf >= float(th["high_min"]):
            return "high"
        if inf >= float(th["moderate_min"]):
            return "moderate"
        return "low"
    if site.soil_permeability is None or not str(site.soil_permeability).strip():
        return None
    raw = str(site.soil_permeability).strip().lower().replace("-", "_").replace(" ", "_")
    mapping = {
        "high": "high",
        "sandy": "high",
        "gravel": "high",
        "coarse": "high",
        "moderate": "moderate",
        "medium": "moderate",
        "loam": "moderate",
        "sandy_loam": "moderate",
        "low": "low",
        "clay": "low",
        "black_cotton": "low",
        "heavy_clay": "low",
        "impermeable": "low",
    }
    if raw not in mapping:
        raise ValidationError(
            f"Unknown soil_permeability {site.soil_permeability!r}; use high, moderate, low, or common texture labels."
        )
    return mapping[raw]


def _normalize_geology(raw: str | None) -> str | None:
    if raw is None or not str(raw).strip():
        return None
    key = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "alluvial": "alluvial",
        "alluvium": "alluvial",
        "basalt": "weathered_basalt",
        "weathered_basalt": "weathered_basalt",
        "deccan_basalt": "weathered_basalt",
        "hard_rock": "fractured_hard_rock",
        "fractured_hard_rock": "fractured_hard_rock",
        "granite_gneiss": "fractured_hard_rock",
        "sedimentary": "sedimentary",
        "sandstone": "sedimentary",
        "limestone": "sedimentary",
        "clay_aquitard": "clay_aquitard",
        "clay": "clay_aquitard",
        "massive_unfractured_rock": "massive_unfractured_rock",
        "massive_rock": "massive_unfractured_rock",
    }
    if key not in aliases:
        raise ValidationError(f"Unknown geology_aquifer {raw!r}.")
    return aliases[key]


def _normalize_water_quality(raw: str | None) -> str | None:
    if raw is None or not str(raw).strip():
        return None
    key = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "potable_safe": "potable_safe",
        "good": "potable_safe",
        "safe": "potable_safe",
        "acceptable": "acceptable_for_recharge",
        "acceptable_for_recharge": "acceptable_for_recharge",
        "fair": "acceptable_for_recharge",
        "marginal": "acceptable_for_recharge",
        "contaminated": "contaminated_or_saline",
        "contaminated_or_saline": "contaminated_or_saline",
        "saline": "contaminated_or_saline",
        "polluted": "contaminated_or_saline",
        "poor": "contaminated_or_saline",
    }
    if key not in aliases:
        raise ValidationError(f"Unknown water_quality {raw!r}.")
    return aliases[key]


def _extract_calculator_context(calc_result: Mapping[str, Any]) -> dict[str, Any]:
    """Read already-computed calculator fields without recomputing V_m3."""
    try:
        inputs = calc_result["inputs"]
        ann_rain = _opt_finite(inputs["annual_rainfall_mm"]["value"], "annual_rainfall_mm", lo=0.0)
        roof_area = _opt_finite(inputs["roof_area_m2"]["value"], "roof_area_m2", lo=0.0)
        net_m3 = _opt_finite(calc_result["annual_harvestable"]["net_after_first_flush_m3"], "net_after_first_flush_m3", lo=0.0)
        rech_m3 = _opt_finite(
            calc_result["recharge_potential_separate"]["standalone_recharge_potential_m3"],
            "standalone_recharge_potential_m3",
            lo=0.0,
        )
        sizing = calc_result.get("storage_sizing") or {}
        tank_m3 = sizing.get("recommended_tank_m3") if sizing.get("available") else None
    except (KeyError, TypeError) as exc:
        raise ValidationError(
            "calc_result must be the structured dict returned by calculate_rainwater_harvesting()."
        ) from exc
    return {
        "annual_rainfall_mm": ann_rain,
        "roof_area_m2": roof_area,
        "net_harvestable_m3": net_m3,
        "standalone_recharge_m3": rech_m3,
        "recommended_tank_m3": tank_m3,
        "storage_sizing_missing": list(sizing.get("inputs_missing") or []),
    }


def _track_inputs(
    relevant: list[str],
    critical_for_high: list[str],
    values: Mapping[str, Any],
    conflicts: int,
) -> tuple[list[str], list[str], float, list[str]]:
    used = [k for k in ALL_DOMAIN_INPUTS if values.get(k) is not None]
    missing = [k for k in ALL_DOMAIN_INPUTS if values.get(k) is None]
    rel_present = sum(1 for k in relevant if values.get(k) is not None)
    rel_missing = [k for k in relevant if values.get(k) is None]
    crit_missing = [k for k in critical_for_high if values.get(k) is None]

    # Screening confidence bounded in [0.10, 0.90] based strictly on input completeness minus conflict penalty
    completeness = rel_present / max(len(relevant), 1)
    conf = 0.15 + 0.75 * completeness - 0.12 * conflicts
    conf = round(max(0.10, min(0.90, conf)), 2)
    return used, missing, conf, crit_missing if rel_missing else []


def _cap_suitability_if_critical_missing(suitability: str, crit_missing: list[str], reasons: list[str]) -> str:
    if suitability == "High" and crit_missing:
        reasons.append(
            "Suitability capped at Medium (not High) because critical site inputs are missing: "
            + ", ".join(crit_missing)
            + "."
        )
        return "Medium"
    return suitability


def _evaluate_rooftop_tank(
    cfg_entry: dict[str, Any],
    ctx: dict[str, Any],
    vals: dict[str, Any],
) -> dict[str, Any]:
    th = cfg_entry["thresholds"]
    r_mm: float | None = vals["annual_rainfall_mm"]
    a_m2: float | None = vals["roof_area_m2"]
    land_m2: float | None = vals["open_land_area_m2"]
    wq: str | None = vals["water_quality"]
    gw_m: float | None = vals["groundwater_depth_m_bgl"]
    net_m3: float | None = ctx["net_harvestable_m3"]
    tank_m3: float | None = ctx["recommended_tank_m3"]

    reasons: list[str] = []
    conflicts = 0
    suitability = "Medium"

    if r_mm is None or a_m2 is None or a_m2 <= 0.0:
        suitability = "Not recommended"
        reasons.append("Rooftop catchment requires positive roof_area_m2 and annual_rainfall_mm.")
    elif r_mm < float(th["min_rainfall_mm"]):
        suitability = "Not recommended"
        reasons.append(
            f"Annual rainfall {r_mm:.0f} mm is below BIS/CGWB screening minimum {th['min_rainfall_mm']:.0f} mm/yr for tank storage."
        )
    elif wq == "contaminated_or_saline":
        suitability = "Low"
        conflicts += 1
        reasons.append(
            "Contaminated/fouled catchment condition flagged: requires treatment, roof cleaning, and potable-safety testing before tank use."
        )
    else:
        if (
            r_mm >= float(th["high_rainfall_mm"])
            and a_m2 >= float(th["high_roof_area_m2"])
            and (net_m3 is None or net_m3 >= float(th["min_net_volume_m3_for_high"]))
        ):
            suitability = "High"
            reasons.append(
                f"Annual rainfall {r_mm:.0f} mm >= {th['high_rainfall_mm']:.0f} mm and roof area {a_m2:.1f} m2 support reliable rooftop collection."
            )
        elif r_mm >= float(th["min_rainfall_mm"]):
            suitability = "Medium"
            reasons.append(
                f"Moderate rainfall/catchment yield ({r_mm:.0f} mm/yr on {a_m2:.1f} m2); supplementary rooftop storage viable."
            )

        if land_m2 is not None and land_m2 < float(th["preferred_open_land_m2"]) and suitability == "High":
            suitability = "Medium"
            conflicts += 1
            reasons.append(
                f"Open land ({land_m2:.1f} m2 < {th['preferred_open_land_m2']:.0f} m2) limits ground tank siting; consider loft/underground or compact modular tank."
            )
        if gw_m is not None and gw_m < 3.0:
            reasons.append(
                f"Shallow water table ({gw_m:.1f} m bgl) restricts subsurface recharge; surface/elevated tank storage is preferable."
            )

    if wq is None and suitability != "Not recommended":
        reasons.append("Water quality not verified; include first-flush diverter, filtration, and lab testing before potable use.")

    # Suggested dimensions ONLY when calculator produced dry-period storage sizing
    if tank_m3 is not None and tank_m3 > 0.0:
        depth_m = 2.0
        footprint_m2 = round(tank_m3 / depth_m, 2)
        side_m = round(math.sqrt(footprint_m2), 2)
        dimensions: dict[str, Any] | None = {
            "recommended_volume_m3": round(tank_m3, 2),
            "suggested_depth_m": depth_m,
            "footprint_m2": footprint_m2,
            "nominal_plan_m": f"{side_m} m x {side_m} m x {depth_m:.1f} m",
            "assumptions": "Derived from calculator dry-period storage sizing assuming 2.0 m clear water depth.",
        }
        cost_meta = cfg_entry["cost_range"]
        cost_range = {
            "min": round(tank_m3 * float(cost_meta["min_inr_per_m3"])),
            "max": round(tank_m3 * float(cost_meta["max_inr_per_m3"])),
            "currency": cost_meta["currency"],
            "year": cost_meta["year"],
            "unit_rate_source": cost_meta["unit_rate_source"],
            "assumptions": list(cost_meta["assumptions"]) + [f"Scaled to sized tank capacity {tank_m3:.2f} m3."],
            "provenance": "estimated",
        }
    else:
        missing_sz = ctx["storage_sizing_missing"] or ["household_population", "per_capita_demand_lpcd", "dry_period_days"]
        dimensions = None
        reasons.append(
            "Dimensions omitted (null): tank sizing requires " + ", ".join(missing_sz) + "."
        )
        cost_meta = cfg_entry["cost_range"]
        cost_range = {
            "min": cost_meta["default_min_inr"],
            "max": cost_meta["default_max_inr"],
            "currency": cost_meta["currency"],
            "year": cost_meta["year"],
            "unit_rate_source": cost_meta["unit_rate_source"],
            "assumptions": list(cost_meta["assumptions"]) + [f"Band assumes {cost_meta['default_assumed_capacity_m3']}."],
            "provenance": "estimated",
        }

    used, missing, conf, crit_missing = _track_inputs(
        cfg_entry["relevant_inputs"], cfg_entry["critical_inputs_for_high"], vals, conflicts
    )
    suitability = _cap_suitability_if_critical_missing(suitability, crit_missing, reasons)
    return _format_result("rooftop_tank", cfg_entry, suitability, reasons, used, missing, conf, dimensions, cost_range)


def _evaluate_recharge_pit(
    cfg_entry: dict[str, Any],
    ctx: dict[str, Any],
    vals: dict[str, Any],
) -> dict[str, Any]:
    th = cfg_entry["thresholds"]
    r_mm: float | None = vals["annual_rainfall_mm"]
    a_m2: float | None = vals["roof_area_m2"]
    perm: str | None = vals["soil_permeability"]
    slope: float | None = vals["slope_pct"]
    land_m2: float | None = vals["open_land_area_m2"]
    gw_m: float | None = vals["groundwater_depth_m_bgl"]
    wq: str | None = vals["water_quality"]

    reasons: list[str] = []
    conflicts = 0
    suitability = "Medium"

    if wq == "contaminated_or_saline":
        suitability = "Not recommended"
        conflicts += 1
        reasons.append("Contaminated/saline runoff source: artificial recharge prohibited without verified remediation.")
    elif gw_m is not None and gw_m < float(th["min_groundwater_depth_m_bgl"]):
        suitability = "Not recommended"
        conflicts += 1
        reasons.append(
            f"Shallow water table ({gw_m:.1f} m bgl < {th['min_groundwater_depth_m_bgl']:.1f} m threshold) risks waterlogging and mounding."
        )
    elif land_m2 is not None and land_m2 < float(th["min_open_land_m2"]):
        suitability = "Not recommended"
        reasons.append(f"Insufficient open land ({land_m2:.1f} m2 < {th['min_open_land_m2']:.0f} m2) for filter pit + setback.")
    elif r_mm is not None and r_mm < float(th["min_rainfall_mm"]):
        suitability = "Low"
        reasons.append(f"Low annual rainfall ({r_mm:.0f} mm < {th['min_rainfall_mm']:.0f} mm) yields limited recharge.")
    elif slope is not None and slope > float(th["max_slope_pct"]):
        suitability = "Low"
        conflicts += 1
        reasons.append(f"Steep slope ({slope:.1f}% > {th['max_slope_pct']:.0f}%) increases erosion and runoff bypass risk.")
    elif perm == "low":
        suitability = "Low"
        conflicts += 1
        reasons.append(
            "Low surface soil permeability slows shallow pit infiltration; consider a recharge shaft piercing low-permeability clay."
        )
    else:
        if perm in ("high", "moderate") and (r_mm is None or r_mm >= float(th["high_rainfall_mm"])):
            suitability = "High"
            reasons.append("Moderate/high soil permeability with adequate vadose zone depth supports filter recharge pits.")
        else:
            suitability = "Medium"
            reasons.append("Screening conditions allow recharge pit subject to percolation test verification.")
        if a_m2 is not None and a_m2 > float(th["max_roof_area_without_multipit_m2"]):
            reasons.append(
                f"Large roof area ({a_m2:.0f} m2 > {th['max_roof_area_without_multipit_m2']:.0f} m2) will require multiple pits or trench-cum-shaft design."
            )

    if wq is None and suitability != "Not recommended":
        reasons.append("Water quality is unverified; include silt trap and filter media and confirm non-contaminated inflow.")

    # Engineering dimensions require recharge volume, permeability, open land, and depth to GW
    rech_m3 = ctx["standalone_recharge_m3"]
    if (
        suitability != "Not recommended"
        and rech_m3 is not None
        and perm is not None
        and land_m2 is not None
        and gw_m is not None
    ):
        pit_depth = round(min(3.0, max(1.5, gw_m - 1.5)), 2)
        side = 1.5 if perm == "high" else 2.0
        dimensions: dict[str, Any] | None = {
            "length_m": side,
            "width_m": side,
            "depth_m": pit_depth,
            "gross_pit_volume_m3": round(side * side * pit_depth, 2),
            "annual_target_recharge_m3": round(rech_m3, 2),
            "assumptions": "Graded boulder/gravel/coarse sand fill leaving >=1.5 m clearance above water table; storm-event surge check required.",
        }
    else:
        dimensions = None
        if suitability != "Not recommended":
            reasons.append(
                "Dimensions omitted (null): requires soil_permeability, open_land_area_m2, groundwater_depth_m_bgl, and standalone recharge volume."
            )

    cost_meta = cfg_entry["cost_range"]
    cost_range = {
        "min": cost_meta["min_inr"],
        "max": cost_meta["max_inr"],
        "currency": cost_meta["currency"],
        "year": cost_meta["year"],
        "unit_rate_source": cost_meta["unit_rate_source"],
        "assumptions": list(cost_meta["assumptions"]),
        "provenance": "estimated",
    }

    used, missing, conf, crit_missing = _track_inputs(
        cfg_entry["relevant_inputs"], cfg_entry["critical_inputs_for_high"], vals, conflicts
    )
    suitability = _cap_suitability_if_critical_missing(suitability, crit_missing, reasons)
    return _format_result("recharge_pit", cfg_entry, suitability, reasons, used, missing, conf, dimensions, cost_range)


def _evaluate_recharge_well(
    cfg_entry: dict[str, Any],
    ctx: dict[str, Any],
    vals: dict[str, Any],
) -> dict[str, Any]:
    th = cfg_entry["thresholds"]
    r_mm: float | None = vals["annual_rainfall_mm"]
    a_m2: float | None = vals["roof_area_m2"]
    perm: str | None = vals["soil_permeability"]
    geol: str | None = vals["geology_aquifer"]
    land_m2: float | None = vals["open_land_area_m2"]
    gw_m: float | None = vals["groundwater_depth_m_bgl"]
    wq: str | None = vals["water_quality"]

    reasons: list[str] = []
    conflicts = 0
    suitability = "Medium"

    if wq == "contaminated_or_saline":
        suitability = "Not recommended"
        conflicts += 1
        reasons.append(
            "Direct shaft/well recharge is strictly NOT recommended with contaminated or saline runoff (aquifer contamination risk)."
        )
    elif gw_m is not None and gw_m < float(th["min_groundwater_depth_m_bgl"]):
        suitability = "Not recommended"
        conflicts += 1
        reasons.append(
            f"Groundwater depth {gw_m:.1f} m bgl is shallower than {th['min_groundwater_depth_m_bgl']:.1f} m minimum for shaft/injection well."
        )
    elif land_m2 is not None and land_m2 < float(th["min_open_land_m2"]):
        suitability = "Not recommended"
        reasons.append(f"Open land {land_m2:.1f} m2 < {th['min_open_land_m2']:.0f} m2 needed for desilting chamber + bore setback.")
    elif geol in LOW_PERMEABILITY_AQUIFERS:
        suitability = "Low"
        conflicts += 1
        reasons.append(f"Geology/aquifer ({geol}) has low intake capacity unless a deeper fractured/sandy horizon is confirmed by litholog.")
    elif r_mm is not None and r_mm < float(th["min_rainfall_mm"]):
        suitability = "Low"
        reasons.append(f"Annual rainfall {r_mm:.0f} mm < {th['min_rainfall_mm']:.0f} mm limits shaft utilization.")
    elif a_m2 is not None and a_m2 < float(th["min_catchment_area_m2"]) and (land_m2 is None or land_m2 < 100.0):
        suitability = "Low"
        reasons.append(f"Small catchment (< {th['min_catchment_area_m2']:.0f} m2) reduces cost-effectiveness relative to a simple recharge pit.")
    else:
        deep_gw = gw_m is not None and gw_m >= float(th["preferred_groundwater_depth_m_bgl"])
        good_geol = geol in PERMEABLE_AQUIFERS
        good_wq = wq in ("potable_safe", "acceptable_for_recharge")
        if deep_gw and good_geol and good_wq and (r_mm is None or r_mm >= float(th["high_rainfall_mm"])):
            suitability = "High"
            reasons.append(
                f"Deep water table ({gw_m:.1f} m bgl) in {geol} with {wq} runoff makes a filtered recharge shaft highly effective."
            )
            if perm == "low":
                reasons.append("Shaft bypasses low-permeability surface soil to reach deeper permeable strata.")
        else:
            suitability = "Medium"
            reasons.append("Recharge well/shaft is moderately suitable; verify litholog depth and mandatory pre-filtration.")

    if wq is None and suitability != "Not recommended":
        conflicts += 1
        reasons.append("Water quality is missing: laboratory screening and dual-stage desilting/filtration are mandatory before well injection.")

    if suitability != "Not recommended" and gw_m is not None and geol is not None and wq is not None:
        dimensions: dict[str, Any] | None = {
            "desilting_filter_chamber_m": "1.5 m x 1.5 m x 2.0 m",
            "slotted_shaft_diameter_mm": 150,
            "recommended_clearance_above_water_table_m": 2.0,
            "max_unverified_shaft_depth_m": round(max(3.0, gw_m - 2.0), 1),
            "assumptions": "Preliminary shaft termination depth kept 2 m above observed groundwater level; confirm confined/unconfined lithology before drilling.",
        }
    else:
        dimensions = None
        if suitability != "Not recommended":
            reasons.append("Dimensions omitted (null): requires groundwater_depth_m_bgl, geology_aquifer, and water_quality.")

    cost_meta = cfg_entry["cost_range"]
    cost_range = {
        "min": cost_meta["min_inr"],
        "max": cost_meta["max_inr"],
        "currency": cost_meta["currency"],
        "year": cost_meta["year"],
        "unit_rate_source": cost_meta["unit_rate_source"],
        "assumptions": list(cost_meta["assumptions"]),
        "provenance": "estimated",
    }

    used, missing, conf, crit_missing = _track_inputs(
        cfg_entry["relevant_inputs"], cfg_entry["critical_inputs_for_high"], vals, conflicts
    )
    suitability = _cap_suitability_if_critical_missing(suitability, crit_missing, reasons)
    return _format_result("recharge_well", cfg_entry, suitability, reasons, used, missing, conf, dimensions, cost_range)


def _evaluate_percolation_tank(
    cfg_entry: dict[str, Any],
    ctx: dict[str, Any],
    vals: dict[str, Any],
) -> dict[str, Any]:
    th = cfg_entry["thresholds"]
    r_mm: float | None = vals["annual_rainfall_mm"]
    perm: str | None = vals["soil_permeability"]
    slope: float | None = vals["slope_pct"]
    geol: str | None = vals["geology_aquifer"]
    land_m2: float | None = vals["open_land_area_m2"]
    gw_m: float | None = vals["groundwater_depth_m_bgl"]
    wq: str | None = vals["water_quality"]

    reasons: list[str] = []
    conflicts = 0
    suitability = "Medium"

    if wq == "contaminated_or_saline":
        suitability = "Not recommended"
        conflicts += 1
        reasons.append("Contaminated runoff unsuitable for unlined community percolation basin.")
    elif land_m2 is not None and land_m2 < float(th["min_open_land_m2"]):
        suitability = "Not recommended"
        reasons.append(
            f"Open land area {land_m2:.0f} m2 is below CGWB community percolation tank screening threshold ({th['min_open_land_m2']:.0f} m2)."
        )
    elif slope is not None and slope > float(th["max_slope_pct"]):
        suitability = "Not recommended"
        conflicts += 1
        reasons.append(f"Terrain slope {slope:.1f}% exceeds {th['max_slope_pct']:.0f}% limit for safe percolation tank impoundment.")
    elif gw_m is not None and gw_m < float(th["min_groundwater_depth_m_bgl"]):
        suitability = "Not recommended"
        conflicts += 1
        reasons.append(f"Shallow water table ({gw_m:.1f} m bgl < {th['min_groundwater_depth_m_bgl']:.0f} m) leaves no vadose storage.")
    elif perm == "low" or geol in LOW_PERMEABILITY_AQUIFERS:
        suitability = "Low"
        conflicts += 1
        reasons.append("Low permeability / confining strata limits percolation efficiency; evaporation losses will dominate.")
    elif r_mm is not None and r_mm < float(th["min_rainfall_mm"]):
        suitability = "Low"
        reasons.append(f"Annual rainfall {r_mm:.0f} mm < {th['min_rainfall_mm']:.0f} mm limits reliable basin filling.")
    else:
        if (
            perm in ("high", "moderate")
            and geol in PERMEABLE_AQUIFERS
            and (slope is not None and slope <= float(th["high_slope_pct"]))
            and (land_m2 is not None and land_m2 >= float(th["high_open_land_m2"]))
            and (gw_m is not None and gw_m >= float(th["preferred_groundwater_depth_m_bgl"]))
            and (r_mm is None or r_mm >= float(th["high_rainfall_mm"]))
        ):
            suitability = "High"
            reasons.append("Gentle slope, ample open land, permeable strata, and >=5 m unsaturated depth favor a percolation tank.")
        else:
            suitability = "Medium"
            reasons.append("Moderate screening suitability for a percolation tank; confirm catchment runoff yield and soil infiltration rate.")

    if suitability != "Not recommended" and all(
        vals[k] is not None for k in ("open_land_area_m2", "slope_pct", "soil_permeability", "groundwater_depth_m_bgl")
    ):
        basin_area_m2 = round(float(land_m2) * 0.60, 1)
        depth_m = 2.0 if float(gw_m) < 6.0 else 2.5
        dimensions: dict[str, Any] | None = {
            "submergence_area_m2": basin_area_m2,
            "design_depth_m": depth_m,
            "nominal_storage_capacity_m3": round(basin_area_m2 * depth_m * 0.75, 1),
            "assumptions": "Assumes 60% of available land for basin footprint, 0.75 trapezoidal prism factor, plus earthen bund and waste weir.",
        }
    else:
        dimensions = None
        if suitability != "Not recommended":
            reasons.append("Dimensions omitted (null): requires open_land_area_m2, slope_pct, soil_permeability, and groundwater_depth_m_bgl.")

    cost_meta = cfg_entry["cost_range"]
    cost_range = {
        "min": cost_meta["min_inr"],
        "max": cost_meta["max_inr"],
        "currency": cost_meta["currency"],
        "year": cost_meta["year"],
        "unit_rate_source": cost_meta["unit_rate_source"],
        "assumptions": list(cost_meta["assumptions"]),
        "provenance": "estimated",
    }

    used, missing, conf, crit_missing = _track_inputs(
        cfg_entry["relevant_inputs"], cfg_entry["critical_inputs_for_high"], vals, conflicts
    )
    suitability = _cap_suitability_if_critical_missing(suitability, crit_missing, reasons)
    return _format_result("percolation_tank", cfg_entry, suitability, reasons, used, missing, conf, dimensions, cost_range)


def _evaluate_farm_pond(
    cfg_entry: dict[str, Any],
    ctx: dict[str, Any],
    vals: dict[str, Any],
) -> dict[str, Any]:
    th = cfg_entry["thresholds"]
    r_mm: float | None = vals["annual_rainfall_mm"]
    perm: str | None = vals["soil_permeability"]
    slope: float | None = vals["slope_pct"]
    land_m2: float | None = vals["open_land_area_m2"]
    gw_m: float | None = vals["groundwater_depth_m_bgl"]

    reasons: list[str] = []
    conflicts = 0
    suitability = "Medium"

    if land_m2 is not None and land_m2 < float(th["min_open_land_m2"]):
        suitability = "Not recommended"
        reasons.append(f"Open land {land_m2:.0f} m2 < {th['min_open_land_m2']:.0f} m2 minimum for dugout pond and bund.")
    elif slope is not None and slope > float(th["max_slope_pct"]):
        suitability = "Not recommended"
        conflicts += 1
        reasons.append(f"Slope {slope:.1f}% > {th['max_slope_pct']:.0f}% causes excessive cut/fill and bank erosion.")
    elif r_mm is not None and r_mm < float(th["min_rainfall_mm"]):
        suitability = "Low"
        reasons.append(f"Low annual rainfall ({r_mm:.0f} mm < {th['min_rainfall_mm']:.0f} mm) reduces dependable farm pond fill.")
    elif perm == "high":
        suitability = "Low"
        conflicts += 1
        reasons.append(
            "High soil permeability causes rapid seepage loss for unlined farm ponds; HDPE/clay lining is needed if surface irrigation storage is the goal."
        )
    else:
        low_seepage = perm in ("low", "moderate")
        gentle = slope is not None and slope <= float(th["preferred_slope_pct"])
        ample_land = land_m2 is not None and land_m2 >= float(th["high_open_land_m2"])
        if low_seepage and gentle and ample_land and (r_mm is None or r_mm >= float(th["high_rainfall_mm"])):
            suitability = "High"
            reasons.append(
                f"Low/moderate permeability soil ({perm}), gentle slope ({slope:.1f}%), and {land_m2:.0f} m2 open land retain surface runoff well."
            )
        else:
            suitability = "Medium"
            reasons.append("Farm pond is feasible for protective agricultural storage; verify micro-catchment runoff area.")
        if gw_m is not None and gw_m < float(th["min_groundwater_depth_m_bgl"]):
            suitability = "Low" if suitability == "High" else suitability
            conflicts += 1
            reasons.append(f"Very shallow groundwater ({gw_m:.1f} m bgl) may cause bank seepage/uplift.")

    if suitability != "Not recommended" and land_m2 is not None and slope is not None and perm is not None:
        top_area = min(900.0, round(float(land_m2) * 0.35, 1))
        side_m = round(math.sqrt(top_area), 1)
        depth_m = 3.0 if (gw_m is None or gw_m > 3.5) else 2.0
        # 1:1 side slope prism estimate
        bottom_side = max(2.0, round(side_m - 2 * depth_m, 1))
        vol_m3 = round((depth_m / 6.0) * (side_m**2 + bottom_side**2 + (side_m + bottom_side) ** 2), 1)
        dimensions: dict[str, Any] | None = {
            "top_plan_m": f"{side_m} m x {side_m} m",
            "bottom_plan_m": f"{bottom_side} m x {bottom_side} m",
            "depth_m": depth_m,
            "estimated_storage_m3": vol_m3,
            "assumptions": "Assumes 35% of available open land for top footprint, 1:1 side slopes, silt trap, and stone-pitched inlet.",
        }
    else:
        dimensions = None
        if suitability != "Not recommended":
            reasons.append("Dimensions omitted (null): requires open_land_area_m2, slope_pct, and soil_permeability.")

    cost_meta = cfg_entry["cost_range"]
    cost_range = {
        "min": cost_meta["min_inr"],
        "max": cost_meta["max_inr"],
        "currency": cost_meta["currency"],
        "year": cost_meta["year"],
        "unit_rate_source": cost_meta["unit_rate_source"],
        "assumptions": list(cost_meta["assumptions"]),
        "provenance": "estimated",
    }

    used, missing, conf, crit_missing = _track_inputs(
        cfg_entry["relevant_inputs"], cfg_entry["critical_inputs_for_high"], vals, conflicts
    )
    suitability = _cap_suitability_if_critical_missing(suitability, crit_missing, reasons)
    return _format_result("farm_pond", cfg_entry, suitability, reasons, used, missing, conf, dimensions, cost_range)


def _evaluate_check_dam(
    cfg_entry: dict[str, Any],
    ctx: dict[str, Any],
    vals: dict[str, Any],
    site: SiteConditions,
) -> dict[str, Any]:
    th = cfg_entry["thresholds"]
    r_mm: float | None = vals["annual_rainfall_mm"]
    slope: float | None = vals["slope_pct"]
    geol: str | None = vals["geology_aquifer"]
    land_m2: float | None = vals["open_land_area_m2"]
    gw_m: float | None = vals["groundwater_depth_m_bgl"]
    wq: str | None = vals["water_quality"]

    reasons: list[str] = []
    conflicts = 0
    suitability = "Medium"

    if wq == "contaminated_or_saline":
        suitability = "Not recommended"
        conflicts += 1
        reasons.append("Polluted/saline drainage flow should not be impounded for groundwater recharge without upstream treatment.")
    elif land_m2 is not None and land_m2 < float(th["min_open_land_m2"]):
        suitability = "Not recommended"
        reasons.append(f"Open stream corridor land {land_m2:.0f} m2 < {th['min_open_land_m2']:.0f} m2 required for barrier wing-walls & ponding.")
    elif slope is not None and (slope < float(th["min_slope_pct"]) or slope > float(th["max_slope_pct"])):
        suitability = "Not recommended"
        conflicts += 1
        reasons.append(
            f"Stream bed slope {slope:.1f}% is outside CGWB check-dam range ({th['min_slope_pct']:.1f}%-{th['max_slope_pct']:.0f}%)."
        )
    elif r_mm is not None and r_mm < float(th["min_rainfall_mm"]):
        suitability = "Low"
        reasons.append(f"Annual rainfall {r_mm:.0f} mm < {th['min_rainfall_mm']:.0f} mm yields intermittent/insufficient stream flow.")
    elif geol in LOW_PERMEABILITY_AQUIFERS:
        suitability = "Low"
        conflicts += 1
        reasons.append(f"Underlying {geol} offers low streambed recharge unless jointed strata occur.")
    else:
        ideal_slope = slope is not None and float(th["ideal_slope_min_pct"]) <= slope <= float(th["ideal_slope_max_pct"])
        good_gw = gw_m is not None and gw_m >= float(th["min_groundwater_depth_m_bgl"])
        good_geol = geol in PERMEABLE_AQUIFERS
        good_land = land_m2 is not None and land_m2 >= float(th["high_open_land_m2"])
        if ideal_slope and good_gw and good_geol and good_land and (r_mm is None or r_mm >= float(th["high_rainfall_mm"])):
            suitability = "High"
            reasons.append(
                f"Drainage slope {slope:.1f}%, {geol} strata, and water depth {gw_m:.1f} m bgl suit a masonry check dam across a 1st/2nd-order stream."
            )
        else:
            suitability = "Medium"
            reasons.append("Screening conditions may support a check dam; requires field stream cross-section and flood-peak survey.")

    ch_w = _opt_finite(site.channel_width_m, "channel_width_m", lo=1.0, hi=100.0)
    catch_ha = _opt_finite(site.catchment_area_ha, "catchment_area_ha", lo=0.5, hi=50000.0)
    if suitability != "Not recommended" and ch_w is not None and catch_ha is not None and slope is not None:
        crest_h = 1.5 if slope >= 5.0 else 2.0
        dimensions: dict[str, Any] | None = {
            "channel_spillway_width_m": round(ch_w, 1),
            "suggested_crest_height_m": crest_h,
            "approximate_backwater_throw_m": round((crest_h / (max(slope, 0.5) / 100.0)), 1),
            "catchment_area_ha": catch_ha,
            "assumptions": "Preliminary backwater length H/S assuming uniform channel bed slope; flood spillway sizing requires IDF hydrological design.",
        }
    else:
        dimensions = None
        if suitability != "Not recommended":
            reasons.append(
                "Dimensions omitted (null): requires stream channel_width_m, catchment_area_ha, and bed slope_pct."
            )

    cost_meta = cfg_entry["cost_range"]
    cost_range = {
        "min": cost_meta["min_inr"],
        "max": cost_meta["max_inr"],
        "currency": cost_meta["currency"],
        "year": cost_meta["year"],
        "unit_rate_source": cost_meta["unit_rate_source"],
        "assumptions": list(cost_meta["assumptions"]),
        "provenance": "estimated",
    }

    used, missing, conf, crit_missing = _track_inputs(
        cfg_entry["relevant_inputs"], cfg_entry["critical_inputs_for_high"], vals, conflicts
    )
    suitability = _cap_suitability_if_critical_missing(suitability, crit_missing, reasons)
    return _format_result("check_dam", cfg_entry, suitability, reasons, used, missing, conf, dimensions, cost_range)


def _format_result(
    structure: str,
    cfg_entry: dict[str, Any],
    suitability: str,
    reasons: list[str],
    inputs_used: list[str],
    inputs_missing: list[str],
    confidence: float,
    suggested_dimensions: dict[str, Any] | None,
    cost_range: dict[str, Any],
) -> dict[str, Any]:
    disclaimer = str(load_rules_config()["disclaimer"])
    return {
        "structure": structure,
        "label": str(cfg_entry["label"]),
        "suitability": suitability,
        "reasons": reasons,
        "basis": list(cfg_entry["basis"]),
        "inputs_used": inputs_used,
        "inputs_missing": inputs_missing,
        "confidence": confidence,
        "suggested_dimensions": suggested_dimensions,
        "cost_range": cost_range,
        "disclaimer": disclaimer,
        "provenance": "estimated",
    }


def recommend_structures(
    calc_result: Mapping[str, Any],
    site: SiteConditions | None = None,
) -> dict[str, Any]:
    """Evaluate all 6 RWH & recharge structures using calculator outputs + site inputs.

    Reuses ``calc_result`` from ``calculate_rainwater_harvesting()`` rather than
    recomputing runoff volumes. Missing site inputs lower confidence and are explicitly
    enumerated in ``inputs_missing``; nothing is ever guessed.
    """
    cfg = load_rules_config()
    ctx = _extract_calculator_context(calc_result)
    site_in = site or SiteConditions()

    perm = _normalize_permeability(site_in, cfg)
    slope = _opt_finite(site_in.slope_pct, "slope_pct", lo=0.0, hi=100.0)
    geol = _normalize_geology(site_in.geology_aquifer)
    land = _opt_finite(site_in.open_land_area_m2, "open_land_area_m2", lo=0.0)
    gw_m = _opt_finite(site_in.groundwater_depth_m_bgl, "groundwater_depth_m_bgl", lo=0.0, hi=500.0)
    wq = _normalize_water_quality(site_in.water_quality)

    vals: dict[str, Any] = {
        "annual_rainfall_mm": ctx["annual_rainfall_mm"],
        "roof_area_m2": ctx["roof_area_m2"],
        "soil_permeability": perm,
        "slope_pct": slope,
        "geology_aquifer": geol,
        "open_land_area_m2": land,
        "groundwater_depth_m_bgl": gw_m,
        "water_quality": wq,
    }

    s_cfg = cfg["structures"]
    results = [
        _evaluate_rooftop_tank(s_cfg["rooftop_tank"], ctx, vals),
        _evaluate_recharge_pit(s_cfg["recharge_pit"], ctx, vals),
        _evaluate_recharge_well(s_cfg["recharge_well"], ctx, vals),
        _evaluate_percolation_tank(s_cfg["percolation_tank"], ctx, vals),
        _evaluate_farm_pond(s_cfg["farm_pond"], ctx, vals),
        _evaluate_check_dam(s_cfg["check_dam"], ctx, vals, site_in),
    ]

    # Deterministic ranking: suitability desc, confidence desc, fixed config order asc
    order_idx = {name: i for i, name in enumerate(cfg["structures_order"])}
    results.sort(
        key=lambda r: (-SUITABILITY_RANK[r["suitability"]], -r["confidence"], order_idx.get(r["structure"], 99))
    )

    return {
        "reused_calculator_summary": {
            "annual_rainfall_mm": ctx["annual_rainfall_mm"],
            "roof_area_m2": ctx["roof_area_m2"],
            "net_after_first_flush_m3": ctx["net_harvestable_m3"],
            "standalone_recharge_potential_m3": ctx["standalone_recharge_m3"],
            "recommended_tank_m3": ctx["recommended_tank_m3"],
        },
        "site_inputs_normalized": vals,
        "disclaimer": str(cfg["disclaimer"]),
        "recommendations": results,
    }
