"""Governance state machine (§3.8), persisted in `tickets`, every transition audited.

ALERT → DECISION_SUPPORT → FIELD_IMPLEMENTATION → GEO_TAGGED_OFFICER_REPORT → OUTCOME

Outcome closure is DATA-DRIVEN: the ticket can only reach OUTCOME once enough QC-validated readings exist after the
officer's report; the verdict compares the post-intervention water-level slope with the pre-alert slope.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from backend import db
from backend.governance.auth import AuthError, require

STATES = ["ALERT", "DECISION_SUPPORT", "FIELD_IMPLEMENTATION", "GEO_TAGGED_OFFICER_REPORT", "OUTCOME"]
TRANSITIONS = {  # from → (to, permission)
    "ALERT": ("DECISION_SUPPORT", "advance_ticket"),
    "DECISION_SUPPORT": ("FIELD_IMPLEMENTATION", "assign_ticket"),
    "FIELD_IMPLEMENTATION": ("GEO_TAGGED_OFFICER_REPORT", "submit_report"),
    "GEO_TAGGED_OFFICER_REPORT": ("OUTCOME", "close_ticket"),
}
MIN_POST_DAYS = 14
EFFECT_M_PER_DAY = 0.005      # slope change that counts as a real response


class WorkflowError(Exception):
    pass


def _ticket(conn, tid: int) -> dict:
    r = conn.execute("SELECT t.*, a.station_id, a.ts AS alert_ts, a.severity FROM tickets t "
                     "LEFT JOIN alerts a ON a.id=t.alert_id WHERE t.id=?", (tid,)).fetchone()
    if not r:
        raise WorkflowError(f"ticket {tid} not found")
    d = dict(r)
    d["notes"] = json.loads(d["notes"]) if d.get("notes") else {}
    return d


def _save(conn, tid, state, notes, actor, action, assignee=None):
    sets, args = ["state=?", "notes=?", "updated_at=?"], [state, json.dumps(notes), db.now_iso()]
    if assignee is not None:
        sets.append("assignee_id=?")
        args.append(assignee)
    conn.execute(f"UPDATE tickets SET {', '.join(sets)} WHERE id=?", (*args, tid))
    db.audit(conn, action, actor=actor, entity="tickets", entity_id=str(tid), details={"state": state})


def open_ticket(conn, alert_id: int, actor: str = "alert_engine") -> int:
    """Dedup: one non-closed ticket per alert."""
    r = conn.execute("SELECT id FROM tickets WHERE alert_id=? AND state!='OUTCOME'", (alert_id,)).fetchone()
    if r:
        return int(r[0])
    now = db.now_iso()
    tid = int(conn.execute(
        "INSERT INTO tickets(alert_id, state, notes, created_at, updated_at) VALUES (%s,%s,%s,%s,%s) RETURNING id",
        (alert_id, "ALERT", json.dumps({}), now, now)).fetchone()[0])
    db.audit(conn, "ticket_opened", actor=actor, entity="tickets", entity_id=str(tid),
             details={"alert_id": alert_id})
    return tid


def decision_support(conn, tid: int, claims: dict, recommendations: list[dict], language: str = "en") -> dict:
    require(claims, "advance_ticket")
    t = _ticket(conn, tid)
    _expect(t, "ALERT")
    if not recommendations or not all(r.get("citations") for r in recommendations if r["text"]):
        if not any("No grounded" in r.get("text", "") for r in recommendations):
            raise WorkflowError("decision support requires cited recommendations (or an explicit no-grounded result)")
    t["notes"]["decision_support"] = {"recommendations": recommendations, "language": language, "by": claims["name"]}
    _save(conn, tid, "DECISION_SUPPORT", t["notes"], claims["name"], "ticket_decision_support")
    return _ticket(conn, tid)


def assign(conn, tid: int, claims: dict, officer_id: int, intervention: str) -> dict:
    require(claims, "assign_ticket")
    t = _ticket(conn, tid)
    _expect(t, "DECISION_SUPPORT")
    o = conn.execute("SELECT role FROM users WHERE id=?", (officer_id,)).fetchone()
    if not o or o[0] != "FIELD_OFFICER":
        raise WorkflowError("assignee must be a FIELD_OFFICER")
    t["notes"]["implementation"] = {"intervention": intervention, "assigned_by": claims["name"],
                                    "assigned_at": db.now_iso()}
    _save(conn, tid, "FIELD_IMPLEMENTATION", t["notes"], claims["name"], "ticket_assigned", assignee=officer_id)
    return _ticket(conn, tid)


def submit_report(conn, tid: int, claims: dict, lat: float, lon: float, ts: str, notes: str,
                  photo_path: str | None = None) -> dict:
    require(claims, "submit_report")
    t = _ticket(conn, tid)
    _expect(t, "FIELD_IMPLEMENTATION")
    if str(t["assignee_id"]) != str(claims["sub"]):
        raise AuthError("only the assigned officer can report on this ticket")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise WorkflowError("invalid GPS coordinates")
    rep_ts = pd.Timestamp(ts)
    rep_ts = rep_ts.tz_localize("UTC") if rep_ts.tzinfo is None else rep_ts.tz_convert("UTC")
    conn.execute("INSERT INTO officer_reports(ticket_id, user_id, lat, lon, ts, notes, photo_path) VALUES (?,?,?,?,?,?,?)",
                 (tid, int(claims["sub"]), lat, lon, rep_ts.isoformat(), notes, photo_path))
    st = conn.execute("SELECT lat, lon FROM stations WHERE station_id=?", (t["station_id"],)).fetchone()
    dist = None
    if st and st[0] is not None:
        from backend.qc.pipeline import haversine_km
        dist = round(haversine_km(lat, lon, st[0], st[1]), 2)
    t["notes"]["report"] = {"lat": lat, "lon": lon, "ts": rep_ts.isoformat(), "distance_to_station_km": dist}
    _save(conn, tid, "GEO_TAGGED_OFFICER_REPORT", t["notes"], claims["name"], "ticket_report_submitted")
    return _ticket(conn, tid)


def evaluate_outcome(conn, tid: int) -> dict:
    """Compare validated water-level slope before the alert vs after the officer's report."""
    from scipy.stats import theilslopes

    from backend.alerts.engine import validated_daily

    t = _ticket(conn, tid)
    if "report" not in t["notes"]:
        raise WorkflowError("no officer report yet")
    rep = pd.Timestamp(t["notes"]["report"]["ts"])
    rep = rep.tz_localize("UTC") if rep.tzinfo is None else rep.tz_convert("UTC")
    alert_ts = pd.Timestamp(t["alert_ts"])
    alert_ts = alert_ts.tz_localize("UTC") if alert_ts.tzinfo is None else alert_ts.tz_convert("UTC")

    clean = pd.read_sql_query("SELECT ts, value_raw_m, label, provisional FROM readings_clean WHERE station_id=?",
                              conn, params=(t["station_id"],))
    if not clean.empty:
        kind = conn.execute("SELECT level_kind FROM stations WHERE station_id=?", (t["station_id"],)).fetchone()
        daily = validated_daily(clean, kind[0] if kind else "depth")
        pre = daily["depth"][(daily.index < alert_ts) & (daily.index >= alert_ts - pd.Timedelta(days=60))]
        post = daily["depth"][daily.index > rep]
        span = (post.index.max() - post.index.min()).days if len(post) > 1 else 0
        if span < MIN_POST_DAYS or len(pre) < 7:
            return {"ready": False, "post_days": span, "needed_days": MIN_POST_DAYS}
    else:
        seas = pd.read_sql_query(
            "SELECT period_start, value_clean_m FROM readings_seasonal_clean "
            "WHERE station_id=%s AND usable=TRUE AND value_clean_m IS NOT NULL ORDER BY period_start",
            conn, params=(t["station_id"],),
        )
        if seas.empty:
            return {"ready": False, "post_days": 0, "needed_days": MIN_POST_DAYS}
        seas["ts"] = pd.to_datetime(seas["period_start"], utc=True)
        s = seas.set_index("ts")["value_clean_m"].sort_index()
        pre = s[s.index < alert_ts]
        post = s[s.index > rep]
        span = (post.index.max() - post.index.min()).days if len(post) > 1 else 0
        if len(pre) < 2 or len(post) < 2:
            return {"ready": False, "post_days": span, "needed_seasons": 2}

    def slope(s):
        x = (s.index - s.index[0]).days.to_numpy(dtype=float)
        return float(theilslopes(s.to_numpy(), x)[0])

    s_pre, s_post = slope(pre), slope(post)
    delta = s_post - s_pre
    verdict = "improved" if delta < -EFFECT_M_PER_DAY else "worsened" if delta > EFFECT_M_PER_DAY else "no_change"
    return {"ready": True, "pre_slope_cm_per_day": round(s_pre * 100, 2), "post_slope_cm_per_day": round(s_post * 100, 2),
            "delta_cm_per_day": round(delta * 100, 2), "verdict": verdict, "post_days": span,
            "pre_window": [pre.index.min().isoformat(), pre.index.max().isoformat()],
            "post_window": [post.index.min().isoformat(), post.index.max().isoformat()]}


