from fastapi.testclient import TestClient

import backend.api.main as m
from backend import db
from backend.governance import auth, workflow as W


def test_crisis_dss_photo_and_seasonal_outcome():
    m.STATE.update({"conn": None, "orch": None, "last_run": None})
    m.preload(with_rag=False, with_forecast=False)
    with TestClient(m.app) as client:
        cn = m.STATE["conn"]
        wm_id = auth.create_user(cn, "wm_test", "WATER_MANAGER", "password-123")
        fo_id = auth.create_user(cn, "fo_test", "FIELD_OFFICER", "password-123")
        db.upsert_station(cn, "SEAS_1", lat=21.1, lon=79.0, resolution="seasonal")

        # Seasonal clean readings: deepening 2018-2020, recovering 2022-2024
        rows = [
            ("SEAS_1", 2018, "pre", "2018-04-01", "2018-05-31", 10.0, 10.0, "OK", "NORMAL", True, None, "test", 1, db.now_iso()),
            ("SEAS_1", 2019, "pre", "2019-04-01", "2019-05-31", 13.0, 13.0, "OK", "NORMAL", True, None, "test", 2, db.now_iso()),
            ("SEAS_1", 2020, "pre", "2020-04-01", "2020-05-31", 16.0, 16.0, "OK", "NORMAL", True, None, "test", 3, db.now_iso()),
            ("SEAS_1", 2022, "pre", "2022-04-01", "2022-05-31", 15.0, 15.0, "OK", "NORMAL", True, None, "test", 4, db.now_iso()),
            ("SEAS_1", 2023, "pre", "2023-04-01", "2023-05-31", 12.0, 12.0, "OK", "NORMAL", True, None, "test", 5, db.now_iso()),
            ("SEAS_1", 2024, "pre", "2024-04-01", "2024-05-31", 9.0, 9.0, "OK", "NORMAL", True, None, "test", 6, db.now_iso()),
        ]
        cn.executemany(
            "INSERT INTO readings_seasonal_clean(station_id, year, season, period_start, period_end, value_raw_m,"
            " value_clean_m, quality_flag, label, usable, reason, method, raw_id, updated_at)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            rows,
        )
        aid = int(cn.execute(
            "INSERT INTO alerts(station_id, ts, alert_type, severity, message, status, created_at)"
            " VALUES ('SEAS_1', '2020-06-01T00:00:00+00:00', 'seasonal_decline', 'Warning', '{}', 'OPEN', %s) RETURNING id",
            (db.now_iso(),),
        ).fetchone()[0])
        tid = W.open_ticket(cn, aid)
        cn.commit()

        wm_tok = auth.issue_token(wm_id, "wm_test", "WATER_MANAGER")
        fo_tok = auth.issue_token(fo_id, "fo_test", "FIELD_OFFICER")
        wm_h = {"Authorization": f"Bearer {wm_tok}"}
        fo_h = {"Authorization": f"Bearer {fo_tok}"}

        r1 = client.post(
            f"/tickets/{tid}/decision_support",
            json={"recommendations": [{"text": "Construct check dams [d, p.1]", "citations": [["d", 1]]}]},
            headers=wm_h,
        )
        assert r1.status_code == 200 and r1.json()["state"] == "DECISION_SUPPORT"

        r2 = client.post(
            f"/tickets/{tid}/assign",
            json={"officer_id": fo_id, "intervention": "check_dam"},
            headers=wm_h,
        )
        assert r2.status_code == 200 and r2.json()["state"] == "FIELD_IMPLEMENTATION"

        up = client.post(
            f"/tickets/{tid}/photo",
            files={"file": ("site.jpg", b"\xff\xd8\xff\xe0test-jpeg", "image/jpeg")},
            headers=fo_h,
        )
        assert up.status_code == 200 and up.json()["photo_path"].startswith("uploads/ticket_")

        r3 = client.post(
            f"/tickets/{tid}/report",
            json={
                "lat": 21.11, "lon": 79.01, "ts": "2021-01-01T00:00:00+00:00",
                "notes": "Completed check dam", "photo_path": up.json()["photo_path"],
            },
            headers=fo_h,
        )
        assert r3.status_code == 200 and r3.json()["state"] == "GEO_TAGGED_OFFICER_REPORT"

        r4 = client.post(f"/tickets/{tid}/close", headers=wm_h)
        assert r4.status_code == 200 and r4.json()["state"] == "OUTCOME"
        assert r4.json()["notes"]["outcome"]["verdict"] == "improved"
