"""Idempotent seed script for Rainwater Harvesting & Recharge Planner on Supabase.

Honesty & Provenance:
- Anchors every site to REAL Vidarbha DWLR stations (coordinates, district, state)
  and pulls REAL 1991-2020 annual rainfall normals from ``climatology_normals``
  (``variable='rain_mm'``, ``stat='interval_sum'``, provenance='reference').
- Roof areas, site hydrology fields (soil/slope/geology/water quality), household
  sizing, progress logs, costs, and observations are explicitly labelled
  ``[DEMO - SIMULATED]`` so they are never mistaken for field measurements.

Usage:
    python -m scripts.seed_rainwater_demo
"""
from __future__ import annotations

from backend import db
from backend.rainwater import governance as rw_gov
from backend.rainwater import store as S
from backend.rainwater.schemas import (
    AssessmentCreate,
    CostCreate,
    InterventionCreate,
    ObservationCreate,
    ProgressCreate,
)

# Typical Vidarbha seasonal share weights (sum = 1.0) ONLY used to construct
# demo-labelled 12-month vectors anchored to each station's real annual normal.
_VIDARBHA_MONTHLY_WEIGHTS = [
    0.012, 0.010, 0.012, 0.010, 0.018, 0.168,
    0.295, 0.255, 0.150, 0.048, 0.012, 0.010,
]

_DEMO_SITES = [
    {
        "station_id": "Besur",
        "location_name": "[DEMO - SIMULATED] Besur ZP Primary School",
        "roof_area_m2": 180.0,
        "roof_type": "rcc_concrete",
        "soil_type": "moderate",
        "soil_infiltration_mm_per_hr": 14.0,
        "slope_pct": 2.5,
        "geology_aquifer": "weathered_basalt",
        "open_land_area_m2": 600.0,
        "groundwater_depth_m_bgl": 9.8,
        "water_quality": "acceptable_for_recharge",
        "household_population": 8,
        "per_capita_demand_lpcd": 55.0,
        "dry_period_days": 60.0,
        "intervention": {
            "structure_type": "recharge_pit",
            "title": "[DEMO - SIMULATED] Besur School Filter Recharge Pit",
            "install_date": "2024-06-15",
            "status": "monitoring",
            "estimated_cost_inr": 48000.0,
            "actual_cost_inr": 46200.0,
            "pct_complete": 100.0,
            "functional_status": "operational",
            "water_level_m_bgl": 7.6,
            "open_ticket": True,
        },
    },
    {
        "station_id": "Bahadura",
        "location_name": "[DEMO - SIMULATED] Bahadura Gram Panchayat Hall",
        "roof_area_m2": 220.0,
        "roof_type": "gi_sheet",
        "soil_type": "high",
        "soil_infiltration_mm_per_hr": 28.0,
        "slope_pct": 3.0,
        "geology_aquifer": "weathered_basalt",
        "open_land_area_m2": 2800.0,
        "groundwater_depth_m_bgl": 12.4,
        "water_quality": "potable_safe",
        "household_population": 12,
        "per_capita_demand_lpcd": 50.0,
        "dry_period_days": 75.0,
        "intervention": {
            "structure_type": "rooftop_tank",
            "title": "[DEMO - SIMULATED] Bahadura Rooftop Storage Tank",
            "install_date": "2024-07-10",
            "status": "completed",
            "estimated_cost_inr": 135000.0,
            "actual_cost_inr": 141500.0,
            "pct_complete": 100.0,
            "functional_status": "operational",
            "water_level_m_bgl": 9.1,
            "open_ticket": False,
        },
    },
    {
        "station_id": "Anji",
        "location_name": "[DEMO - SIMULATED] Anji Watershed Community Site",
        "roof_area_m2": 140.0,
        "roof_type": "tiled",
        "soil_type": "moderate",
        "soil_infiltration_mm_per_hr": 12.0,
        "slope_pct": 3.8,
        "geology_aquifer": "weathered_basalt",
        "open_land_area_m2": 3200.0,
        "groundwater_depth_m_bgl": 11.2,
        "water_quality": "acceptable_for_recharge",
        "household_population": 6,
        "per_capita_demand_lpcd": 55.0,
        "dry_period_days": 50.0,
        "intervention": {
            "structure_type": "percolation_tank",
            "title": "[DEMO - SIMULATED] Anji Percolation Tank Basin",
            "install_date": "2024-06-01",
            "status": "monitoring",
            "estimated_cost_inr": 750000.0,
            "actual_cost_inr": 728000.0,
            "pct_complete": 100.0,
            "functional_status": "operational",
            "water_level_m_bgl": 8.4,
            "open_ticket": False,
        },
    },
    {
        "station_id": "Amgaon",
        "location_name": "[DEMO - SIMULATED] Amgaon Agriculture Cluster",
        "roof_area_m2": 160.0,
        "roof_type": "rcc_concrete",
        "soil_type": "low",
        "soil_infiltration_mm_per_hr": 3.5,
        "slope_pct": 2.2,
        "geology_aquifer": "fractured_hard_rock",
        "open_land_area_m2": 1800.0,
        "groundwater_depth_m_bgl": 6.5,
        "water_quality": "acceptable_for_recharge",
        "household_population": 5,
        "per_capita_demand_lpcd": 55.0,
        "dry_period_days": 45.0,
        "intervention": {
            "structure_type": "farm_pond",
            "title": "[DEMO - SIMULATED] Amgaon Dugout Farm Pond",
            "install_date": "2025-05-20",
            "status": "in_progress",
            "estimated_cost_inr": 185000.0,
            "actual_cost_inr": None,
            "pct_complete": 65.0,
            "functional_status": "partially_operational",
            "water_level_m_bgl": None,
            "open_ticket": True,
        },
    },
    {
        "station_id": "Anjansingi",
        "location_name": "[DEMO - SIMULATED] Anjansingi Nala Check-Dam Site",
        "roof_area_m2": 120.0,
        "roof_type": "asbestos_sheet",
        "soil_type": "moderate",
        "soil_infiltration_mm_per_hr": 10.0,
        "slope_pct": 4.5,
        "geology_aquifer": "weathered_basalt",
        "open_land_area_m2": 2400.0,
        "groundwater_depth_m_bgl": 13.0,
        "water_quality": "acceptable_for_recharge",
        "household_population": 4,
        "per_capita_demand_lpcd": 50.0,
        "dry_period_days": 60.0,
        "intervention": {
            "structure_type": "check_dam",
            "title": "[DEMO - SIMULATED] Anjansingi Masonry Check Dam",
            "install_date": None,
            "status": "planned",
            "estimated_cost_inr": 520000.0,
            "actual_cost_inr": None,
            "pct_complete": 0.0,
            "functional_status": None,
            "water_level_m_bgl": None,
            "open_ticket": False,
        },
    },
    {
        "station_id": "Agarzari",
        "location_name": "[DEMO - SIMULATED] Agarzari Deep Shaft Recharge Site",
        "roof_area_m2": 250.0,
        "roof_type": "rcc_concrete",
        "soil_type": "low",
        "soil_infiltration_mm_per_hr": 4.0,
        "slope_pct": 1.8,
        "geology_aquifer": "sedimentary",
        "open_land_area_m2": 450.0,
        "groundwater_depth_m_bgl": 14.5,
        "water_quality": "potable_safe",
        "household_population": 10,
        "per_capita_demand_lpcd": 55.0,
        "dry_period_days": 60.0,
        "intervention": None,
    },
]


