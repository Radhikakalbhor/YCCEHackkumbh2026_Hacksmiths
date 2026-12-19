"""Tests for Milestone 4: GeoJSON layers, provenance/legends, unavailable data & nearby station distances."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import backend.api.main as m
from backend import db
from backend.governance import auth


def _setup():
    m.preload(with_rag=False, with_forecast=False)
    with db.session() as cn:
        uid = auth.create_user(cn, "gis_mgr", "WATER_MANAGER", "Pass#12345")
        # Stations with real coordinates + one station WITHOUT coordinates (must never be plotted)
        db.upsert_station(cn, "ST_NEAR", name="Near St", lat=21.1500, lon=79.0900, district="Nagpur", state="MH")
        db.upsert_station(cn, "ST_FAR", name="Far St", lat=19.0760, lon=72.8777, district="Mumbai", state="MH")
        db.upsert_station(cn, "ST_NOCOORD", name="Atal NoCoord", lat=None, lon=None, district="Nagpur", state="MH")
    hdr = {"Authorization": f"Bearer {auth.issue_token(uid, 'gis_mgr', 'WATER_MANAGER')}"}
    return TestClient(m.app), hdr


def test_geojson_layers_honest_availability_and_no_invented_points():
    client, hdr = _setup()

    # Before rainfall data exists, rainfall_distribution and soil_permeability must report unavailable cleanly
    r = client.get("/rainwater/layers?lat=21.1458&lon=79.0882&radius_km=25", headers=hdr)
    assert r.status_code == 200
    body = r.json()
    layers = body["layers"]

    # Coord-less ST_NOCOORD must NEVER appear in GeoJSON dwlr_stations
    dwlr_ids = [f["properties"]["station_id"] for f in layers["dwlr_stations"]["features"]]
    assert "ST_NEAR" in dwlr_ids and "ST_FAR" in dwlr_ids
    assert "ST_NOCOORD" not in dwlr_ids
    assert layers["dwlr_stations"]["provenance"] == "measured"

    assert layers["rainfall_distribution"]["available"] is False
    assert layers["rainfall_distribution"]["status"] == "unavailable"
    assert layers["rainfall_distribution"]["features"] == []

    assert layers["soil_permeability"]["available"] is False
    assert "NBSS" in layers["soil_permeability"]["reason"]

    # Nearby search states radius_km & exact Haversine distance; ST_FAR (~680 km) excluded at 25 km
    nearby = body["nearby_stations"]
    assert body["search_radius_km"] == 25.0
    assert [s["station_id"] for s in nearby] == ["ST_NEAR"]
    assert 0.0 < nearby[0]["distance_km"] < 2.0

    # Dedicated nearby-stations endpoint validation
    assert client.get("/rainwater/nearby-stations?lat=21.1458&lon=79.0882&radius_km=10", headers=hdr).status_code == 200
    assert client.get("/rainwater/nearby-stations?lat=21.1458&lon=79.0882&radius_km=0", headers=hdr).status_code == 422


def test_geojson_candidate_suitability_marker_disclaimers_and_rainfall_layer():
    client, hdr = _setup()

    # Seed real rainfall measurement for ST_NEAR
    with db.session() as cn:
        db.insert_raw(
            cn,
            [{
                "batch_id": "b1",
                "source": "gauge_test",
                "station_id": "ST_NEAR",
                "ts": "2025-07-10T00:00:00+00:00",
                "ts_original": "2025-07-10",
                "value_original": 8.0,
                "value_m": 8.0,
                "unit_original": "m",
                "discharge": None,
                "rainfall_mm": 42.5,
                "payload": {},
            }],
        )

    # Create assessment with real GPS -> candidate_locations, recommended_structures, suitability_levels populated
    assess = client.post(
        "/rainwater/assessments",
        json={
            "state": "MH",
            "district": "Nagpur",
            "location_name": "Demo School",
            "lat": 21.1458,
            "lon": 79.0882,
            "roof_area_m2": 120.0,
            "roof_type": "rcc_concrete",
            "annual_rainfall_mm": 900.0,
            "soil_type": "moderate",
            "groundwater_depth_m_bgl": 8.0,
            "open_land_area_m2": 50.0,
            "water_quality": "acceptable_for_recharge",
        },
        headers=hdr,
    )
    assert assess.status_code == 201
    aid = assess.json()["id"]

    r = client.get("/rainwater/layers", headers=hdr)
    assert r.status_code == 200
    ly = r.json()["layers"]

    assert ly["rainfall_distribution"]["available"] is True
    assert ly["rainfall_distribution"]["provenance"] == "measured"
    assert ly["rainfall_distribution"]["features"][0]["properties"]["total_rainfall_mm"] == pytest.approx(42.5)

    assert ly["candidate_locations"]["available"] is True
    cand_props = ly["candidate_locations"]["features"][0]["properties"]
    assert cand_props["field_validated"] is False
    assert "Screening-level suitability, not field-validated" in cand_props["validation_note"]

    assert ly["recommended_structures"]["available"] is True
    assert ly["suitability_levels"]["available"] is True
    assert ly["suitability_levels"]["legend"]["classes"]["High"]

    # Create intervention + field observation -> assessment becomes field_validated=True
    iv = client.post(
        "/rainwater/interventions",
        json={"assessment_id": aid, "structure_type": "recharge_pit", "title": "School Pit"},
        headers=hdr,
    ).json()
    client.post(
        f"/rainwater/interventions/{iv['id']}/observations",
        json={"functional_status": "operational", "provenance": "measured"},
        headers=hdr,
    )
    r2 = client.get("/rainwater/layers", headers=hdr)
    assert r2.json()["layers"]["candidate_locations"]["features"][0]["properties"]["field_validated"] is True
