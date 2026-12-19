"""Tests for Milestone 5: station linking, QC-validated pre/post analysis, attribution guardrails."""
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
        uid = auth.create_user(cn, "ana_mgr", "WATER_MANAGER", "Pass#12345")
        db.upsert_station(cn, "ST_PERF", name="Perf Well", lat=21.1480, lon=79.0900, district="Nagpur", state="MH")
        db.upsert_station(cn, "ST_DISTANT", name="Distant Well", lat=20.0000, lon=77.0000, district="Yavatmal", state="MH")

        # 120d pre + 45d post around install_date=2025-07-01
        dates = pd.date_range("2025-03-03", periods=165, freq="D", tz="UTC")
        install_idx = 120
        clean_rows = []
        raw_rows = []
        for i, dt in enumerate(dates):
            if i < install_idx:
                val = 12.0 + 0.01 * (i - 60)   # pre deepening around 11.4..12.6 m
            else:
                val = 10.8 - 0.02 * (i - install_idx)  # post shallower rising trend 10.8 -> 9.9 m
            # Inject one SPIKE inside the 45-day pre window and one provisional row in post window
            label = "SPIKE" if i == 90 else "NORMAL"
            provisional = i == 130
            raw_val = 95.0 if i == 90 else val
            clean_rows.append({
                "station_id": "ST_PERF",
                "ts": dt.isoformat(),
                "value_raw_m": float(raw_val),
                "value_clean_m": float(val),
                "label": label,
                "provisional": provisional,
                "confidence": 0.99,
                "repaired": False,
            })
            raw_rows.append({
                "batch_id": "b_ana",
                "source": "dwlr_test",
                "station_id": "ST_PERF",
                "ts": dt.isoformat(),
                "ts_original": dt.isoformat(),
                "value_original": float(raw_val),
                "value_m": float(raw_val),
                "unit_original": "m",
                "discharge": None,
                "rainfall_mm": float(22.0 if 110 <= i <= 150 else 1.0),
                "payload": {},
            })
        db.upsert_clean(cn, clean_rows)
        db.insert_raw(cn, raw_rows)
    hdr = {"Authorization": f"Bearer {auth.issue_token(uid, 'ana_mgr', 'WATER_MANAGER')}"}
    return TestClient(m.app), hdr


def test_station_linking_and_equal_window_pre_post_performance():
    client, hdr = _setup()

    iv = client.post(
        "/rainwater/interventions",
        json={
            "structure_type": "percolation_tank",
            "title": "Nagpur Percolation Basin",
            "lat": 21.1458,
            "lon": 79.0882,
            "install_date": "2025-07-01",
            "search_radius_km": 25.0,
        },
        headers=hdr,
    )
    assert iv.status_code == 201
    iid = iv.json()["id"]
    linked_ids = [s["station_id"] for s in iv.json()["stations"]]
    assert linked_ids == ["ST_PERF"]

    perf_r = client.get(f"/rainwater/interventions/{iid}/performance?window_days=90", headers=hdr)
    assert perf_r.status_code == 200
    p = perf_r.json()

    # Asymmetric post span (45 days) caps equal pre/post window to 45 days!
    assert p["effective_window_days"] == 45
    assert p["sufficient_evidence"] is True
    assert p["attribution_status"] == "Attribution not established"
    assert "associated with" in p["summary"].lower()
    assert "caused by" not in p["summary"].lower()

    # Fault spike (95.0 m) & provisional row excluded: pre n=44 (1 skipped), post n=44 (1 skipped)
    assert p["pre_window"]["n_valid_days"] == 44
    assert p["post_window"]["n_valid_days"] == 44
    assert p["comparison"]["water_level_rise_m"] > 1.0  # shallower post-installation
    assert len(p["response_series"]) == 88
    assert len(p["limitations"]) >= 2
    assert p["rainfall_vs_depth_association"] is not None

    # Manual link of distant station works cleanly
    link_r = client.post(f"/rainwater/interventions/{iid}/stations/link?station_id=ST_DISTANT", headers=hdr)
    assert link_r.status_code == 200
    assert {s["station_id"] for s in link_r.json()["stations"]} == {"ST_PERF", "ST_DISTANT"}


def test_insufficient_evidence_paths():
    client, hdr = _setup()

    # 1. Missing install_date
    iv1 = client.post(
        "/rainwater/interventions",
        json={"structure_type": "recharge_pit", "title": "Planned Pit", "lat": 21.1458, "lon": 79.0882},
        headers=hdr,
    ).json()
    p1 = client.get(f"/rainwater/interventions/{iv1['id']}/performance", headers=hdr).json()
    assert p1["sufficient_evidence"] is False
    assert p1["attribution_status"] == "Attribution not established"
    assert any("install_date" in msg for msg in p1["limitations"])

    # 2. Short post window (< 30 days) + few readings
    iv2 = client.post(
        "/rainwater/interventions",
        json={
            "structure_type": "recharge_pit",
            "title": "Recent Pit",
            "lat": 21.1458,
            "lon": 79.0882,
            "install_date": "2025-08-05",  # only ~10 days before end of series (2025-08-14)
        },
        headers=hdr,
    ).json()
    p2 = client.get(f"/rainwater/interventions/{iv2['id']}/performance?window_days=90", headers=hdr).json()
    assert p2["sufficient_evidence"] is False
    assert p2["attribution_status"] == "Attribution not established"
    assert any("too few" in msg.lower() or "short equal" in msg.lower() for msg in p2["limitations"])