def _monthly_from_annual(annual_mm: float) -> list[float]:
    vals = [round(annual_mm * w, 1) for w in _VIDARBHA_MONTHLY_WEIGHTS]
    # Keep exact sum matching annual_mm (adjust peak monsoon month by rounding diff)
    diff = round(annual_mm - sum(vals), 1)
    vals[6] = round(vals[6] + diff, 1)
    return vals


def main() -> None:
    with db.session() as cn:
        existing = cn.execute(
            "SELECT COUNT(*) FROM rainwater_assessments WHERE location_name LIKE '[DEMO - SIMULATED]%'"
        ).fetchone()[0]
        if existing and existing > 0:
            print(f"SKIP: {existing} [DEMO - SIMULATED] rainwater assessments already exist in DB.")
            return

        admin = cn.execute("SELECT id, username, role FROM users WHERE role='ADMIN' ORDER BY id LIMIT 1").fetchone()
        if not admin:
            raise RuntimeError("No ADMIN user found in users table.")
        claims = {"sub": str(admin[0]), "name": str(admin[1]), "username": str(admin[1]), "role": str(admin[2])}

        created_a = 0
        created_iv = 0
        created_tk = 0

        for spec in _DEMO_SITES:
            sid = spec["station_id"]
            st = cn.execute(
                "SELECT station_id, lat, lon, district, state FROM stations WHERE station_id=%s",
                (sid,),
            ).fetchone()
            if not st:
                print(f"WARN: station {sid} not found; skipping.")
                continue

            rain_row = cn.execute(
                "SELECT SUM(n.value) FROM weather_station_cell w "
                "JOIN climatology_normals n ON n.cell_id=w.cell_id "
                "WHERE w.station_id=%s AND n.variable='rain_mm' AND n.stat='interval_sum'",
                (sid,),
            ).fetchone()
            annual_rain = round(float(rain_row[0]), 1) if (rain_row and rain_row[0] is not None) else 1050.0
            rain_prov = "reference" if (rain_row and rain_row[0] is not None) else "simulated"
            monthly = _monthly_from_annual(annual_rain)

            assess = S.create_assessment(
                cn,
                claims,
                AssessmentCreate(
                    state=str(st[4] or "Maharashtra"),
                    district=str(st[3] or "Vidarbha"),
                    location_name=spec["location_name"],
                    lat=float(st[1]),
                    lon=float(st[2]),
                    roof_area_m2=spec["roof_area_m2"],
                    roof_type=spec["roof_type"],
                    annual_rainfall_mm=annual_rain,
                    rainfall_provenance=rain_prov,
                    monthly_rainfall_mm=monthly,
                    soil_type=spec["soil_type"],
                    soil_infiltration_mm_per_hr=spec["soil_infiltration_mm_per_hr"],
                    slope_pct=spec["slope_pct"],
                    geology_aquifer=spec["geology_aquifer"],
                    open_land_area_m2=spec["open_land_area_m2"],
                    groundwater_depth_m_bgl=spec["groundwater_depth_m_bgl"],
                    water_quality=spec["water_quality"],
                    household_population=spec["household_population"],
                    per_capita_demand_lpcd=spec["per_capita_demand_lpcd"],
                    dry_period_days=spec["dry_period_days"],
                    include_recommendations=True,
                ),
            )
            created_a += 1

            iv_spec = spec.get("intervention")
            if not iv_spec:
                continue

            match_rec = next(
                (r for r in assess["recommendations"] if r["structure"] == iv_spec["structure_type"]),
                assess["recommendations"][0],
            )
            iv = S.create_intervention(
                cn,
                claims,
                InterventionCreate(
                    assessment_id=assess["id"],
                    recommendation_id=match_rec["id"],
                    structure_type=iv_spec["structure_type"],
                    title=iv_spec["title"],
                    install_date=iv_spec["install_date"],
                    status=iv_spec["status"],
                    estimated_cost_inr=iv_spec["estimated_cost_inr"],
                    search_radius_km=25.0,
                ),
            )
            iid = iv["id"]
            created_iv += 1

            if iv_spec["pct_complete"] > 0:
                S.add_progress(
                    cn,
                    claims,
                    iid,
                    ProgressCreate(
                        milestone_status=iv_spec["status"],
                        pct_complete=iv_spec["pct_complete"],
                        notes="[DEMO - SIMULATED] Seeded progress entry for dashboard demonstration.",
                        lat=float(st[1]),
                        lon=float(st[2]),
                    ),
                )
            if iv_spec["actual_cost_inr"] is not None:
                S.add_cost(
                    cn,
                    claims,
                    iid,
                    CostCreate(
                        cost_kind="actual",
                        amount_inr=iv_spec["actual_cost_inr"],
                        category="civil_work",
                        source_or_reference="[DEMO - SIMULATED] Demo voucher",
                        notes="Seeded actual expenditure for variance display.",
                    ),
                )
            if iv_spec["functional_status"] is not None:
                S.add_observation(
                    cn,
                    claims,
                    iid,
                    ObservationCreate(
                        observed_at="2025-10-15T10:00:00+00:00",
                        water_level_m_bgl=iv_spec["water_level_m_bgl"],
                        storage_pct=78.0 if iv_spec["status"] in ("monitoring", "completed") else 40.0,
                        functional_status=iv_spec["functional_status"],
                        water_quality_note="[DEMO - SIMULATED] Demo screening note — not lab tested.",
                        notes="Seeded field observation record.",
                        provenance="simulated",
                    ),
                )
            if iv_spec["open_ticket"]:
                rw_gov.open_intervention_ticket(cn, iid, claims)
                created_tk += 1

        print(f"SEEDED_OK: assessments={created_a}, interventions={created_iv}, tickets={created_tk}")


if __name__ == "__main__":
    main()
