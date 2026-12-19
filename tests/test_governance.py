"""§3.8: JWT RBAC (4 roles), state machine order, data-driven outcome closure, audit log, persistence across restart."""
import numpy as np
import pandas as pd
import pytest

from backend import db
from backend.governance import auth, workflow as W

PW = "s3cret-pass"


def _seed(c):
    ids = {r: auth.create_user(c, r.lower(), r, PW) for r in ("POLICYMAKER", "RESEARCHER", "WATER_MANAGER", "FIELD_OFFICER")}
    tok = {r: auth.verify_token(auth.login(c, r.lower(), PW)) for r in ids}
    db.upsert_station(c, "ST1", lat=21.1, lon=79.0)
    # validated clean history: falling before the alert, recovering after the intervention
    ts = pd.date_range("2024-01-01", periods=120, freq="D", tz="UTC")
    depth = np.r_[10 + 0.03 * np.arange(60), 11.8 - 0.02 * np.arange(60)]
    db.upsert_clean(c, [{"station_id": "ST1", "ts": t.isoformat(), "value_raw_m": float(v), "value_clean_m": float(v),
                         "label": "NORMAL", "provisional": False, "confidence": 0.99} for t, v in zip(ts, depth)])
    aid = int(c.execute(
        "INSERT INTO alerts(station_id, ts, alert_type, severity, message, status, created_at) VALUES "
        "('ST1', %s, 'decline', 'Warning', '{}', 'OPEN', %s) RETURNING id",
        (ts[50].isoformat(), db.now_iso())).fetchone()[0])
    return ids, tok, aid, ts


def test_jwt_and_rbac(tmp_path):
    with db.session(tmp_path / "g.db") as c:
        ids, tok, aid, _ = _seed(c)
        assert tok["POLICYMAKER"]["role"] == "POLICYMAKER"
        with pytest.raises(auth.AuthError):
            auth.login(c, "water_manager", "wrong-password")
        good = auth.login(c, "researcher", PW)
        with pytest.raises(auth.AuthError):
            auth.verify_token(good[:-2] + ("AA" if good[-2:] != "AA" else "BB"))      # tampered signature
        with pytest.raises(auth.AuthError):
            auth.verify_token(auth.issue_token(1, "x", "RESEARCHER", ttl_s=-1))       # expired
        assert auth.can("RESEARCHER", "export_csv") and not auth.can("RESEARCHER", "assign_ticket")
        assert auth.can("FIELD_OFFICER", "submit_report") and not auth.can("FIELD_OFFICER", "view_qc")
        assert auth.can("POLICYMAKER", "export_pdf") and not auth.can("POLICYMAKER", "assign_ticket")
        tid = W.open_ticket(c, aid)
        for role in ("POLICYMAKER", "RESEARCHER", "FIELD_OFFICER"):
            with pytest.raises(auth.AuthError):
                W.decision_support(c, tid, tok[role], [{"text": "x [d, p.1]", "citations": [["d", 1]]}])


def test_state_machine_and_outcome_and_restart(tmp_path):
    p = tmp_path / "g.db"
    with db.session(p) as c:
        ids, tok, aid, ts = _seed(c)
        tid = W.open_ticket(c, aid)
        assert W.open_ticket(c, aid) == tid                                  # dedup
        with pytest.raises(W.WorkflowError):                                 # cannot skip states
            W.assign(c, tid, tok["WATER_MANAGER"], ids["FIELD_OFFICER"], "recharge shafts")
        W.decision_support(c, tid, tok["WATER_MANAGER"],
                           [{"text": "Construct recharge shafts [nagpur_naquim_2021, p.57]",
                             "citations": [["nagpur_naquim_2021", 57]]}])
        with pytest.raises(W.WorkflowError):                                 # assignee must be field officer
            W.assign(c, tid, tok["WATER_MANAGER"], ids["RESEARCHER"], "x")
        W.assign(c, tid, tok["WATER_MANAGER"], ids["FIELD_OFFICER"], "recharge shafts")
    with db.session(p) as c:                                                 # restart: state persisted
        assert W._ticket(c, tid)["state"] == "FIELD_IMPLEMENTATION"
        other = auth.create_user(c, "officer2", "FIELD_OFFICER", PW)
        with pytest.raises(auth.AuthError):                                  # only the assigned officer
            W.submit_report(c, tid, auth.verify_token(auth.login(c, "officer2", PW)), 21.1, 79.0,
                            ts[60].isoformat(), "done")
        with pytest.raises(W.WorkflowError):
            W.submit_report(c, tid, tok["FIELD_OFFICER"], 123.0, 79.0, ts[60].isoformat(), "bad gps")
        W.submit_report(c, tid, tok["FIELD_OFFICER"], 21.11, 79.01, ts[60].isoformat(), "3 shafts built")
        t = W._ticket(c, tid)
        assert t["state"] == "GEO_TAGGED_OFFICER_REPORT" and t["notes"]["report"]["distance_to_station_km"] < 2
        out = W.close(c, tid, tok["WATER_MANAGER"])
        assert out["state"] == "OUTCOME" and out["notes"]["outcome"]["verdict"] == "improved"
        assert out["notes"]["outcome"]["post_slope_cm_per_day"] < 0 < out["notes"]["outcome"]["pre_slope_cm_per_day"]
        actions = [r[0] for r in c.execute("SELECT action FROM audit_log WHERE entity='tickets' ORDER BY id")]
        assert actions == ["ticket_opened", "ticket_decision_support", "ticket_assigned", "ticket_report_submitted",
                           "ticket_closed"]


