"""Unit tests for Milestone 2: declarative CGWB/BIS structure recommendation engine."""
from __future__ import annotations

import subprocess
import sys

import pytest

from backend.rainwater import (
    RainwaterCalculationInput,
    SiteConditions,
    ValidationError,
    calculate_rainwater_harvesting,
    recommend_structures,
)


def _calc(
    rain_mm: float = 950.0,
    roof_m2: float = 150.0,
    pop: int | None = None,
    lpcd: float | None = None,
    dry_days: float | None = None,
) -> dict:
    return calculate_rainwater_harvesting(
        RainwaterCalculationInput(
            annual_rainfall_mm=rain_mm,
            roof_area_m2=roof_m2,
            roof_type="rcc_concrete",
            household_population=pop,
            per_capita_demand_lpcd=lpcd,
            dry_period_days=dry_days,
        )
    )


def _by_structure(res: dict) -> dict[str, dict]:
    return {item["structure"]: item for item in res["recommendations"]}


def test_pure_python_recommender_no_web_or_db_imports():
    code = (
        "import sys; import backend.rainwater.recommender; "
        "bad = [m for m in ('fastapi', 'starlette', 'sqlalchemy', 'psycopg', 'sqlite3', 'duckdb') if m in sys.modules]; "
        "assert not bad, bad"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_all_six_structures_and_required_fields():
    calc = _calc(rain_mm=850.0, roof_m2=150.0, pop=4, lpcd=50.0, dry_days=45.0)
    res = recommend_structures(
        calc,
        SiteConditions(
            soil_permeability="moderate",
            slope_pct=3.0,
            geology_aquifer="weathered_basalt",
            open_land_area_m2=3000.0,
            groundwater_depth_m_bgl=10.0,
            water_quality="acceptable_for_recharge",
            channel_width_m=6.0,
            catchment_area_ha=45.0,
        ),
    )
    by_s = _by_structure(res)
    expected = {"rooftop_tank", "recharge_pit", "recharge_well", "percolation_tank", "farm_pond", "check_dam"}
    assert set(by_s.keys()) == expected
    assert res["reused_calculator_summary"]["net_after_first_flush_m3"] == pytest.approx(
        calc["annual_harvestable"]["net_after_first_flush_m3"]
    )

    for name, item in by_s.items():
        assert item["suitability"] in {"High", "Medium", "Low", "Not recommended"}
        assert isinstance(item["reasons"], list) and len(item["reasons"]) >= 1
        assert isinstance(item["basis"], list) and len(item["basis"]) >= 1
        assert isinstance(item["inputs_used"], list)
        assert isinstance(item["inputs_missing"], list)
        assert 0.0 < item["confidence"] <= 0.9
        assert "screening-level" in item["disclaimer"].lower()
        cost = item["cost_range"]
        assert cost["currency"] == "INR" and cost["year"] == 2024
        assert cost["min"] <= cost["max"]
        assert cost["unit_rate_source"] and cost["assumptions"]
        assert item["provenance"] == "estimated"


def test_high_suitability_profile_for_each_structure():
    # Rooftop tank + recharge pit + recharge well + percolation tank + check dam in permeable basalt/alluvial site
    calc_sized = _calc(rain_mm=900.0, roof_m2=200.0, pop=5, lpcd=55.0, dry_days=50.0)
    res_perm = _by_structure(
        recommend_structures(
            calc_sized,
            SiteConditions(
                soil_infiltration_mm_per_hr=30.0,  # >= 25 => high
                slope_pct=3.5,
                geology_aquifer="weathered_basalt",
                open_land_area_m2=3500.0,
                groundwater_depth_m_bgl=12.0,
                water_quality="potable_safe",
                channel_width_m=5.0,
                catchment_area_ha=30.0,
            ),
        )
    )
    assert res_perm["rooftop_tank"]["suitability"] == "High"
    assert res_perm["rooftop_tank"]["suggested_dimensions"]["recommended_volume_m3"] > 0
    assert res_perm["recharge_pit"]["suitability"] == "High"
    assert res_perm["recharge_pit"]["suggested_dimensions"]["gross_pit_volume_m3"] > 0
    assert res_perm["recharge_well"]["suitability"] == "High"
    assert res_perm["recharge_well"]["suggested_dimensions"]["slotted_shaft_diameter_mm"] == 150
    assert res_perm["percolation_tank"]["suitability"] == "High"
    assert res_perm["percolation_tank"]["suggested_dimensions"]["nominal_storage_capacity_m3"] > 0
    assert res_perm["check_dam"]["suitability"] == "High"
    assert res_perm["check_dam"]["suggested_dimensions"]["channel_spillway_width_m"] == 5.0
    # Conflicting physics: high permeability lowers unlined farm pond suitability
    assert res_perm["farm_pond"]["suitability"] == "Low"

    # Low-permeability clay soil profile favors unlined farm_pond and reduces shallow recharge_pit
    res_clay = _by_structure(
        recommend_structures(
            _calc(rain_mm=750.0, roof_m2=100.0),
            SiteConditions(
                soil_permeability="low",
                slope_pct=2.5,
                geology_aquifer="clay_aquitard",
                open_land_area_m2=1500.0,
                groundwater_depth_m_bgl=6.0,
                water_quality="acceptable_for_recharge",
            ),
        )
    )
    assert res_clay["farm_pond"]["suitability"] == "High"
    assert res_clay["farm_pond"]["suggested_dimensions"]["estimated_storage_m3"] > 0
    assert res_clay["recharge_pit"]["suitability"] == "Low"


def test_missing_inputs_lower_confidence_and_null_dimensions():
    calc_no_sizing = _calc(rain_mm=800.0, roof_m2=100.0)
    full = _by_structure(
        recommend_structures(
            calc_no_sizing,
            SiteConditions(
                soil_permeability="moderate",
                slope_pct=3.0,
                geology_aquifer="alluvial",
                open_land_area_m2=1500.0,
                groundwater_depth_m_bgl=9.0,
                water_quality="acceptable_for_recharge",
            ),
        )
    )
    sparse = _by_structure(recommend_structures(calc_no_sizing, SiteConditions()))

    for name in ("recharge_pit", "recharge_well", "percolation_tank", "farm_pond", "check_dam"):
        assert sparse[name]["confidence"] < full[name]["confidence"]
        assert len(sparse[name]["inputs_missing"]) >= 5
        assert sparse[name]["suggested_dimensions"] is None
        # Without critical field measurements, structures must not be marked High
        assert sparse[name]["suitability"] != "High"

    # Rooftop tank has no demand/dry-period sizing, so suggested_dimensions must be null
    assert sparse["rooftop_tank"]["suggested_dimensions"] is None


def test_conflicting_and_threshold_boundary_rules():
    calc = _calc(rain_mm=900.0, roof_m2=150.0)

    # Contaminated runoff blocks subsurface recharge & check dam while tank stays flagged Low
    polluted = _by_structure(
        recommend_structures(
            calc,
            SiteConditions(
                soil_permeability="high",
                slope_pct=3.0,
                geology_aquifer="alluvial",
                open_land_area_m2=3000.0,
                groundwater_depth_m_bgl=12.0,
                water_quality="contaminated_or_saline",
            ),
        )
    )
    for sub in ("recharge_pit", "recharge_well", "percolation_tank", "check_dam"):
        assert polluted[sub]["suitability"] == "Not recommended"

    # Shallow groundwater threshold boundary: 2.9 m vs 3.0 m bgl
    shallow_29 = _by_structure(
        recommend_structures(
            calc,
            SiteConditions(
                soil_permeability="high",
                slope_pct=2.0,
                geology_aquifer="alluvial",
                open_land_area_m2=3000.0,
                groundwater_depth_m_bgl=2.9,
                water_quality="potable_safe",
            ),
        )
    )
    assert shallow_29["recharge_pit"]["suitability"] == "Not recommended"
    assert shallow_29["percolation_tank"]["suitability"] == "Not recommended"
    assert shallow_29["recharge_well"]["suitability"] == "Not recommended"
    assert shallow_29["rooftop_tank"]["suitability"] == "High"

    # 3.0 m bgl meets recharge_pit / percolation_tank minimum, while recharge_well needs >= 5.0 m
    depth_30 = _by_structure(
        recommend_structures(
            calc,
            SiteConditions(
                soil_permeability="high",
                slope_pct=2.0,
                geology_aquifer="alluvial",
                open_land_area_m2=3000.0,
                groundwater_depth_m_bgl=3.0,
                water_quality="potable_safe",
            ),
        )
    )
    assert depth_30["recharge_pit"]["suitability"] == "High"
    assert depth_30["recharge_well"]["suitability"] == "Not recommended"

    # Low rainfall boundary (< 150 mm) disables rooftop tank
    arid = _by_structure(recommend_structures(_calc(rain_mm=149.0, roof_m2=100.0), SiteConditions()))
    assert arid["rooftop_tank"]["suitability"] == "Not recommended"

    # Invalid site values raise ValidationError
    with pytest.raises(ValidationError):
        recommend_structures(calc, SiteConditions(slope_pct=-1.0))
    with pytest.raises(ValidationError):
        recommend_structures(calc, SiteConditions(soil_permeability="unknown_mud"))
