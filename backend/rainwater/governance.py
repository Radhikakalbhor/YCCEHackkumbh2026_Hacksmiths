"""Governance bridge linking Rainwater Harvesting interventions to NeerSetu's 5-state ticket workflow."""
from __future__ import annotations

import json
from typing import Any

from backend import db
from backend.governance import workflow as W
from backend.governance.auth import require
from backend.rainwater import store as S


def open_intervention_ticket(conn, intervention_id: int, claims: dict[str, Any]) -> dict[str, Any]:
    """Create (or return existing non-closed) governance ticket for a Rainwater intervention."""
    require(claims, "create_rainwater_ticket")
    iv = S.get_intervention(conn, intervention_id)
    actor = claims.get("name") or claims.get("username") or "unknown"

    if iv.get("ticket_id"):
        existing = conn.execute("SELECT id, state FROM tickets WHERE id=%s", (iv["ticket_id"],)).fetchone()
        if existing and existing[1] != "OUTCOME":
            return W._ticket(conn, int(existing[0]))

    stations = iv.get("stations") or []
    sid = stations[0]["station_id"] if stations else None
    lat = iv.get("lat")
    lon = iv.get("lon")
    if lat is not None and lon is not None:
        loc = {"lat": round(float(lat), 6), "lon": round(float(lon), 6), "status": "available", "source": "rainwater_planned"}
    else:
        loc = W.resolve_station_location(conn, sid, None, None)

    # Pull screening recommendation citations if linked to an assessment
    suggested_recs: list[dict[str, Any]] = []
    if iv.get("assessment_id"):
        recs = S.get_recommendations_for_assessment(conn, int(iv["assessment_id"]))
        match = [r for r in recs if r["structure"] == iv["structure_type"]] or recs[:1]
        for r in match:
            cites = [[b, 1] for b in (r.get("basis") or ["CGWB Artificial Recharge Manual (2007)"])]
            suggested_recs.append({
                "text": f"{r['label']} ({r['suitability']}) — {'; '.join(r['reasons'][:2])} [{cites[0][0]}, p.1]",
                "citations": cites,
            })
    if not suggested_recs:
        suggested_recs = [{
            "text": f"Implement {iv['structure_type']} screening plan with pre-filtration [CGWB Artificial Recharge Manual (2007), p.1]",
            "citations": [["CGWB Artificial Recharge Manual (2007)", 1]],
        }]

    now = db.now_iso()
    notes = {
        "location": loc,
        "rainwater_intervention": {
            "intervention_id": intervention_id,
            "structure_type": iv["structure_type"],
            "title": iv["title"],
            "estimated_cost_inr": iv.get("estimated_cost_inr"),
        },
        "suggested_recommendations": suggested_recs,
    }
    tid = int(
        conn.execute(
            "INSERT INTO tickets(alert_id, state, notes, created_at, updated_at, source_type, rainwater_intervention_id) "
            "VALUES (NULL, 'ALERT', %s, %s, %s, 'rainwater', %s) RETURNING id",
            (json.dumps(notes), now, now, intervention_id),
        ).fetchone()[0]
    )
    conn.execute(
        "UPDATE rainwater_interventions SET ticket_id=%s, updated_at=%s WHERE id=%s",
        (tid, now, intervention_id),
    )
    db.audit(
        conn,
        "rainwater.ticket.create",
        actor=actor,
        entity="rainwater_intervention",
        entity_id=str(intervention_id),
        details={"ticket_id": tid, "location_status": loc["status"]},
    )
    return W._ticket(conn, tid)
