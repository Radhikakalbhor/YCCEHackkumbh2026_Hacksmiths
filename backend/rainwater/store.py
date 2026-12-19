"""Persistence store for Rainwater Harvesting assessments, interventions, media, costs & observations."""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from pathlib import Path
from typing import Any

from backend import config, db
from backend.rainwater.calculator import (
    RainwaterCalculationInput,
    ValidationError,
    calculate_rainwater_harvesting,
)
from backend.rainwater.recommender import SiteConditions, recommend_structures
from backend.rainwater.schemas import (
    AssessmentCreate,
    CalculateRequest,
    CostCreate,
    InterventionCreate,
    InterventionUpdate,
    ObservationCreate,
    ProgressCreate,
)

MAX_MEDIA_BYTES = 5 * 1024 * 1024
ALLOWED_MEDIA_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
}
LOCATION_MISMATCH_THRESHOLD_M = 500.0


class NotFoundError(LookupError):
    """Raised when a requested rainwater entity does not exist."""


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres (WGS84 spherical earth radius 6371 km)."""
    r_km = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2.0) ** 2
    return 2.0 * r_km * math.asin(min(1.0, math.sqrt(a)))


def run_calculation_and_recommendations(req: CalculateRequest) -> dict[str, Any]:
    calc = calculate_rainwater_harvesting(
        RainwaterCalculationInput(
            annual_rainfall_mm=req.annual_rainfall_mm,
            roof_area_m2=req.roof_area_m2,
            roof_type=req.roof_type,
            runoff_coefficient_override=req.runoff_coefficient,
            rainfall_provenance=req.rainfall_provenance,
            area_provenance=req.area_provenance,
            first_flush_loss_fraction=req.first_flush_loss_fraction,
            monthly_rainfall_mm=req.monthly_rainfall_mm,
            household_population=req.household_population,
            per_capita_demand_lpcd=req.per_capita_demand_lpcd,
            dry_period_days=req.dry_period_days,
            storage_fraction_override=req.storage_fraction_override,
            recharge_fraction_override=req.recharge_fraction_override,
            recharge_capture_efficiency=req.recharge_capture_efficiency,
            enable_storage=req.enable_storage,
            enable_recharge=req.enable_recharge,
        )
    )
    recs = (
        recommend_structures(
            calc,
            SiteConditions(
                soil_permeability=req.soil_type,
                soil_infiltration_mm_per_hr=req.soil_infiltration_mm_per_hr,
                slope_pct=req.slope_pct,
                geology_aquifer=req.geology_aquifer,
                open_land_area_m2=req.open_land_area_m2,
                groundwater_depth_m_bgl=req.groundwater_depth_m_bgl,
                water_quality=req.water_quality,
                channel_width_m=req.channel_width_m,
                catchment_area_ha=req.catchment_area_ha,
            ),
        )
        if req.include_recommendations
        else None
    )
    return {"calculation": calc, "recommendations": recs}


def create_assessment(conn, claims: dict[str, Any], req: AssessmentCreate) -> dict[str, Any]:
    res = run_calculation_and_recommendations(req)
    calc = res["calculation"]
    recs_bundle = res["recommendations"] or {"recommendations": []}
    coeff_info = calc["inputs"]["runoff_coefficient"]
    ff_info = calc["inputs"]["first_flush_loss_fraction"]
    now = db.now_iso()
    user_id = int(claims["sub"]) if claims.get("sub") else None

    row = conn.execute(
        "INSERT INTO rainwater_assessments("
        "user_id, state, district, location_name, lat, lon, roof_area_m2, roof_type, "
        "annual_rainfall_mm, rainfall_provenance, runoff_coefficient, coefficient_origin, "
        "soil_type, soil_infiltration_mm_per_hr, slope_pct, geology_aquifer, "
        "open_land_area_m2, groundwater_depth_m_bgl, water_quality, "
        "household_population, per_capita_demand_lpcd, dry_period_days, "
        "first_flush_loss_fraction, monthly_rainfall_json, calculation_json, created_at"
        ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (
            user_id, req.state, req.district, req.location_name, req.lat, req.lon,
            req.roof_area_m2, coeff_info["roof_type"], req.annual_rainfall_mm, req.rainfall_provenance,
            coeff_info["value"], coeff_info["origin"], req.soil_type, req.soil_infiltration_mm_per_hr,
            req.slope_pct, req.geology_aquifer, req.open_land_area_m2, req.groundwater_depth_m_bgl,
            req.water_quality, req.household_population, req.per_capita_demand_lpcd, req.dry_period_days,
            ff_info["value"],
            json.dumps(req.monthly_rainfall_mm) if req.monthly_rainfall_mm is not None else None,
            json.dumps(calc),
            now,
        ),
    ).fetchone()
    aid = int(row[0])

    saved_recs: list[dict[str, Any]] = []
    for rec in recs_bundle["recommendations"]:
        r_row = conn.execute(
            "INSERT INTO rainwater_recommendations("
            "assessment_id, structure, label, suitability, confidence, reasons_json, basis_json, "
            "inputs_used_json, inputs_missing_json, dimensions_json, cost_range_json, disclaimer, provenance"
            ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (
                aid, rec["structure"], rec["label"], rec["suitability"], rec["confidence"],
                json.dumps(rec["reasons"]), json.dumps(rec["basis"]),
                json.dumps(rec["inputs_used"]), json.dumps(rec["inputs_missing"]),
                json.dumps(rec["suggested_dimensions"]) if rec["suggested_dimensions"] is not None else None,
                json.dumps(rec["cost_range"]), rec["disclaimer"], rec["provenance"],
            ),
        ).fetchone()
        saved_recs.append({"id": int(r_row[0]), **rec})

    db.audit(
        conn,
        "rainwater.assessment.create",
        actor=claims.get("name") or claims.get("username", "unknown"),
        entity="rainwater_assessment",
        entity_id=str(aid),
        details={"state": req.state, "district": req.district, "roof_area_m2": req.roof_area_m2},
    )
    return get_assessment(conn, aid)


def _decode_assessment(row: dict[str, Any], recs: list[dict[str, Any]]) -> dict[str, Any]:
    out = dict(row)
    out["monthly_rainfall_mm"] = json.loads(out.pop("monthly_rainfall_json")) if out.get("monthly_rainfall_json") else None
    out["calculation"] = json.loads(out.pop("calculation_json"))
    out["recommendations"] = recs
    return out


def _decode_recommendation(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "assessment_id": int(r["assessment_id"]),
        "structure": r["structure"],
        "label": r["label"],
        "suitability": r["suitability"],
        "confidence": r["confidence"],
        "reasons": json.loads(r["reasons_json"]),
        "basis": json.loads(r["basis_json"]),
        "inputs_used": json.loads(r["inputs_used_json"]),
        "inputs_missing": json.loads(r["inputs_missing_json"]),
        "suggested_dimensions": json.loads(r["dimensions_json"]) if r.get("dimensions_json") else None,
        "cost_range": json.loads(r["cost_range_json"]),
        "disclaimer": r["disclaimer"],
        "provenance": r["provenance"],
    }


def list_assessments(conn, limit: int = 100) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT id, state, district, location_name, lat, lon, roof_area_m2, roof_type, "
        "annual_rainfall_mm, rainfall_provenance, runoff_coefficient, coefficient_origin, created_at "
        "FROM rainwater_assessments ORDER BY id DESC LIMIT %s",
        (min(max(limit, 1), 500),),
    )
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def get_recommendations_for_assessment(conn, assessment_id: int) -> list[dict[str, Any]]:
    exists = conn.execute("SELECT 1 FROM rainwater_assessments WHERE id=%s", (assessment_id,)).fetchone()
    if exists is None:
        raise NotFoundError(f"assessment {assessment_id} not found")
    cur = conn.execute("SELECT * FROM rainwater_recommendations WHERE assessment_id=%s ORDER BY id", (assessment_id,))
    cols = [d[0] for d in cur.description]
    return [_decode_recommendation(dict(zip(cols, r))) for r in cur.fetchall()]


def get_assessment(conn, assessment_id: int) -> dict[str, Any]:
    cur = conn.execute("SELECT * FROM rainwater_assessments WHERE id=%s", (assessment_id,))
    row = cur.fetchone()
    if row is None:
        raise NotFoundError(f"assessment {assessment_id} not found")
    cols = [d[0] for d in cur.description]
    rec_rows = get_recommendations_for_assessment(conn, assessment_id)
    return _decode_assessment(dict(zip(cols, row)), rec_rows)


def find_nearby_stations(conn, lat: float, lon: float, radius_km: float = 25.0, limit: int = 15) -> list[dict[str, Any]]:
    """Find real DWLR stations with valid coordinates within ``radius_km``."""
    cur = conn.execute(
        "SELECT station_id, name, lat, lon, district, state, resolution FROM stations "
        "WHERE lat IS NOT NULL AND lon IS NOT NULL"
    )
    cols = [d[0] for d in cur.description]
    matches: list[dict[str, Any]] = []
    for raw in cur.fetchall():
        st = dict(zip(cols, raw))
        dist = haversine_km(lat, lon, float(st["lat"]), float(st["lon"]))
        if dist <= radius_km:
            st["distance_km"] = round(dist, 3)
            matches.append(st)
    matches.sort(key=lambda x: x["distance_km"])
    return matches[:limit]


def create_intervention(conn, claims: dict[str, Any], req: InterventionCreate) -> dict[str, Any]:
    lat, lon = req.lat, req.lon
    state, district = req.state, req.district
    if req.assessment_id is not None:
        assess = conn.execute(
            "SELECT id, state, district, lat, lon FROM rainwater_assessments WHERE id=%s", (req.assessment_id,)
        ).fetchone()
        if assess is None:
            raise NotFoundError(f"assessment {req.assessment_id} not found")
        state = state or assess[1]
        district = district or assess[2]
        if lat is None and assess[3] is not None and assess[4] is not None:
            lat, lon = float(assess[3]), float(assess[4])

    if req.recommendation_id is not None:
        rec = conn.execute("SELECT id FROM rainwater_recommendations WHERE id=%s", (req.recommendation_id,)).fetchone()
        if rec is None:
            raise NotFoundError(f"recommendation {req.recommendation_id} not found")

    now = db.now_iso()
    user_id = int(claims["sub"]) if claims.get("sub") else None
    row = conn.execute(
        "INSERT INTO rainwater_interventions("
        "assessment_id, recommendation_id, structure_type, title, state, district, lat, lon, "
        "install_date, status, estimated_cost_inr, created_by, created_at, updated_at"
        ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (
            req.assessment_id, req.recommendation_id, req.structure_type, req.title, state, district,
            lat, lon, req.install_date, req.status, req.estimated_cost_inr, user_id, now, now,
        ),
    ).fetchone()
    iid = int(row[0])

    if req.estimated_cost_inr is not None and req.estimated_cost_inr > 0:
        conn.execute(
            "INSERT INTO rainwater_intervention_costs("
            "intervention_id, recorded_by, cost_kind, amount_inr, category, source_or_reference, notes, recorded_at"
            ") VALUES (%s,%s,'estimated',%s,'screening_budget','Assessment baseline estimate',%s,%s)",
            (iid, user_id, req.estimated_cost_inr, "Initial planned cost at intervention creation", now),
        )

    linked_stations = 0
    if lat is not None and lon is not None:
        for st in find_nearby_stations(conn, lat, lon, radius_km=req.search_radius_km):
            conn.execute(
                "INSERT INTO rainwater_intervention_stations(intervention_id, station_id, distance_km, link_method, linked_at) "
                "VALUES (%s,%s,%s,'auto_radius',%s) ON CONFLICT(intervention_id, station_id) DO NOTHING",
                (iid, st["station_id"], st["distance_km"], now),
            )
            linked_stations += 1

    db.audit(
        conn,
        "rainwater.intervention.create",
        actor=claims.get("name") or claims.get("username", "unknown"),
        entity="rainwater_intervention",
        entity_id=str(iid),
        details={"structure_type": req.structure_type, "linked_stations": linked_stations, "radius_km": req.search_radius_km},
    )
    return get_intervention(conn, iid)


def _fetch_rows(conn, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def list_interventions(conn, limit: int = 100) -> list[dict[str, Any]]:
    return _fetch_rows(
        conn,
        "SELECT * FROM rainwater_interventions ORDER BY id DESC LIMIT %s",
        (min(max(limit, 1), 500),),
    )


def get_intervention(conn, intervention_id: int) -> dict[str, Any]:
    rows = _fetch_rows(conn, "SELECT * FROM rainwater_interventions WHERE id=%s", (intervention_id,))
    if not rows:
        raise NotFoundError(f"intervention {intervention_id} not found")
    iv = rows[0]
    iv["stations"] = _fetch_rows(
        conn,
        "SELECT l.*, s.name AS station_name, s.lat, s.lon, s.resolution "
        "FROM rainwater_intervention_stations l JOIN stations s ON s.station_id=l.station_id "
        "WHERE l.intervention_id=%s ORDER BY l.distance_km",
        (intervention_id,),
    )
    iv["progress"] = _fetch_rows(
        conn, "SELECT * FROM rainwater_intervention_progress WHERE intervention_id=%s ORDER BY id DESC", (intervention_id,)
    )
    iv["media"] = _fetch_rows(
        conn,
        "SELECT id, intervention_id, uploaded_by, media_type, size_bytes, sha256, caption, uploaded_at "
        "FROM rainwater_intervention_media WHERE intervention_id=%s ORDER BY id DESC",
        (intervention_id,),
    )
    costs = _fetch_rows(
        conn, "SELECT * FROM rainwater_intervention_costs WHERE intervention_id=%s ORDER BY id DESC", (intervention_id,)
    )
    iv["costs"] = costs
    iv["cost_summary"] = {
        "estimated_total_inr": round(sum(float(c["amount_inr"]) for c in costs if c["cost_kind"] == "estimated"), 2),
        "actual_total_inr": round(sum(float(c["amount_inr"]) for c in costs if c["cost_kind"] == "actual"), 2),
        "currency": "INR",
    }
    iv["observations"] = _fetch_rows(
        conn, "SELECT * FROM rainwater_intervention_observations WHERE intervention_id=%s ORDER BY id DESC", (intervention_id,)
    )
    return iv


def update_intervention(conn, claims: dict[str, Any], intervention_id: int, req: InterventionUpdate) -> dict[str, Any]:
    iv = get_intervention(conn, intervention_id)
    fields: dict[str, Any] = {}
    for k in ("title", "install_date", "status", "estimated_cost_inr", "lat", "lon"):
        val = getattr(req, k)
        if val is not None:
            fields[k] = val
    if not fields:
        return iv
    fields["updated_at"] = db.now_iso()
    sets = ", ".join(f"{k}=%s" for k in fields)
    conn.execute(f"UPDATE rainwater_interventions SET {sets} WHERE id=%s", (*fields.values(), intervention_id))
    db.audit(
        conn,
        "rainwater.intervention.update",
        actor=claims.get("name") or claims.get("username", "unknown"),
        entity="rainwater_intervention",
        entity_id=str(intervention_id),
        details=fields,
    )
    return get_intervention(conn, intervention_id)


def add_progress(conn, claims: dict[str, Any], intervention_id: int, req: ProgressCreate) -> dict[str, Any]:
    iv = get_intervention(conn, intervention_id)
    dist_m: float | None = None
    mismatch = False
    if req.lat is not None and req.lon is not None and iv.get("lat") is not None and iv.get("lon") is not None:
        dist_m = round(haversine_km(float(iv["lat"]), float(iv["lon"]), req.lat, req.lon) * 1000.0, 2)
        mismatch = dist_m > LOCATION_MISMATCH_THRESHOLD_M
    now = db.now_iso()
    user_id = int(claims["sub"]) if claims.get("sub") else None
    row = conn.execute(
        "INSERT INTO rainwater_intervention_progress("
        "intervention_id, recorded_by, milestone_status, pct_complete, notes, lat, lon, "
        "distance_from_planned_m, location_mismatch, recorded_at"
        ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (intervention_id, user_id, req.milestone_status, req.pct_complete, req.notes, req.lat, req.lon, dist_m, mismatch, now),
    ).fetchone()
    conn.execute("UPDATE rainwater_interventions SET status=%s, updated_at=%s WHERE id=%s", (req.milestone_status, now, intervention_id))
    db.audit(
        conn,
        "rainwater.progress.create",
        actor=claims.get("name") or claims.get("username", "unknown"),
        entity="rainwater_intervention",
        entity_id=str(intervention_id),
        details={"progress_id": int(row[0]), "status": req.milestone_status, "pct": req.pct_complete, "location_mismatch": mismatch},
    )
    return get_intervention(conn, intervention_id)


def _detect_media_mime(content: bytes, declared_mime: str | None) -> str | None:
    if len(content) >= 3 and content[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(content) >= 8 and content[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    if len(content) >= 4 and content[:4] == b"%PDF":
        return "application/pdf"
    if declared_mime and declared_mime.lower() in ALLOWED_MEDIA_MIME:
        return None  # Reject spoofed content when magic bytes do not match!
    return None


def add_media(
    conn,
    claims: dict[str, Any],
    intervention_id: int,
    content: bytes,
    declared_mime: str | None,
    caption: str | None = None,
) -> dict[str, Any]:
    get_intervention(conn, intervention_id)
    if not content or len(content) > MAX_MEDIA_BYTES:
        raise ValidationError("Media file must be non-empty and <= 5 MB.")
    mime = _detect_media_mime(content, declared_mime)
    if mime is None:
        raise ValidationError("Unsupported or invalid file signature; allowed: JPEG, PNG, WEBP, PDF.")

    ext = ALLOWED_MEDIA_MIME[mime]
    digest = hashlib.sha256(content).hexdigest()
    upload_dir = config.ROOT / "data" / "uploads" / "rainwater"
    upload_dir.mkdir(parents=True, exist_ok=True)
    server_filename = f"iv{intervention_id}_{uuid.uuid4().hex}{ext}"
    target = (upload_dir / server_filename).resolve()
    if upload_dir.resolve() not in target.parents:
        raise ValidationError("Invalid upload target path.")
    target.write_bytes(content)

    rel_path = f"data/uploads/rainwater/{server_filename}"
    now = db.now_iso()
    user_id = int(claims["sub"]) if claims.get("sub") else None
    row = conn.execute(
        "INSERT INTO rainwater_intervention_media("
        "intervention_id, uploaded_by, stored_path, media_type, size_bytes, sha256, caption, uploaded_at"
        ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (intervention_id, user_id, rel_path, mime, len(content), digest, caption, now),
    ).fetchone()
    mid = int(row[0])
    db.audit(
        conn,
        "rainwater.media.upload",
        actor=claims.get("name") or claims.get("username", "unknown"),
        entity="rainwater_intervention",
        entity_id=str(intervention_id),
        details={"media_id": mid, "media_type": mime, "size_bytes": len(content)},
    )
    return {
        "id": mid,
        "intervention_id": intervention_id,
        "media_type": mime,
        "size_bytes": len(content),
        "sha256": digest,
        "caption": caption,
        "uploaded_at": now,
    }


def get_media_file(conn, intervention_id: int, media_id: int) -> tuple[Path, str]:
    row = conn.execute(
        "SELECT stored_path, media_type FROM rainwater_intervention_media WHERE id=%s AND intervention_id=%s",
        (media_id, intervention_id),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"media {media_id} not found for intervention {intervention_id}")
    path = (config.ROOT / row[0]).resolve()
    base = (config.ROOT / "data" / "uploads" / "rainwater").resolve()
    if base not in path.parents or not path.exists():
        raise NotFoundError("stored media file unavailable on disk")
    return path, str(row[1])


def add_cost(conn, claims: dict[str, Any], intervention_id: int, req: CostCreate) -> dict[str, Any]:
    get_intervention(conn, intervention_id)
    now = db.now_iso()
    user_id = int(claims["sub"]) if claims.get("sub") else None
    row = conn.execute(
        "INSERT INTO rainwater_intervention_costs("
        "intervention_id, recorded_by, cost_kind, amount_inr, category, source_or_reference, notes, recorded_at"
        ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (intervention_id, user_id, req.cost_kind, req.amount_inr, req.category, req.source_or_reference, req.notes, now),
    ).fetchone()
    db.audit(
        conn,
        "rainwater.cost.create",
        actor=claims.get("name") or claims.get("username", "unknown"),
        entity="rainwater_intervention",
        entity_id=str(intervention_id),
        details={"cost_id": int(row[0]), "cost_kind": req.cost_kind, "amount_inr": req.amount_inr},
    )
    return get_intervention(conn, intervention_id)


def add_observation(conn, claims: dict[str, Any], intervention_id: int, req: ObservationCreate) -> dict[str, Any]:
    get_intervention(conn, intervention_id)
    now = db.now_iso()
    user_id = int(claims["sub"]) if claims.get("sub") else None
    obs_ts = req.observed_at or now
    row = conn.execute(
        "INSERT INTO rainwater_intervention_observations("
        "intervention_id, recorded_by, observed_at, water_level_m_bgl, storage_pct, "
        "functional_status, water_quality_note, notes, provenance, created_at"
        ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (
            intervention_id, user_id, obs_ts, req.water_level_m_bgl, req.storage_pct,
            req.functional_status, req.water_quality_note, req.notes, req.provenance, now,
        ),
    ).fetchone()
    db.audit(
        conn,
        "rainwater.observation.create",
        actor=claims.get("name") or claims.get("username", "unknown"),
        entity="rainwater_intervention",
        entity_id=str(intervention_id),
        details={"observation_id": int(row[0]), "functional_status": req.functional_status, "provenance": req.provenance},
    )
    return get_intervention(conn, intervention_id)
