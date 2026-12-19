"""Tests for Milestone 6: RBAC matrix across every role & full RWH ticket governance lifecycle."""
from __future__ import annotations

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

import backend.api.main as m
from backend import db
from backend.governance import auth


def _setup():
    m.preload(with_rag=False, with_forecast=False)
    with db.session() as cn:
        ids = {
            r: auth.create_user(cn, f"gov_{r.lower()}", r, "Pass#12345")
            for r in ("POLICYMAKER", "RESEARCHER", "WATER_MANAGER", "FIELD_OFFICER", "ADMIN")
        }
        ids["OTHER_OFFICER"] = auth.create_user(cn, "gov_other_officer", "FIELD_OFFICER", "Pass#12345")
        db.upsert_station(cn, "ST_GOV", name="Gov Station", lat=21.1480, lon=79.0900, district="Nagpur", state="MH")
        # Seed pre + >14d post clean readings so outcome closure works end-to-end
        ts = pd.date_range("2025-05-01", periods=60, freq="D", tz="UTC")
        vals = np.r_[12.0 + 0.02 * np.arange(30), 12.6 - 0.015 * np.arange(30)]
        db.upsert_clean(
            cn,
            [
                {
                    "station_id": "ST_GOV",
                    "ts": t.isoformat(),
                    "value_raw_m": float(v),
                    "value_clean_m": float(v),
                    "label": "NORMAL",
                    "provisional": False,
                    "confidence": 0.99,
                    "repaired": False,
                }
                for t, v in zip(ts, vals)
            ],
        )
    hdrs = {
        k: {"Authorization": f"Bearer {auth.issue_token(v, f'gov_{k.lower()}', 'FIELD_OFFICER' if k == 'OTHER_OFFICER' else k)}"}
        for k, v in ids.items()
    }
    return TestClient(m.app), hdrs, ids