def test_outcome_requires_post_data(tmp_path):
    with db.session(tmp_path / "g.db") as c:
        ids, tok, aid, ts = _seed(c)
        tid = W.open_ticket(c, aid)
        W.decision_support(c, tid, tok["WATER_MANAGER"], [{"text": "x [d, p.1]", "citations": [["d", 1]]}])
        W.assign(c, tid, tok["WATER_MANAGER"], ids["FIELD_OFFICER"], "x")
        W.submit_report(c, tid, tok["FIELD_OFFICER"], 21.1, 79.0, ts[-5].isoformat(), "late report")
        with pytest.raises(W.WorkflowError, match="validated post-intervention"):
            W.close(c, tid, tok["WATER_MANAGER"])
        assert W.auto_close_ready(c) == []


def test_ticket_geotag_fallback_and_location_unavailable(tmp_path):
    from backend.export import reports

    with db.session(tmp_path / "geo.db") as c:
        ids, tok, aid_reg, ts = _seed(c)
        # 1. Ingested coords take precedence when provided
        tid_ing = W.open_ticket(c, aid_reg, lat=21.55, lon=79.55)
        t_ing = W._ticket(c, tid_ing)
        assert t_ing["location_status"] == "available"
        assert abs(t_ing["lat"] - 21.55) < 1e-6 and t_ing["notes"]["location"]["source"] == "ingested"

        # 2. Fallback to station registry when ingested coords are omitted
        aid_reg2 = int(c.execute(
            "INSERT INTO alerts(station_id, ts, alert_type, severity, message, status, created_at) "
            "VALUES ('ST1', ?, 'depth', 'Warning', 'd', 'OPEN', ?) RETURNING id",
            (ts[45].isoformat(), db.now_iso()),
        ).fetchone()[0])
        tid_reg = W.open_ticket(c, aid_reg2)
        t_reg = W._ticket(c, tid_reg)
        assert t_reg["location_status"] == "available"
        assert abs(t_reg["lat"] - 21.1) < 1e-6 and t_reg["notes"]["location"]["source"] == "station_registry"

        # 3. No coords anywhere (e.g., seasonal station without lat/lon) -> explicit 'location unavailable'
        db.upsert_station(c, "NO_COORDS_1", lat=None, lon=None, resolution="seasonal")
        aid_none = int(c.execute(
            "INSERT INTO alerts(station_id, ts, alert_type, severity, message, status, created_at) "
            "VALUES ('NO_COORDS_1', ?, 'seasonal_depth', 'Warning', 'd', 'OPEN', ?) RETURNING id",
            ("2022-05-01", db.now_iso()),
        ).fetchone()[0])
        tid_none = W.open_ticket(c, aid_none)
        t_none = W._ticket(c, tid_none)
        assert t_none["lat"] is None and t_none["lon"] is None
        assert t_none["location_status"] == "location unavailable"
        assert "Location: location unavailable" in "\n".join(reports._lines(reports._brief_data(c, "NO_COORDS_1"), "NO_COORDS_1"))


def test_officer_report_optional_photo_upload(tmp_path):
    from backend import config
    old_root = config.ROOT
    try:
        with db.session(tmp_path / "photo.db") as c:
            ids, tok, aid, ts = _seed(c)
            tid = W.open_ticket(c, aid)
            W.decision_support(c, tid, tok["WATER_MANAGER"], [{"text": "x [d, p.1]", "citations": [["d", 1]]}])
            W.assign(c, tid, tok["WATER_MANAGER"], ids["FIELD_OFFICER"], "x")
            rep = W.submit_report(c, tid, tok["FIELD_OFFICER"], 21.1, 79.0, ts[60].isoformat(), "check dam")
            rid = rep["notes"]["report"]["report_id"]

            # Reject invalid file type / oversized file
            with pytest.raises(W.WorkflowError):
                W.attach_report_photo(c, rid, tok["FIELD_OFFICER"], b"not an image", "text/plain")
            with pytest.raises(W.WorkflowError):
                W.attach_report_photo(c, rid, tok["FIELD_OFFICER"], b"\x89PNG\r\n\x1a\n" + b"0" * W.MAX_PHOTO_BYTES, "image/png")

            # Valid PNG saved outside DB and linked by report_id
            png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            out = W.attach_report_photo(c, rid, tok["FIELD_OFFICER"], png, "image/png")
            assert out["report_id"] == rid and out["photo_path"].endswith(f"report_{rid}.png")
            saved = config.ROOT / out["photo_path"]
            assert saved.exists() and saved.read_bytes() == png
            row = c.execute("SELECT photo_path FROM officer_reports WHERE id=?", (rid,)).fetchone()
            assert row[0] == out["photo_path"]
            saved.unlink(missing_ok=True)
    finally:
        config.ROOT = old_root
