"""Pure-Python Rainwater Harvesting & Recharge volume calculation engine.

No web framework or database imports are permitted in this module. Every quantity
carries explicit units in field/argument names and an explicit data provenance tag
(``measured``, ``reference``, ``estimated``, or ``simulated``).

Core formula:
    V_m3 = R_mm * A_m2 * C / 1000.0
    V_litres = V_m3 * 1000.0

Water-budget conservation invariant (no double counting):
    harvestable_m3 = stored_m3 + recharge_m3 + losses_m3
    storage_fraction + recharge_fraction + first_flush_loss_fraction + overflow_loss_fraction == 1.0
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from backend.rainwater.config import (
    MONTH_NAMES,
    load_rainwater_norms,
    normalize_roof_type,
)


class ValidationError(ValueError):
    """Raised when rainwater calculation inputs violate physical or domain bounds."""


@dataclass(frozen=True)
class CoefficientResolution:
    """Resolved runoff coefficient and whether a reference default or override was used."""

    roof_type_normalized: str
    value: float
    source: str
    origin: str  # "reference_default" or "user_override"
    provenance: str
    reference_range: list[float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "roof_type": self.roof_type_normalized,
            "value": self.value,
            "source": self.source,
            "origin": self.origin,
            "provenance": self.provenance,
            "reference_range": self.reference_range,
        }


@dataclass(frozen=True)
class RainwaterCalculationInput:
    """Validated inputs for a site rainwater harvesting calculation."""

    annual_rainfall_mm: float
    roof_area_m2: float
    roof_type: str = "rcc_concrete"
    runoff_coefficient_override: float | None = None
    rainfall_provenance: str = "estimated"
    area_provenance: str = "measured"
    first_flush_loss_fraction: float | None = None
    monthly_rainfall_mm: Sequence[float] | Mapping[int | str, float] | None = None
    household_population: int | float | None = None
    per_capita_demand_lpcd: float | None = None
    dry_period_days: float | None = None
    storage_fraction_override: float | None = None
    recharge_fraction_override: float | None = None
    recharge_capture_efficiency: float | None = None
    enable_storage: bool = True
    enable_recharge: bool = True
    custom_assumptions: list[str] = field(default_factory=list)


def _require_finite_number(value: Any, field_name: str) -> float:
    """Validate that ``value`` is a finite real number (rejects bool, None, NaN, +/-inf)."""
    if value is None or isinstance(value, bool):
        raise ValidationError(f"{field_name} must be a finite real number, got {type(value).__name__}.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field_name} must be a numeric value.") from exc
    if not math.isfinite(num):
        raise ValidationError(f"{field_name} must be finite (NaN/Inf rejected), got {value!r}.")
    return num


def _require_provenance(tag: str, field_name: str) -> str:
    allowed = {"measured", "reference", "estimated", "simulated"}
    if tag not in allowed:
        raise ValidationError(f"{field_name} provenance must be one of {sorted(allowed)}, got {tag!r}.")
    return tag


def m3_to_litres(volume_m3: float) -> float:
    """Convert cubic metres (m3) to litres (L)."""
    v = _require_finite_number(volume_m3, "volume_m3")
    if v < 0.0:
        raise ValidationError(f"volume_m3 must be >= 0, got {v}.")
    return v * 1000.0


def litres_to_m3(volume_litres: float) -> float:
    """Convert litres (L) to cubic metres (m3)."""
    v = _require_finite_number(volume_litres, "volume_litres")
    if v < 0.0:
        raise ValidationError(f"volume_litres must be >= 0, got {v}.")
    return v / 1000.0


def calculate_harvestable_volume_m3(
    rainfall_mm: float,
    roof_area_m2: float,
    runoff_coefficient: float,
) -> float:
    """Compute gross harvestable rainwater volume in m3.

    Formula:
        V_m3 = R_mm * A_m2 * C / 1000.0

    Bounds enforced:
        R_mm >= 0, A_m2 > 0, 0 < C <= 1 (all finite, non-boolean).
    """
    r = _require_finite_number(rainfall_mm, "rainfall_mm")
    a = _require_finite_number(roof_area_m2, "roof_area_m2")
    c = _require_finite_number(runoff_coefficient, "runoff_coefficient")
    if r < 0.0:
        raise ValidationError(f"rainfall_mm must be >= 0, got {r}.")
    if a <= 0.0:
        raise ValidationError(f"roof_area_m2 must be > 0, got {a}.")
    if c <= 0.0 or c > 1.0:
        raise ValidationError(f"runoff_coefficient must satisfy 0 < C <= 1, got {c}.")
    return (r * a * c) / 1000.0


def resolve_runoff_coefficient(
    roof_type: str,
    runoff_coefficient_override: float | None = None,
) -> CoefficientResolution:
    """Resolve runoff coefficient either from user override or cited reference table.

    Never applies defaults silently: always identifies ``origin`` as either
    ``"user_override"`` or ``"reference_default"`` along with source metadata.
    """
    if not isinstance(roof_type, str) or not roof_type.strip():
        raise ValidationError("roof_type must be a non-empty string.")
    norms = load_rainwater_norms()
    table: dict[str, dict[str, Any]] = norms["runoff_coefficients"]
    canon = normalize_roof_type(roof_type)

    if runoff_coefficient_override is not None:
        c = _require_finite_number(runoff_coefficient_override, "runoff_coefficient_override")
        if c <= 0.0 or c > 1.0:
            raise ValidationError(f"runoff_coefficient_override must satisfy 0 < C <= 1, got {c}.")
        ref_entry = table.get(canon)
        return CoefficientResolution(
            roof_type_normalized=canon,
            value=c,
            source="User-supplied runoff coefficient override",
            origin="user_override",
            provenance="estimated",
            reference_range=list(ref_entry["range"]) if ref_entry else None,
        )

    if canon not in table:
        valid = ", ".join(sorted(table.keys()))
        raise ValidationError(
            f"Unknown roof_type {roof_type!r} with no runoff_coefficient_override provided. "
            f"Choose one of [{valid}] or provide an explicit coefficient in (0, 1]."
        )
    entry = table[canon]
    return CoefficientResolution(
        roof_type_normalized=canon,
        value=float(entry["coefficient"]),
        source=str(entry["source"]),
        origin="reference_default",
        provenance="reference",
        reference_range=list(entry["range"]),
    )


def _parse_monthly_rainfall(
    monthly_rainfall_mm: Sequence[float] | Mapping[int | str, float] | None,
    annual_rainfall_mm: float,
) -> list[float] | None:
    """Validate and order 12 monthly rainfall values (Jan..Dec), or return None."""
    if monthly_rainfall_mm is None:
        return None
    if isinstance(monthly_rainfall_mm, (str, bytes)):
        raise ValidationError("monthly_rainfall_mm must be a 12-element sequence or month mapping, not string.")

    ordered: list[float] = []
    if isinstance(monthly_rainfall_mm, Mapping):
        if len(monthly_rainfall_mm) != 12:
            raise ValidationError(
                f"monthly_rainfall_mm mapping must provide all 12 months, got {len(monthly_rainfall_mm)}."
            )
        for idx, name in enumerate(MONTH_NAMES, start=1):
            raw = None
            for k in (idx, str(idx), name, name.lower(), name.upper()):
                if k in monthly_rainfall_mm:
                    raw = monthly_rainfall_mm[k]
                    break
            if raw is None:
                raise ValidationError(f"monthly_rainfall_mm mapping missing month {idx} ({name}).")
            val = _require_finite_number(raw, f"monthly_rainfall_mm[{name}]")
            if val < 0.0:
                raise ValidationError(f"monthly_rainfall_mm[{name}] must be >= 0, got {val}.")
            ordered.append(val)
    else:
        seq = list(monthly_rainfall_mm)
        if len(seq) != 12:
            raise ValidationError(f"monthly_rainfall_mm must contain exactly 12 values, got {len(seq)}.")
        for idx, raw in enumerate(seq, start=1):
            val = _require_finite_number(raw, f"monthly_rainfall_mm[{idx}]")
            if val < 0.0:
                raise ValidationError(f"monthly_rainfall_mm[{idx}] must be >= 0, got {val}.")
            ordered.append(val)

    monthly_total = sum(ordered)
    if annual_rainfall_mm == 0.0 and monthly_total > 0.0:
        raise ValidationError("annual_rainfall_mm is 0 but monthly_rainfall_mm sum is > 0.")
    if annual_rainfall_mm > 0.0:
        rel_diff = abs(monthly_total - annual_rainfall_mm) / annual_rainfall_mm
        if rel_diff > 0.02:
            raise ValidationError(
                f"Sum of monthly_rainfall_mm ({monthly_total:.2f} mm) differs from "
                f"annual_rainfall_mm ({annual_rainfall_mm:.2f} mm) by {rel_diff * 100:.1f}% (> 2%)."
            )
    return ordered


def _compute_monthly_and_seasonal(
    monthly_mm: list[float] | None,
    roof_area_m2: float,
    runoff_coefficient: float,
    first_flush_loss_fraction: float,
    rainfall_provenance: str,
) -> dict[str, Any]:
    """Compute monthly and seasonal volumes ONLY from real 12-month rainfall data."""
    if monthly_mm is None:
        return {
            "available": False,
            "status": "not available",
            "reason": "Monthly/seasonal distribution requires a real 12-month rainfall series; never interpolated from an annual scalar.",
            "months": None,
            "seasons": None,
        }

    norms = load_rainwater_norms()
    season_months: dict[str, list[int]] = norms["season_months"]
    months_out: list[dict[str, Any]] = []
    for idx, r_mm in enumerate(monthly_mm, start=1):
        gross_m3 = calculate_harvestable_volume_m3(r_mm, roof_area_m2, runoff_coefficient)
        losses_m3 = gross_m3 * first_flush_loss_fraction
        net_m3 = gross_m3 - losses_m3
        months_out.append({
            "month": idx,
            "label": MONTH_NAMES[idx - 1],
            "rainfall_mm": round(r_mm, 3),
            "rainfall_provenance": rainfall_provenance,
            "gross_harvestable_m3": round(gross_m3, 4),
            "gross_harvestable_litres": round(m3_to_litres(gross_m3), 2),
            "first_flush_losses_m3": round(losses_m3, 4),
            "net_usable_m3": round(net_m3, 4),
            "volume_provenance": "estimated",
        })

    seasons_out: list[dict[str, Any]] = []
    for season_name, m_list in season_months.items():
        subset = [months_out[m - 1] for m in m_list]
        s_rain = sum(x["rainfall_mm"] for x in subset)
        s_gross = sum(x["gross_harvestable_m3"] for x in subset)
        s_net = sum(x["net_usable_m3"] for x in subset)
        seasons_out.append({
            "season": season_name,
            "months": [MONTH_NAMES[m - 1] for m in m_list],
            "rainfall_mm": round(s_rain, 3),
            "gross_harvestable_m3": round(s_gross, 4),
            "gross_harvestable_litres": round(m3_to_litres(s_gross), 2),
            "net_usable_m3": round(s_net, 4),
            "provenance": "estimated",
        })

    return {
        "available": True,
        "status": "available",
        "reason": None,
        "months": months_out,
        "seasons": seasons_out,
    }


def _compute_demand_and_storage_sizing(
    household_population: int | float | None,
    per_capita_demand_lpcd: float | None,
    dry_period_days: float | None,
    net_after_first_flush_m3: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute household demand and dry-spell storage tank size only when inputs are supplied."""
    demand_missing: list[str] = []
    pop: float | None = None
    lpcd: float | None = None
    dry_days: float | None = None

    if household_population is None:
        demand_missing.append("household_population")
    else:
        pop = _require_finite_number(household_population, "household_population")
        if pop <= 0.0:
            raise ValidationError(f"household_population must be > 0, got {pop}.")

    if per_capita_demand_lpcd is None:
        demand_missing.append("per_capita_demand_lpcd")
    else:
        lpcd = _require_finite_number(per_capita_demand_lpcd, "per_capita_demand_lpcd")
        if lpcd <= 0.0:
            raise ValidationError(f"per_capita_demand_lpcd must be > 0, got {lpcd}.")

    if dry_period_days is not None:
        dry_days = _require_finite_number(dry_period_days, "dry_period_days")
        if dry_days <= 0.0 or dry_days > 366.0:
            raise ValidationError(f"dry_period_days must be in (0, 366], got {dry_days}.")

    if demand_missing:
        demand_out: dict[str, Any] = {
            "available": False,
            "annual_demand_m3": None,
            "annual_demand_litres": None,
            "daily_demand_m3": None,
            "daily_demand_litres": None,
            "inputs_missing": list(demand_missing),
            "reason": "Household demand requires both household_population and per_capita_demand_lpcd.",
            "provenance": "estimated",
        }
    else:
        assert pop is not None and lpcd is not None
        daily_litres = pop * lpcd
        daily_m3 = litres_to_m3(daily_litres)
        annual_m3 = daily_m3 * 365.0
        demand_out = {
            "available": True,
            "household_population": pop,
            "per_capita_demand_lpcd": lpcd,
            "daily_demand_litres": round(daily_litres, 2),
            "daily_demand_m3": round(daily_m3, 4),
            "annual_demand_m3": round(annual_m3, 4),
            "annual_demand_litres": round(m3_to_litres(annual_m3), 2),
            "inputs_missing": [],
            "assumption": f"{pop:g} persons x {lpcd:g} L/person/day x 365 days",
            "provenance": "estimated",
        }

    sizing_missing = list(demand_missing)
    if dry_days is None:
        sizing_missing.append("dry_period_days")

    if sizing_missing:
        sizing_out: dict[str, Any] = {
            "available": False,
            "recommended_tank_m3": None,
            "recommended_tank_litres": None,
            "dry_period_demand_m3": None,
            "yield_limited": None,
            "method": None,
            "inputs_missing": sizing_missing,
            "reason": "Storage sizing requires household_population, per_capita_demand_lpcd, and dry_period_days.",
            "provenance": "estimated",
        }
    else:
        assert pop is not None and lpcd is not None and dry_days is not None
        daily_m3 = (pop * lpcd) / 1000.0
        dry_demand_m3 = daily_m3 * dry_days
        recommended_m3 = min(dry_demand_m3, net_after_first_flush_m3)
        yield_limited = net_after_first_flush_m3 < dry_demand_m3
        sizing_out = {
            "available": True,
            "recommended_tank_m3": round(recommended_m3, 4),
            "recommended_tank_litres": round(m3_to_litres(recommended_m3), 2),
            "dry_period_days": dry_days,
            "dry_period_demand_m3": round(dry_demand_m3, 4),
            "yield_limited": yield_limited,
            "method": "Dry-period mass-demand cap: min(daily_demand_m3 * dry_period_days, net_harvestable_m3)",
            "assumptions": [
                f"Dry-period duration = {dry_days:g} days",
                f"Per-capita demand = {lpcd:g} LPCD for {pop:g} people",
                "Assumes tank starts empty before rainy period and single-cycle storage without daily inflow-drawdown time series.",
            ],
            "inputs_missing": [],
            "provenance": "estimated",
        }

    return demand_out, sizing_out


