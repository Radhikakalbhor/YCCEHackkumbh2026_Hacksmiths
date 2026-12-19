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


def _valid_coord(lat: Any, lon: Any) -> bool:
    try:
        la, lo = float(lat), float(lon)
        return bool(np.isfinite(la) and np.isfinite(lo) and -90 <= la <= 90 and -180 <= lo <= 180)
    except (TypeError, ValueError):
        return False


def resolve_station_location(conn, station_id: str | None, lat: float | None = None, lon: float | None = None) -> dict:
    """Resolve ticket coordinates from ingested coords, else station registry, else explicit 'location unavailable'."""
    if _valid_coord(lat, lon):
        return {"lat": round(float(lat), 6), "lon": round(float(lon), 6), "status": "available", "source": "ingested"}
    if station_id:
        row = conn.execute("SELECT lat, lon FROM stations WHERE station_id=?", (station_id,)).fetchone()
        if row and _valid_coord(row[0], row[1]):
            return {"lat": round(float(row[0]), 6), "lon": round(float(row[1]), 6),
                    "status": "available", "source": "station_registry"}
    return {"lat": None, "lon": None, "status": "location unavailable", "source": None}


def _ticket(conn, tid: int) -> dict:
    r = conn.execute("SELECT t.*, a.station_id, a.ts AS alert_ts, a.severity, s.lat AS station_lat, "
                     "s.lon AS station_lon, ri.lat AS rw_lat, ri.lon AS rw_lon, "
                     "(SELECT rs.station_id FROM rainwater_intervention_stations rs "
                     " WHERE rs.intervention_id=t.rainwater_intervention_id ORDER BY rs.distance_km LIMIT 1) AS rw_station_id "
                     "FROM tickets t LEFT JOIN alerts a ON a.id=t.alert_id "
                     "LEFT JOIN stations s ON s.station_id=a.station_id "
                     "LEFT JOIN rainwater_interventions ri ON ri.id=t.rainwater_intervention_id "
                     "WHERE t.id=?", (tid,)).fetchone()
    if not r:
        raise WorkflowError(f"ticket {tid} not found")
    d = dict(r)
    if not d.get("station_id") and d.get("rw_station_id"):
        d["station_id"] = d["rw_station_id"]
    d["notes"] = json.loads(d["notes"]) if d.get("notes") else {}
    loc = d["notes"].get("location")
    if not isinstance(loc, dict) or loc.get("status") != "available":
        loc = resolve_station_location(
            conn,
            d.get("station_id"),
            (loc.get("lat") if isinstance(loc, dict) else None) if (loc and loc.get("lat") is not None) else d.get("rw_lat"),
            (loc.get("lon") if isinstance(loc, dict) else None) if (loc and loc.get("lon") is not None) else d.get("rw_lon"),
        )
    d["lat"], d["lon"], d["location_status"] = loc["lat"], loc["lon"], loc["status"]
    d.pop("station_lat", None)
    d.pop("station_lon", None)
    d.pop("rw_lat", None)
    d.pop("rw_lon", None)
    d.pop("rw_station_id", None)
    return d


def _save(conn, tid, state, notes, actor, action, assignee=None):
    sets, args = ["state=?", "notes=?", "updated_at=?"], [state, json.dumps(notes), db.now_iso()]
    if assignee is not None:
        sets.append("assignee_id=?")
        args.append(assignee)
    conn.execute(f"UPDATE tickets SET {', '.join(sets)} WHERE id=?", (*args, tid))
    db.audit(conn, action, actor=actor, entity="tickets", entity_id=str(tid), details={"state": state})


