"""Integration & API tests for Milestone 3: models, Alembic 0006 upgrade/downgrade, RBAC, validation, uploads."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

import backend.api.main as m
from backend import config as app_config
from backend import db
from backend.governance import auth
from backend.rainwater.models import RainwaterAssessment, RainwaterBase


def _setup_clients():
    m.preload(with_rag=False, with_forecast=False)
    with db.session() as cn:
        ids = {
            r: auth.create_user(cn, f"rw_{r.lower()}", r, "Pass#12345")
            for r in ("POLICYMAKER", "RESEARCHER", "WATER_MANAGER", "FIELD_OFFICER", "ADMIN")
        }
        # Seed one real DWLR station near Nagpur (21.1458, 79.0882)
        db.upsert_station(cn, "NGP_RW_01", name="Nagpur Bench", lat=21.1500, lon=79.0900, district="Nagpur", state="Maharashtra")
    hdrs = {
        r: {"Authorization": f"Bearer {auth.issue_token(ids[r], f'rw_{r.lower()}', r)}"}
        for r in ids
    }
    return TestClient(m.app), hdrs


def test_auth_401_and_rbac_403_across_endpoints():
    client, hdrs = _setup_clients()

    # Every rainwater endpoint requires JWT (401 without token)
    for method, url, kw in [
        ("GET", "/rainwater/meta", {}),
        ("POST", "/rainwater/calculate", {"json": {"annual_rainfall_mm": 800, "roof_area_m2": 100}}),
        ("POST", "/rainwater/assessments", {"json": {"state": "MH", "district": "Nagpur", "roof_area_m2": 100, "annual_rainfall_mm": 800}}),
        ("GET", "/rainwater/assessments", {}),
        ("GET", "/rainwater/assessments/1", {}),
        ("GET", "/rainwater/assessments/1/recommendations", {}),
        ("POST", "/rainwater/interventions", {"json": {"structure_type": "recharge_pit", "title": "Pit 1"}}),
        ("GET", "/rainwater/interventions", {}),
        ("GET", "/rainwater/layers", {}),
    ]:
        r = getattr(client, method.lower())(url, **kw)
        assert r.status_code == 401, (method, url, r.status_code)

    # POLICYMAKER cannot run calculate or create assessments/interventions (403)
    assert client.get("/rainwater/meta", headers=hdrs["POLICYMAKER"]).status_code == 200
    assert client.post("/rainwater/calculate", json={"annual_rainfall_mm": 800, "roof_area_m2": 100}, headers=hdrs["POLICYMAKER"]).status_code == 403
    assert client.post(
        "/rainwater/assessments",
        json={"state": "MH", "district": "Nagpur", "roof_area_m2": 100, "annual_rainfall_mm": 800},
        headers=hdrs["RESEARCHER"],
    ).status_code == 403
    assert client.post(
        "/rainwater/interventions",
        json={"structure_type": "recharge_pit", "title": "Pit 1"},
        headers=hdrs["FIELD_OFFICER"],
    ).status_code == 403


def test_validation_422_and_404_never_500():
    client, hdrs = _setup_clients()
    mgr = hdrs["WATER_MANAGER"]

    # Bad physical inputs -> 422
    assert client.post("/rainwater/calculate", json={"annual_rainfall_mm": -10, "roof_area_m2": 100}, headers=mgr).status_code == 422
    assert client.post("/rainwater/calculate", json={"annual_rainfall_mm": 800, "roof_area_m2": 0}, headers=mgr).status_code == 422
    assert client.post("/rainwater/calculate", json={"annual_rainfall_mm": 800, "roof_area_m2": 100, "roof_type": "unknown_type"}, headers=mgr).status_code == 422
    assert client.post("/rainwater/calculate", json={"annual_rainfall_mm": 800, "roof_area_m2": 100, "runoff_coefficient": 1.2}, headers=mgr).status_code == 422

    # Unpaired lat/lon rejected (never fabricate missing coordinate)
    r_coord = client.post(
        "/rainwater/assessments",
        json={"state": "MH", "district": "Nagpur", "lat": 21.14, "roof_area_m2": 100, "annual_rainfall_mm": 800},
        headers=mgr,
    )
    assert r_coord.status_code == 422

    # Unknown resources -> 404
    assert client.get("/rainwater/assessments/99999", headers=mgr).status_code == 404
    assert client.get("/rainwater/assessments/99999/recommendations", headers=mgr).status_code == 404
    assert client.get("/rainwater/interventions/99999", headers=mgr).status_code == 404


def test_full_assessment_intervention_media_cost_observation_roundtrip(tmp_path):
    client, hdrs = _setup_clients()
    mgr = hdrs["WATER_MANAGER"]
    off = hdrs["FIELD_OFFICER"]

    # 1. Stateless calculation
    calc_r = client.post(
        "/rainwater/calculate",
        json={
            "annual_rainfall_mm": 980.0,
            "roof_area_m2": 140.0,
            "roof_type": "rcc_concrete",
            "household_population": 5,
            "per_capita_demand_lpcd": 50,
            "dry_period_days": 45,
        },
        headers=hdrs["RESEARCHER"],
    )
    assert calc_r.status_code == 200
    assert calc_r.json()["calculation"]["annual_harvestable"]["volume_m3"] == pytest.approx(980.0 * 140.0 * 0.85 / 1000.0)

    # 2. Persist assessment + recommendations
    create_r = client.post(
        "/rainwater/assessments",
        json={
            "state": "Maharashtra",
            "district": "Nagpur",
            "location_name": "Ward 12 School",
            "lat": 21.1458,
            "lon": 79.0882,
            "roof_area_m2": 140.0,
            "roof_type": "rcc_concrete",
            "annual_rainfall_mm": 980.0,
            "soil_type": "moderate",
            "slope_pct": 2.5,
            "geology_aquifer": "weathered_basalt",
            "open_land_area_m2": 200.0,
            "groundwater_depth_m_bgl": 9.5,
            "water_quality": "acceptable_for_recharge",
            "household_population": 5,
            "per_capita_demand_lpcd": 50,
            "dry_period_days": 45,
        },
        headers=mgr,
    )
    assert create_r.status_code == 201
    assess = create_r.json()
    aid = assess["id"]
    assert len(assess["recommendations"]) == 6

    recs_r = client.get(f"/rainwater/assessments/{aid}/recommendations", headers=hdrs["POLICYMAKER"])
    assert recs_r.status_code == 200
    rec_id = recs_r.json()["recommendations"][0]["id"]

    # 3. Create intervention -> auto-links nearby NGP_RW_01 station (< 1 km)
    iv_r = client.post(
        "/rainwater/interventions",
        json={
            "assessment_id": aid,
            "recommendation_id": rec_id,
            "structure_type": "recharge_pit",
            "title": "Ward 12 Recharge Pit",
            "install_date": "2025-05-15",
            "estimated_cost_inr": 45000.0,
            "search_radius_km": 25.0,
        },
        headers=mgr,
    )
    assert iv_r.status_code == 201
    iv = iv_r.json()
    iid = iv["id"]
    assert len(iv["stations"]) == 1 and iv["stations"][0]["station_id"] == "NGP_RW_01"
    assert iv["cost_summary"]["estimated_total_inr"] == 45000.0

    # 4. Field officer progress with GPS check (>500m triggers mismatch flag)
    prog_r = client.post(
        f"/rainwater/interventions/{iid}/progress",
        json={"milestone_status": "in_progress", "pct_complete": 60.0, "notes": "Pit excavated", "lat": 21.1600, "lon": 79.0882},
        headers=off,
    )
    assert prog_r.status_code == 200
    assert prog_r.json()["progress"][0]["location_mismatch"] in (True, 1)

    # 5. Secure media upload: reject executable disguised as PNG & >5 MB file; accept valid PNG magic bytes
    bad_up = client.post(
        f"/rainwater/interventions/{iid}/media",
        files={"file": ("evil.png", b"MZ\x90\x00not_a_png", "image/png")},
        headers=off,
    )
    assert bad_up.status_code == 422

    too_big = client.post(
        f"/rainwater/interventions/{iid}/media",
        files={"file": ("huge.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * (5 * 1024 * 1024), "image/png")},
        headers=off,
    )
    assert too_big.status_code == 422

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    ok_up = client.post(
        f"/rainwater/interventions/{iid}/media",
        files={"file": ("../../etc/passwd.png", png_bytes, "image/png")},
        data={"caption": "Filter gravel bed"},
        headers=off,
    )
    assert ok_up.status_code == 201
    mid = ok_up.json()["id"]
    dl = client.get(f"/rainwater/interventions/{iid}/media/{mid}", headers=hdrs["POLICYMAKER"])
    assert dl.status_code == 200 and dl.content == png_bytes

    # 6. Cost actual vs estimated & post-install observation
    c_r = client.post(
        f"/rainwater/interventions/{iid}/costs",
        json={"cost_kind": "actual", "amount_inr": 48200.0, "category": "masonry", "notes": "Final bill"},
        headers=mgr,
    )
    assert c_r.status_code == 200
    assert c_r.json()["cost_summary"]["actual_total_inr"] == 48200.0

    obs_r = client.post(
        f"/rainwater/interventions/{iid}/observations",
        json={"functional_status": "operational", "water_level_m_bgl": 7.8, "storage_pct": 70.0, "provenance": "measured"},
        headers=off,
    )
    assert obs_r.status_code == 200
    assert len(obs_r.json()["observations"]) == 1

    # Clean up uploaded test file on disk
    p = Path(app_config.ROOT / "data" / "uploads" / "rainwater")
    for f in p.glob(f"iv{iid}_*.png"):
        f.unlink(missing_ok=True)


def test_sqlalchemy_orm_and_alembic_0006_upgrade_downgrade(monkeypatch, tmp_path):
    # 1. Verify SQLAlchemy declarative ORM compiles & persists against SQLite
    orm_db = tmp_path / "orm_check.db"
    eng = create_engine(f"sqlite+pysqlite:///{orm_db}")
    RainwaterBase.metadata.create_all(eng)
    insp = inspect(eng)
    assert "rainwater_assessments" in insp.get_table_names()
    assert "rainwater_intervention_observations" in insp.get_table_names()
    with Session(eng) as sess:
        obj = RainwaterAssessment(
            state="MH", district="Nagpur", roof_area_m2=100.0, roof_type="rcc_concrete",
            annual_rainfall_mm=900.0, runoff_coefficient=0.85, coefficient_origin="reference_default",
            calculation_json="{}", created_at="2026-12-19T00:00:00Z",
        )
        sess.add(obj)
        sess.commit()
        assert obj.id == 1
    eng.dispose()

    # 2. Verify real Alembic upgrade (0006) & downgrade (0005) on an isolated pre-0006 SQLite DB
    mig_db = tmp_path / "mig_check.db"
    with sqlite3.connect(mig_db) as con:
        con.executescript(db.ddl("sqlite"))
        con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        con.execute("INSERT INTO alembic_version VALUES ('0005_drop_vidarbha_duplicate')")
        con.commit()

    monkeypatch.setattr(app_config, "DATABASE_URL", f"sqlite+pysqlite:///{mig_db}")
    cfg = Config(str(app_config.ROOT / "alembic.ini"))

    command.upgrade(cfg, "0006_rainwater_tables")
    with sqlite3.connect(mig_db) as con:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        t_cols = {r[1] for r in con.execute("PRAGMA table_info(tickets)").fetchall()}
        ver = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert ver == "0006_rainwater_tables"
    assert {"rainwater_assessments", "rainwater_recommendations", "rainwater_interventions"}.issubset(tables)
    assert {"source_type", "rainwater_intervention_id"}.issubset(t_cols)

    command.downgrade(cfg, "0005_drop_vidarbha_duplicate")
    with sqlite3.connect(mig_db) as con:
        tables_after = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        t_cols_after = {r[1] for r in con.execute("PRAGMA table_info(tickets)").fetchall()}
        ver_after = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert ver_after == "0005_drop_vidarbha_duplicate"
    assert not any(t.startswith("rainwater_") for t in tables_after)
    assert "source_type" not in t_cols_after and "rainwater_intervention_id" not in t_cols_after