def calculate_rainwater_harvesting(inputs: RainwaterCalculationInput) -> dict[str, Any]:
    """Run full pure-Python rainwater harvesting calculation with zero double counting.

    Returns explicit units, water-budget fractions summing to 1.0, separate
    upper-bound recharge potential, conditional monthly/seasonal outputs,
    demand/storage sizing, and provenance metadata on every value.
    """
    r_mm = _require_finite_number(inputs.annual_rainfall_mm, "annual_rainfall_mm")
    a_m2 = _require_finite_number(inputs.roof_area_m2, "roof_area_m2")
    if r_mm < 0.0:
        raise ValidationError(f"annual_rainfall_mm must be >= 0, got {r_mm}.")
    if a_m2 <= 0.0:
        raise ValidationError(f"roof_area_m2 must be > 0, got {a_m2}.")

    rain_prov = _require_provenance(inputs.rainfall_provenance, "rainfall_provenance")
    area_prov = _require_provenance(inputs.area_provenance, "area_provenance")

    coeff = resolve_runoff_coefficient(inputs.roof_type, inputs.runoff_coefficient_override)
    norms = load_rainwater_norms()
    defaults = norms["defaults"]

    if inputs.first_flush_loss_fraction is None:
        ff_loss_frac = float(defaults["first_flush_loss_fraction"])
        ff_source = str(defaults["first_flush_loss_source"])
        ff_origin = "default_assumption"
    else:
        ff_loss_frac = _require_finite_number(inputs.first_flush_loss_fraction, "first_flush_loss_fraction")
        if ff_loss_frac < 0.0 or ff_loss_frac >= 1.0:
            raise ValidationError(f"first_flush_loss_fraction must be in [0, 1), got {ff_loss_frac}.")
        ff_source = "User-supplied first-flush and conveyance loss fraction"
        ff_origin = "user_override"

    if inputs.recharge_capture_efficiency is None:
        rech_eff = float(defaults["recharge_capture_efficiency"])
        rech_eff_source = str(defaults["recharge_capture_source"])
    else:
        rech_eff = _require_finite_number(inputs.recharge_capture_efficiency, "recharge_capture_efficiency")
        if rech_eff < 0.0 or rech_eff > 1.0:
            raise ValidationError(f"recharge_capture_efficiency must be in [0, 1], got {rech_eff}.")
        rech_eff_source = "User-supplied recharge capture efficiency"

    monthly_mm = _parse_monthly_rainfall(inputs.monthly_rainfall_mm, r_mm)

    gross_m3 = calculate_harvestable_volume_m3(r_mm, a_m2, coeff.value)
    gross_litres = m3_to_litres(gross_m3)
    ff_losses_m3 = gross_m3 * ff_loss_frac
    net_after_ff_m3 = gross_m3 - ff_losses_m3
    net_frac = 1.0 - ff_loss_frac

    demand_out, sizing_out = _compute_demand_and_storage_sizing(
        inputs.household_population,
        inputs.per_capita_demand_lpcd,
        inputs.dry_period_days,
        net_after_ff_m3,
    )

    # Determine non-overlapping storage and recharge fractions of gross_m3
    s_override = inputs.storage_fraction_override
    r_override = inputs.recharge_fraction_override

    if s_override is not None:
        s_frac = _require_finite_number(s_override, "storage_fraction_override")
        if s_frac < 0.0 or s_frac > 1.0:
            raise ValidationError(f"storage_fraction_override must be in [0, 1], got {s_frac}.")
    elif not inputs.enable_storage or gross_m3 == 0.0:
        s_frac = 0.0
    elif demand_out["available"]:
        # Capture only up to annual household demand (or tank size if dry-period available) without exceeding net yield
        cap_m3 = float(demand_out["annual_demand_m3"])
        if sizing_out["available"]:
            # If user didn't specify a cycle count, annual household demand capped by net yield is an upper storage demand
            cap_m3 = min(float(demand_out["annual_demand_m3"]), net_after_ff_m3)
        s_frac = min(net_frac, cap_m3 / gross_m3) if gross_m3 > 0.0 else 0.0
    else:
        s_frac = 0.0

    if not inputs.enable_storage and s_frac > 0.0:
        raise ValidationError("storage_fraction_override > 0 cannot be set when enable_storage is False.")

    if r_override is not None:
        r_frac = _require_finite_number(r_override, "recharge_fraction_override")
        if r_frac < 0.0 or r_frac > 1.0:
            raise ValidationError(f"recharge_fraction_override must be in [0, 1], got {r_frac}.")
    elif not inputs.enable_recharge or gross_m3 == 0.0:
        r_frac = 0.0
    else:
        remaining_net_frac = max(0.0, net_frac - s_frac)
        r_frac = remaining_net_frac * rech_eff

    if not inputs.enable_recharge and r_frac > 0.0:
        raise ValidationError("recharge_fraction_override > 0 cannot be set when enable_recharge is False.")

    # Enforce strict no-double-counting invariant on explicit shares
    if s_frac + r_frac + ff_loss_frac > 1.0 + 1e-9:
        raise ValidationError(
            "Water budget fractions exceed 1.0 (double counting rejected): "
            f"storage={s_frac:.4f} + recharge={r_frac:.4f} + first_flush_loss={ff_loss_frac:.4f} "
            f"= {s_frac + r_frac + ff_loss_frac:.4f}."
        )

    overflow_loss_frac = max(0.0, 1.0 - ff_loss_frac - s_frac - r_frac)
    total_loss_frac = ff_loss_frac + overflow_loss_frac

    stored_m3 = gross_m3 * s_frac
    recharge_m3 = gross_m3 * r_frac
    overflow_losses_m3 = gross_m3 * overflow_loss_frac
    total_losses_m3 = ff_losses_m3 + overflow_losses_m3

    # Separate standalone upper-bound recharge potential (if 0% stored, computed separately)
    standalone_recharge_m3 = (net_after_ff_m3 * rech_eff) if inputs.enable_recharge else 0.0

    # Demand savings (ONLY when population & LPCD are supplied)
    if demand_out["available"]:
        ann_dem_m3 = float(demand_out["annual_demand_m3"])
        daily_dem_m3 = float(demand_out["daily_demand_m3"])
        met_m3 = min(stored_m3, ann_dem_m3)
        demand_savings: dict[str, Any] = {
            "available": True,
            "stored_water_usable_m3": round(met_m3, 4),
            "stored_water_usable_litres": round(m3_to_litres(met_m3), 2),
            "demand_coverage_pct": round((met_m3 / ann_dem_m3) * 100.0, 2) if ann_dem_m3 > 0 else 0.0,
            "days_of_demand_supplied": round(met_m3 / daily_dem_m3, 2) if daily_dem_m3 > 0 else 0.0,
            "note": (
                "No tank storage allocated (storage_fraction = 0); savings require an explicit storage share or dry-period tank size."
                if stored_m3 == 0.0 and net_after_ff_m3 > 0.0
                else "Computed strictly from allocated stored water, never from recharge or total harvestable runoff."
            ),
            "provenance": "estimated",
        }
    else:
        demand_savings = {
            "available": False,
            "stored_water_usable_m3": None,
            "stored_water_usable_litres": None,
            "demand_coverage_pct": None,
            "days_of_demand_supplied": None,
            "inputs_missing": list(demand_out["inputs_missing"]),
            "reason": demand_out["reason"],
            "provenance": "estimated",
        }

    monthly_seasonal = _compute_monthly_and_seasonal(
        monthly_mm,
        a_m2,
        coeff.value,
        ff_loss_frac,
        rain_prov,
    )

    assumptions = [
        f"Runoff coefficient C={coeff.value} ({coeff.origin}: {coeff.source}).",
        f"First-flush/conveyance loss fraction={ff_loss_frac:.3f} ({ff_origin}: {ff_source}).",
        f"Recharge capture efficiency={rech_eff:.3f} ({rech_eff_source}).",
        "Conservation invariant enforced: Harvestable = Stored + Recharge + Losses (no double counting).",
    ]
    if not demand_out["available"] and s_override is None and inputs.enable_storage:
        assumptions.append(
            "Storage allocation defaulted to 0.0 because household_population/per_capita_demand_lpcd "
            "(and/or explicit storage_fraction_override) were not provided."
        )
    elif demand_out["available"] and s_override is None and inputs.enable_storage:
        assumptions.append(
            "Storage allocation capped at min(annual_demand_m3, net_after_first_flush_m3) "
            "(assumes cyclic refill over rainy season if recommended tank < annual demand; pass storage_fraction_override to set explicitly)."
        )
    assumptions.extend(inputs.custom_assumptions)

    return {
        "formula": "V_m3 = R_mm * A_m2 * C / 1000.0; V_litres = V_m3 * 1000.0",
        "inputs": {
            "annual_rainfall_mm": {"value": r_mm, "unit": "mm/year", "provenance": rain_prov},
            "roof_area_m2": {"value": a_m2, "unit": "m2", "provenance": area_prov},
            "runoff_coefficient": coeff.to_dict(),
            "first_flush_loss_fraction": {
                "value": ff_loss_frac,
                "unit": "fraction",
                "origin": ff_origin,
                "provenance": "estimated",
            },
        },
        "annual_harvestable": {
            "volume_m3": round(gross_m3, 6),
            "volume_litres": round(gross_litres, 3),
            "net_after_first_flush_m3": round(net_after_ff_m3, 6),
            "net_after_first_flush_litres": round(m3_to_litres(net_after_ff_m3), 3),
            "provenance": "estimated",
        },
        "water_budget": {
            "invariant": "harvestable_m3 == stored_m3 + recharge_m3 + losses_m3",
            "harvestable_m3": round(gross_m3, 6),
            "stored_m3": round(stored_m3, 6),
            "recharge_m3": round(recharge_m3, 6),
            "losses_m3": round(total_losses_m3, 6),
            "harvestable_litres": round(gross_litres, 3),
            "stored_litres": round(m3_to_litres(stored_m3), 3),
            "recharge_litres": round(m3_to_litres(recharge_m3), 3),
            "losses_litres": round(m3_to_litres(total_losses_m3), 3),
            "fractions": {
                "stored_fraction": round(s_frac, 6),
                "recharge_fraction": round(r_frac, 6),
                "first_flush_loss_fraction": round(ff_loss_frac, 6),
                "overflow_spill_loss_fraction": round(overflow_loss_frac, 6),
                "total_loss_fraction": round(total_loss_frac, 6),
                "sum_fractions": round(s_frac + r_frac + total_loss_frac, 6),
            },
            "losses_breakdown_m3": {
                "first_flush_and_conveyance_m3": round(ff_losses_m3, 6),
                "uncaptured_spill_and_evaporation_m3": round(overflow_losses_m3, 6),
            },
            "provenance": "estimated",
        },
        "recharge_potential_separate": {
            "standalone_recharge_potential_m3": round(standalone_recharge_m3, 6),
            "standalone_recharge_potential_litres": round(m3_to_litres(standalone_recharge_m3), 3),
            "capture_efficiency_assumed": rech_eff,
            "note": (
                "Computed SEPARATELY assuming 100% of net runoff goes to recharge (0% stored); "
                "DO NOT add to water_budget.stored_m3."
            ),
            "provenance": "estimated",
        },
        "monthly_and_seasonal": monthly_seasonal,
        "household_demand": demand_out,
        "storage_sizing": sizing_out,
        "demand_savings": demand_savings,
        "assumptions": assumptions,
    }