def open_ticket(conn, alert_id: int, actor: str = "alert_engine", lat: float | None = None,
                lon: float | None = None) -> int:
    """Dedup: one non-closed ticket per alert. Resolves station coordinates or marks 'location unavailable'."""
    ar = conn.execute("SELECT station_id FROM alerts WHERE id=?", (alert_id,)).fetchone()
    sid = ar[0] if ar else None
    loc = resolve_station_location(conn, sid, lat, lon)
    r = conn.execute("SELECT id, notes FROM tickets WHERE alert_id=? AND state!='OUTCOME'", (alert_id,)).fetchone()
    if r:
        notes = json.loads(r[1]) if r[1] else {}
        if "location" not in notes or (notes["location"].get("status") != "available" and loc["status"] == "available"):
            notes["location"] = loc
            conn.execute("UPDATE tickets SET notes=?, updated_at=? WHERE id=?", (json.dumps(notes), db.now_iso(), r[0]))
        return int(r[0])
    now = db.now_iso()
    notes = {"location": loc}
    tid = int(conn.execute(
        "INSERT INTO tickets(alert_id, state, notes, created_at, updated_at) VALUES (%s,%s,%s,%s,%s) RETURNING id",
        (alert_id, "ALERT", json.dumps(notes), now, now)).fetchone()[0])
    db.audit(conn, "ticket_opened", actor=actor, entity="tickets", entity_id=str(tid),
             details={"alert_id": alert_id, "location_status": loc["status"]})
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
    rid = int(conn.execute(
        "INSERT INTO officer_reports(ticket_id, user_id, lat, lon, ts, notes, photo_path) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (tid, int(claims["sub"]), lat, lon, rep_ts.isoformat(), notes, photo_path),
    ).fetchone()[0])
    st = conn.execute("SELECT lat, lon FROM stations WHERE station_id=?", (t["station_id"],)).fetchone() if t.get("station_id") else None
    dist = None
    if st and st[0] is not None:
        from backend.qc.pipeline import haversine_km
        dist = round(haversine_km(lat, lon, st[0], st[1]), 2)
    dist_planned_m = None
    location_mismatch = False
    if t.get("lat") is not None and t.get("lon") is not None:
        from backend.qc.pipeline import haversine_km
        dist_planned_m = round(haversine_km(lat, lon, float(t["lat"]), float(t["lon"])) * 1000.0, 2)
        location_mismatch = dist_planned_m > 500.0
    t["notes"]["report"] = {"report_id": rid, "lat": lat, "lon": lon, "ts": rep_ts.isoformat(),
                            "distance_to_station_km": dist, "distance_to_planned_m": dist_planned_m,
                            "location_mismatch": location_mismatch}
    _save(conn, tid, "GEO_TAGGED_OFFICER_REPORT", t["notes"], claims["name"], "ticket_report_submitted")
    if t.get("rainwater_intervention_id"):
        ri_id = int(t["rainwater_intervention_id"])
        conn.execute(
            "INSERT INTO rainwater_intervention_progress("
            "intervention_id, recorded_by, milestone_status, pct_complete, notes, lat, lon, "
            "distance_from_planned_m, location_mismatch, recorded_at"
            ") VALUES (%s,%s,'completed',100.0,%s,%s,%s,%s,%s,%s)",
            (ri_id, int(claims["sub"]), notes, lat, lon, dist_planned_m, location_mismatch, db.now_iso()),
        )
        conn.execute("UPDATE rainwater_interventions SET status='completed', updated_at=%s WHERE id=%s", (db.now_iso(), ri_id))
    return _ticket(conn, tid)


MAX_PHOTO_BYTES = 5 * 1024 * 1024


def _image_ext(content: bytes) -> str | None:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if content.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "webp"
    return None


def attach_report_photo(conn, report_id: int, claims: dict, content: bytes, content_type: str | None = None) -> dict:
    from backend import config

    require(claims, "submit_report")
    if not content or len(content) > MAX_PHOTO_BYTES:
        raise WorkflowError(f"photo must be 1..{MAX_PHOTO_BYTES} bytes")
    if content_type and content_type.split(";")[0].strip().lower() not in {"image/png", "image/jpeg", "image/webp"}:
        raise WorkflowError("unsupported photo content-type")
    ext = _image_ext(content)
    if ext is None:
        raise WorkflowError("invalid image file (only PNG/JPEG/WEBP allowed)")
    row = conn.execute("SELECT id, ticket_id, user_id FROM officer_reports WHERE id=?", (report_id,)).fetchone()
    if not row:
        raise WorkflowError(f"report {report_id} not found")
    if str(row["user_id"]) != str(claims["sub"]) and claims.get("role") != "ADMIN":
        raise AuthError("only the submitting officer can attach a photo")
    up_dir = config.ROOT / "data" / "uploads" / "reports"
    up_dir.mkdir(parents=True, exist_ok=True)
    path = up_dir / f"report_{report_id}.{ext}"
    path.write_bytes(content)
    rel = path.relative_to(config.ROOT).as_posix()
    conn.execute("UPDATE officer_reports SET photo_path=? WHERE id=?", (rel, report_id))
    db.audit(conn, "report_photo_attached", actor=claims["name"], entity="officer_reports",
             entity_id=str(report_id), details={"photo_path": rel, "bytes": len(content)})
    return {"report_id": report_id, "ticket_id": int(row["ticket_id"]), "photo_path": rel, "bytes": len(content)}


def evaluate_outcome(conn, tid: int) -> dict:
    """Compare validated water-level slope before the alert vs after the officer's report."""
    from scipy.stats import theilslopes

    from backend.alerts.engine import validated_daily

    t = _ticket(conn, tid)
    if "report" not in t["notes"]:
        raise WorkflowError("no officer report yet")
    rep = pd.Timestamp(t["notes"]["report"]["ts"])
    rep = rep.tz_localize("UTC") if rep.tzinfo is None else rep.tz_convert("UTC")
    base_ts = t.get("alert_ts") or t["notes"].get("rainwater_intervention", {}).get("install_date") or rep.isoformat()
    alert_ts = pd.Timestamp(base_ts)
    alert_ts = alert_ts.tz_localize("UTC") if alert_ts.tzinfo is None else alert_ts.tz_convert("UTC")
    if not t.get("station_id"):
        return {"ready": False, "post_days": 0, "needed_days": MIN_POST_DAYS, "reason": "no linked DWLR station"}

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