def close(conn, tid: int, claims: dict) -> dict:
    require(claims, "close_ticket")
    t = _ticket(conn, tid)
    _expect(t, "GEO_TAGGED_OFFICER_REPORT")
    out = evaluate_outcome(conn, tid)
    if not out["ready"]:
        raise WorkflowError(f"outcome needs >= {MIN_POST_DAYS} days of validated post-intervention data "
                            f"(have {out['post_days']})")
    t["notes"]["outcome"] = out
    _save(conn, tid, "OUTCOME", t["notes"], claims["name"], "ticket_closed")
    return _ticket(conn, tid)


def auto_close_ready(conn) -> list[int]:
    """System sweep: close tickets whose post-intervention data window is now complete."""
    closed = []
    for (tid,) in conn.execute("SELECT id FROM tickets WHERE state='GEO_TAGGED_OFFICER_REPORT'").fetchall():
        out = evaluate_outcome(conn, tid)
        if out["ready"]:
            t = _ticket(conn, tid)
            t["notes"]["outcome"] = out
            _save(conn, tid, "OUTCOME", t["notes"], "system", "ticket_closed_auto")
            closed.append(tid)
    return closed


def _expect(t, state):
    if t["state"] != state:
        raise WorkflowError(f"ticket {t['id']} is {t['state']}; expected {state} "
                            f"(allowed: {state} → {TRANSITIONS.get(state, ('-',))[0]})")
