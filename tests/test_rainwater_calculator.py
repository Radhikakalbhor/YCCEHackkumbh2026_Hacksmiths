"""Unit tests for Milestone 1: pure-Python Rainwater Harvesting calculation engine."""
from __future__ import annotations

import math
import subprocess
import sys

import pytest

from backend.rainwater.calculator import (
    RainwaterCalculationInput,
    ValidationError,
    calculate_harvestable_volume_m3,
    calculate_rainwater_harvesting,
    litres_to_m3,
    m3_to_litres,
    resolve_runoff_coefficient,
)


def test_pure_python_no_web_or_db_imports():
    """Verify importing backend.rainwater.calculator loads no FastAPI, SQL, or DB driver."""
    code = (
        "import sys; import backend.rainwater.calculator; "
        "bad = [m for m in ('fastapi', 'starlette', 'sqlalchemy', 'psycopg', 'sqlite3', 'duckdb') if m in sys.modules]; "
        "assert not bad, bad"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_worked_example_and_unit_conversions():
    # Nagpur-like 1000 mm/yr on 120 m2 RCC concrete roof (reference C=0.85)
    # V_m3 = 1000 * 120 * 0.85 / 1000 = 102.0 m3 = 102000 L
    v_m3 = calculate_harvestable_volume_m3(1000.0, 120.0, 0.85)
    assert v_m3 == pytest.approx(102.0)
    assert m3_to_litres(v_m3) == pytest.approx(102000.0)
    assert litres_to_m3(102000.0) == pytest.approx(102.0)

    out = calculate_rainwater_harvesting(
        RainwaterCalculationInput(
            annual_rainfall_mm=1000.0,
            roof_area_m2=120.0,
            roof_type="rcc_concrete",
            household_population=4,
            per_capita_demand_lpcd=50.0,  # 200 L/day = 0.2 m3/day; 73.0 m3/yr
            dry_period_days=60.0,         # 12.0 m3 tank target
        )
    )
    assert out["annual_harvestable"]["volume_m3"] == pytest.approx(102.0)
    assert out["annual_harvestable"]["volume_litres"] == pytest.approx(102000.0)
    # Default 10% first-flush loss -> net = 91.8 m3
    assert out["annual_harvestable"]["net_after_first_flush_m3"] == pytest.approx(91.8)
    assert out["inputs"]["runoff_coefficient"]["origin"] == "reference_default"
    assert out["inputs"]["runoff_coefficient"]["provenance"] == "reference"
    assert out["household_demand"]["annual_demand_m3"] == pytest.approx(73.0)
    assert out["storage_sizing"]["recommended_tank_m3"] == pytest.approx(12.0)
    assert out["storage_sizing"]["recommended_tank_litres"] == pytest.approx(12000.0)
    assert out["storage_sizing"]["yield_limited"] is False

    # Budget invariant check
    b = out["water_budget"]
    assert b["stored_m3"] == pytest.approx(73.0)
    assert b["stored_m3"] + b["recharge_m3"] + b["losses_m3"] == pytest.approx(b["harvestable_m3"], abs=1e-5)
    assert b["fractions"]["sum_fractions"] == pytest.approx(1.0, abs=1e-5)
    # Standalone recharge potential is computed separately and NOT added to stored
    assert out["recharge_potential_separate"]["standalone_recharge_potential_m3"] == pytest.approx(91.8 * 0.85)
    assert out["monthly_and_seasonal"]["available"] is False
    assert out["monthly_and_seasonal"]["status"] == "not available"


def test_runoff_coefficient_reference_vs_override_and_unknown():
    ref = resolve_runoff_coefficient("metal")
    assert ref.roof_type_normalized == "gi_sheet"
    assert ref.value == pytest.approx(0.90)
    assert ref.origin == "reference_default"
    assert ref.provenance == "reference"
    assert "BIS" in ref.source

    ovr = resolve_runoff_coefficient("rcc_concrete", runoff_coefficient_override=0.78)
    assert ovr.value == pytest.approx(0.78)
    assert ovr.origin == "user_override"
    assert "override" in ovr.source.lower()

    with pytest.raises(ValidationError):
        resolve_runoff_coefficient("thatched_bamboo")  # unknown without explicit override


def test_boundary_and_invalid_inputs_rejected():
    # Valid lower/upper boundaries: R=0, C=1.0
    zero_rain = calculate_rainwater_harvesting(
        RainwaterCalculationInput(annual_rainfall_mm=0.0, roof_area_m2=50.0, roof_type="gi_sheet")
    )
    assert zero_rain["annual_harvestable"]["volume_m3"] == 0.0
    assert zero_rain["water_budget"]["stored_m3"] == 0.0
    assert zero_rain["water_budget"]["recharge_m3"] == 0.0
    assert zero_rain["water_budget"]["losses_m3"] == 0.0
    assert calculate_harvestable_volume_m3(500.0, 10.0, 1.0) == pytest.approx(5.0)

    # Invalid R, A, C
    for args in [
        (-1.0, 100.0, 0.8),
        (100.0, 0.0, 0.8),
        (100.0, -50.0, 0.8),
        (100.0, 100.0, 0.0),
        (100.0, 100.0, -0.2),
        (100.0, 100.0, 1.05),
        (float("nan"), 100.0, 0.8),
        (float("inf"), 100.0, 0.8),
        (100.0, float("nan"), 0.8),
        (100.0, 100.0, float("inf")),
        (True, 100.0, 0.8),
    ]:
        with pytest.raises(ValidationError):
            calculate_harvestable_volume_m3(*args)

    with pytest.raises(ValidationError):
        m3_to_litres(-0.1)
    with pytest.raises(ValidationError):
        litres_to_m3(math.nan)

    # Invalid loss / population / dry days
    with pytest.raises(ValidationError):
        calculate_rainwater_harvesting(
            RainwaterCalculationInput(annual_rainfall_mm=800, roof_area_m2=100, first_flush_loss_fraction=1.0)
        )
    with pytest.raises(ValidationError):
        calculate_rainwater_harvesting(
            RainwaterCalculationInput(annual_rainfall_mm=800, roof_area_m2=100, household_population=0)
        )
    with pytest.raises(ValidationError):
        calculate_rainwater_harvesting(
            RainwaterCalculationInput(annual_rainfall_mm=800, roof_area_m2=100, dry_period_days=400)
        )


def test_missing_demand_and_dry_period_never_fabricated():
    out = calculate_rainwater_harvesting(
        RainwaterCalculationInput(annual_rainfall_mm=900.0, roof_area_m2=100.0, roof_type="tiled")
    )
    assert out["household_demand"]["available"] is False
    assert out["household_demand"]["annual_demand_m3"] is None
    assert out["household_demand"]["inputs_missing"] == ["household_population", "per_capita_demand_lpcd"]

    assert out["storage_sizing"]["available"] is False
    assert out["storage_sizing"]["recommended_tank_m3"] is None
    assert out["storage_sizing"]["inputs_missing"] == [
        "household_population", "per_capita_demand_lpcd", "dry_period_days"
    ]
    assert out["demand_savings"]["available"] is False
    assert out["demand_savings"]["demand_coverage_pct"] is None


def test_monthly_and_seasonal_only_when_real_distribution_given():
    monthly = [10, 12, 15, 20, 35, 180, 290, 260, 140, 25, 8, 5]  # sums to 1000 mm
    out = calculate_rainwater_harvesting(
        RainwaterCalculationInput(
            annual_rainfall_mm=1000.0,
            roof_area_m2=100.0,
            roof_type="rcc_concrete",
            rainfall_provenance="measured",
            monthly_rainfall_mm=monthly,
            first_flush_loss_fraction=0.0,
        )
    )
    ms = out["monthly_and_seasonal"]
    assert ms["available"] is True
    assert len(ms["months"]) == 12
    assert sum(m["gross_harvestable_m3"] for m in ms["months"]) == pytest.approx(85.0)
    by_season = {s["season"]: s for s in ms["seasons"]}
    # Monsoon (Jun-Oct): 180+290+260+140+25 = 895 mm
    assert by_season["monsoon"]["rainfall_mm"] == pytest.approx(895.0)
    assert by_season["monsoon"]["gross_harvestable_m3"] == pytest.approx(895.0 * 100.0 * 0.85 / 1000.0)

    # Mismatched monthly total vs annual_rainfall_mm raises ValidationError
    with pytest.raises(ValidationError):
        calculate_rainwater_harvesting(
            RainwaterCalculationInput(
                annual_rainfall_mm=1000.0,
                roof_area_m2=100.0,
                monthly_rainfall_mm=[10.0] * 12,
            )
        )
    # Wrong length raises ValidationError
    with pytest.raises(ValidationError):
        calculate_rainwater_harvesting(
            RainwaterCalculationInput(
                annual_rainfall_mm=120.0,
                roof_area_m2=100.0,
                monthly_rainfall_mm=[10.0] * 11,
            )
        )


def test_water_budget_no_double_counting_and_explicit_overrides():
    # Reject fraction sum > 1.0
    with pytest.raises(ValidationError):
        calculate_rainwater_harvesting(
            RainwaterCalculationInput(
                annual_rainfall_mm=1000.0,
                roof_area_m2=100.0,
                first_flush_loss_fraction=0.10,
                storage_fraction_override=0.60,
                recharge_fraction_override=0.40,
            )
        )

    # Explicit non-overlapping split leaving uncaptured overflow goes cleanly into losses
    out = calculate_rainwater_harvesting(
        RainwaterCalculationInput(
            annual_rainfall_mm=1000.0,
            roof_area_m2=100.0,
            roof_type="rcc_concrete",  # gross = 85.0 m3
            first_flush_loss_fraction=0.10,
            storage_fraction_override=0.40,
            recharge_fraction_override=0.35,
        )
    )
    b = out["water_budget"]
    assert b["stored_m3"] == pytest.approx(34.0)
    assert b["recharge_m3"] == pytest.approx(29.75)
    assert b["losses_breakdown_m3"]["first_flush_and_conveyance_m3"] == pytest.approx(8.5)
    assert b["losses_breakdown_m3"]["uncaptured_spill_and_evaporation_m3"] == pytest.approx(12.75)
    assert b["losses_m3"] == pytest.approx(21.25)
    assert b["stored_m3"] + b["recharge_m3"] + b["losses_m3"] == pytest.approx(b["harvestable_m3"])
    assert b["fractions"]["sum_fractions"] == pytest.approx(1.0)
