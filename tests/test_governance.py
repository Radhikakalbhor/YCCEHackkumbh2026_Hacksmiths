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