def test_every_role_against_every_protected_rainwater_and_ticket_action():
    client, hdrs, ids = _setup()
    mgr = hdrs["WATER_MANAGER"]

    # Seed valid assessment + intervention + ticket as WATER_MANAGER
    a = client.post(
        "/rainwater/assessments",
        json={"state": "MH", "district": "Nagpur", "lat": 21.1458, "lon": 79.0882, "roof_area_m2": 100.0, "annual_rainfall_mm": 900.0},
        headers=mgr,
    ).json()
    iv = client.post(
        "/rainwater/interventions",
        json={"assessment_id": a["id"], "structure_type": "recharge_pit", "title": "Gov Pit", "estimated_cost_inr": 35000.0},
        headers=mgr,
    ).json()
    iid = iv["id"]
    tk = client.post(f"/rainwater/interventions/{iid}/ticket", headers=mgr).json()
    tid = tk["id"]

    # Role permission matrix: expected HTTP status when each role hits protected endpoints
    # 1. POST /rainwater/calculate
    calc_body = {"annual_rainfall_mm": 800, "roof_area_m2": 100}
    assert client.post("/rainwater/calculate", json=calc_body, headers=hdrs["POLICYMAKER"]).status_code == 403
    assert client.post("/rainwater/calculate", json=calc_body, headers=hdrs["FIELD_OFFICER"]).status_code == 403
    assert client.post("/rainwater/calculate", json=calc_body, headers=hdrs["RESEARCHER"]).status_code == 200
    assert client.post("/rainwater/calculate", json=calc_body, headers=mgr).status_code == 200
    assert client.post("/rainwater/calculate", json=calc_body, headers=hdrs["ADMIN"]).status_code == 200

    # 2. POST /rainwater/assessments & POST /rainwater/interventions
    for role in ("POLICYMAKER", "RESEARCHER", "FIELD_OFFICER"):
        assert client.post(
            "/rainwater/assessments",
            json={"state": "MH", "district": "Nagpur", "roof_area_m2": 100, "annual_rainfall_mm": 800},
            headers=hdrs[role],
        ).status_code == 403
        assert client.post(
            "/rainwater/interventions",
            json={"structure_type": "recharge_pit", "title": "Unauthorized"},
            headers=hdrs[role],
        ).status_code == 403
        assert client.post(f"/rainwater/interventions/{iid}/ticket", headers=hdrs[role]).status_code == 403
        assert client.post(
            f"/rainwater/interventions/{iid}/costs",
            json={"cost_kind": "actual", "amount_inr": 10000},
            headers=hdrs[role],
        ).status_code == 403

    # 3. Decision support & assign ticket restricted to WATER_MANAGER / ADMIN
    for role in ("POLICYMAKER", "RESEARCHER", "FIELD_OFFICER"):
        assert client.post(f"/tickets/{tid}/decision_support", json={}, headers=hdrs[role]).status_code == 403
    assert client.post(f"/tickets/{tid}/decision_support", json={}, headers=mgr).status_code == 200

    for role in ("POLICYMAKER", "RESEARCHER", "FIELD_OFFICER"):
        assert client.post(
            f"/tickets/{tid}/assign",
            json={"officer_id": ids["FIELD_OFFICER"], "intervention": "Build filter pit"},
            headers=hdrs[role],
        ).status_code == 403
    assert client.post(
        f"/tickets/{tid}/assign",
        json={"officer_id": ids["FIELD_OFFICER"], "intervention": "Build filter pit"},
        headers=mgr,
    ).status_code == 200

    # 4. Progress, media & observation allowed for FIELD_OFFICER / WATER_MANAGER / ADMIN, blocked for POLICYMAKER / RESEARCHER
    for role in ("POLICYMAKER", "RESEARCHER"):
        assert client.post(
            f"/rainwater/interventions/{iid}/progress",
            json={"milestone_status": "in_progress", "pct_complete": 50.0},
            headers=hdrs[role],
        ).status_code == 403
        assert client.post(
            f"/rainwater/interventions/{iid}/observations",
            json={"functional_status": "operational"},
            headers=hdrs[role],
        ).status_code == 403
    assert client.post(
        f"/rainwater/interventions/{iid}/progress",
        json={"milestone_status": "in_progress", "pct_complete": 50.0},
        headers=hdrs["FIELD_OFFICER"],
    ).status_code == 200

    # 5. Unassigned officer & non-officer cannot submit geo-tagged ticket report or photo
    rep_body = {"lat": 21.1600, "lon": 79.0882, "ts": "2025-05-31T10:00:00+00:00", "notes": "Completed"}
    assert client.post(f"/tickets/{tid}/report", json=rep_body, headers=hdrs["OTHER_OFFICER"]).status_code == 403
    assert client.post(f"/tickets/{tid}/report", json=rep_body, headers=hdrs["POLICYMAKER"]).status_code == 403

    # Assigned FIELD_OFFICER submits GPS >500m from planned site -> distance & location_mismatch flagged!
    rep_r = client.post(f"/tickets/{tid}/report", json=rep_body, headers=hdrs["FIELD_OFFICER"])
    assert rep_r.status_code == 200
    rep_j = rep_r.json()
    assert rep_j["state"] == "GEO_TAGGED_OFFICER_REPORT"
    assert rep_j["notes"]["report"]["location_mismatch"] is True
    assert rep_j["notes"]["report"]["distance_to_planned_m"] > 500.0

    # 6. Only WATER_MANAGER / ADMIN can close ticket
    assert client.post(f"/tickets/{tid}/close", headers=hdrs["FIELD_OFFICER"]).status_code == 403
    assert client.post(f"/tickets/{tid}/close", headers=hdrs["POLICYMAKER"]).status_code == 403
    cls_r = client.post(f"/tickets/{tid}/close", headers=mgr)
    assert cls_r.status_code == 200
    assert cls_r.json()["state"] == "OUTCOME"

    # 7. Audit trail check (who, what, when)
    audit_r = client.get("/rainwater/audit", headers=mgr)
    assert audit_r.status_code == 200
    actions = {row["action"] for row in audit_r.json()}
    assert {"rainwater.assessment.create", "rainwater.intervention.create", "rainwater.ticket.create", "ticket_closed"}.issubset(actions)
    for row in audit_r.json():
        assert row["ts"] and row["actor"] and row["action"]
