"""FastAPI router for Rainwater Harvesting & Recharge Planner (/rainwater/*).

Enforces server-side JWT + RBAC on every endpoint, maps calculation/domain
ValidationError to 422 (never 500), and follows backend/api/weather_api.py conventions.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile

from backend.governance import auth
from backend.rainwater import config as rw_cfg
from backend.rainwater import store as S
from backend.rainwater.calculator import ValidationError
from backend.rainwater.recommender import load_rules_config
from backend.rainwater.schemas import (
    AssessmentCreate,
    CalculateRequest,
    CostCreate,
    InterventionCreate,
    InterventionUpdate,
    ObservationCreate,
    ProgressCreate,
)


def _has_any_perm(claims: dict, perms: tuple[str, ...]) -> None:
    role = claims.get("role", "")
    if not any(auth.can(role, p) for p in perms):
        raise HTTPException(403, f"role {role} lacks any of permissions {list(perms)}")


def _translate_error(exc: Exception) -> None:
    if isinstance(exc, ValidationError):
        raise HTTPException(422, str(exc)) from exc
    if isinstance(exc, S.NotFoundError):
        raise HTTPException(404, str(exc)) from exc
    if isinstance(exc, auth.AuthError):
        raise HTTPException(403, str(exc)) from exc
    raise exc


def build(need, claims, _db, _records) -> APIRouter:
    r = APIRouter(prefix="/rainwater", tags=["rainwater"])

    @r.get("/meta")
    async def meta(c: dict = Depends(need("view_rainwater"))):
        return {
            "roof_types": rw_cfg.supported_roof_types(),
            "defaults": rw_cfg.load_rainwater_norms()["defaults"],
            "rules_disclaimer": load_rules_config()["disclaimer"],
            "provenance_tags": list(rw_cfg.PROVENANCE_TAGS),
        }

    @r.post("/calculate")
    async def calculate(req: CalculateRequest, c: dict = Depends(need("calculate_rainwater"))):
        try:
            return S.run_calculation_and_recommendations(req)
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc

    @r.post("/assessments", status_code=201)
    async def create_assessment(req: AssessmentCreate, c: dict = Depends(need("manage_rainwater_assessments"))):
        def fn(cn):
            return S.create_assessment(cn, c, req)
        try:
            return await _db(fn)
        except Exception as exc:
            _translate_error(exc)

    @r.get("/assessments")
    async def list_assessments(limit: int = 100, c: dict = Depends(need("view_rainwater"))):
        return await _db(S.list_assessments, limit)

    @r.get("/assessments/{assessment_id}")
    async def get_assessment(assessment_id: int, c: dict = Depends(need("view_rainwater"))):
        try:
            return await _db(S.get_assessment, assessment_id)
        except S.NotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @r.get("/assessments/{assessment_id}/recommendations")
    async def get_recommendations(assessment_id: int, c: dict = Depends(need("view_rainwater"))):
        try:
            recs = await _db(S.get_recommendations_for_assessment, assessment_id)
            return {"assessment_id": assessment_id, "disclaimer": load_rules_config()["disclaimer"], "recommendations": recs}
        except S.NotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @r.post("/interventions", status_code=201)
    async def create_intervention(req: InterventionCreate, c: dict = Depends(need("manage_rainwater_interventions"))):
        try:
            return await _db(lambda cn: S.create_intervention(cn, c, req))
        except Exception as exc:
            _translate_error(exc)

    @r.get("/interventions")
    async def list_interventions(limit: int = 100, c: dict = Depends(claims)):
        _has_any_perm(c, ("view_rainwater", "view_rainwater_tasks", "manage_rainwater_interventions"))
        return await _db(S.list_interventions, limit)

    @r.get("/interventions/{intervention_id}")
    async def get_intervention(intervention_id: int, c: dict = Depends(claims)):
        _has_any_perm(c, ("view_rainwater", "view_rainwater_tasks", "manage_rainwater_interventions"))
        try:
            return await _db(S.get_intervention, intervention_id)
        except S.NotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @r.patch("/interventions/{intervention_id}")
    async def update_intervention(
        intervention_id: int,
        req: InterventionUpdate,
        c: dict = Depends(need("manage_rainwater_interventions")),
    ):
        try:
            return await _db(lambda cn: S.update_intervention(cn, c, intervention_id, req))
        except Exception as exc:
            _translate_error(exc)

    @r.post("/interventions/{intervention_id}/progress")
    async def add_progress(intervention_id: int, req: ProgressCreate, c: dict = Depends(claims)):
        _has_any_perm(c, ("log_intervention_progress", "manage_rainwater_interventions"))
        try:
            return await _db(lambda cn: S.add_progress(cn, c, intervention_id, req))
        except Exception as exc:
            _translate_error(exc)

    @r.post("/interventions/{intervention_id}/media", status_code=201)
    async def upload_media(
        intervention_id: int,
        file: UploadFile = File(...),
        caption: str | None = Form(default=None),
        c: dict = Depends(claims),
    ):
        _has_any_perm(c, ("upload_intervention_media", "manage_rainwater_interventions"))
        content = await file.read()
        try:
            return await _db(lambda cn: S.add_media(cn, c, intervention_id, content, file.content_type, caption))
        except Exception as exc:
            _translate_error(exc)

    @r.get("/interventions/{intervention_id}/media/{media_id}")
    async def download_media(intervention_id: int, media_id: int, c: dict = Depends(claims)):
        _has_any_perm(c, ("view_rainwater", "view_rainwater_tasks", "manage_rainwater_interventions"))
        try:
            path, mime = await _db(S.get_media_file, intervention_id, media_id)
            return Response(path.read_bytes(), media_type=mime)
        except S.NotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @r.post("/interventions/{intervention_id}/costs")
    async def add_cost(
        intervention_id: int,
        req: CostCreate,
        c: dict = Depends(need("manage_rainwater_interventions")),
    ):
        try:
            return await _db(lambda cn: S.add_cost(cn, c, intervention_id, req))
        except Exception as exc:
            _translate_error(exc)

    @r.post("/interventions/{intervention_id}/observations")
    async def add_observation(intervention_id: int, req: ObservationCreate, c: dict = Depends(claims)):
        _has_any_perm(c, ("log_intervention_observation", "manage_rainwater_interventions"))
        try:
            return await _db(lambda cn: S.add_observation(cn, c, intervention_id, req))
        except Exception as exc:
            _translate_error(exc)

    @r.get("/layers")
    async def layers(
        radius_km: float = 25.0,
        lat: float | None = None,
        lon: float | None = None,
        c: dict = Depends(need("view_rainwater")),
    ):
        from backend.rainwater.gis import build_layers_payload

        if (lat is None) != (lon is None):
            raise HTTPException(422, "lat and lon must both be provided together or both omitted")
        if radius_km <= 0 or radius_km > 250:
            raise HTTPException(422, "radius_km must be in (0, 250]")
        return await _db(lambda cn: build_layers_payload(cn, lat=lat, lon=lon, radius_km=radius_km))

    @r.get("/nearby-stations")
    async def nearby_stations(
        lat: float,
        lon: float,
        radius_km: float = 25.0,
        c: dict = Depends(need("view_rainwater")),
    ):
        if radius_km <= 0 or radius_km > 250:
            raise HTTPException(422, "radius_km must be in (0, 250]")
        if lat < -90 or lat > 90 or lon < -180 or lon > 180:
            raise HTTPException(422, "invalid coordinates")
        rows = await _db(S.find_nearby_stations, lat, lon, radius_km)
        return {
            "query": {"lat": lat, "lon": lon},
            "search_radius_km": radius_km,
            "count": len(rows),
            "stations": rows,
        }

    @r.post("/interventions/{intervention_id}/stations/link")
    async def link_station(
        intervention_id: int,
        station_id: str | None = None,
        radius_km: float = 25.0,
        c: dict = Depends(need("manage_rainwater_interventions")),
    ):
        if radius_km <= 0 or radius_km > 250:
            raise HTTPException(422, "radius_km must be in (0, 250]")

        def fn(cn):
            iv = S.get_intervention(cn, intervention_id)
            now = S.db.now_iso()
            linked = []
            if station_id:
                st = cn.execute("SELECT station_id, lat, lon FROM stations WHERE station_id=%s", (station_id,)).fetchone()
                if st is None:
                    raise S.NotFoundError(f"station {station_id} not found")
                dist = (
                    round(S.haversine_km(float(iv["lat"]), float(iv["lon"]), float(st[1]), float(st[2])), 3)
                    if (iv.get("lat") is not None and iv.get("lon") is not None and st[1] is not None and st[2] is not None)
                    else None
                )
                cn.execute(
                    "INSERT INTO rainwater_intervention_stations(intervention_id, station_id, distance_km, link_method, linked_at) "
                    "VALUES (%s,%s,%s,'manual',%s) ON CONFLICT(intervention_id, station_id) DO UPDATE SET distance_km=EXCLUDED.distance_km",
                    (intervention_id, station_id, dist, now),
                )
                linked.append(station_id)
            elif iv.get("lat") is not None and iv.get("lon") is not None:
                for st in S.find_nearby_stations(cn, float(iv["lat"]), float(iv["lon"]), radius_km=radius_km):
                    cn.execute(
                        "INSERT INTO rainwater_intervention_stations(intervention_id, station_id, distance_km, link_method, linked_at) "
                        "VALUES (%s,%s,%s,'auto_radius',%s) ON CONFLICT(intervention_id, station_id) DO UPDATE SET distance_km=EXCLUDED.distance_km",
                        (intervention_id, st["station_id"], st["distance_km"], now),
                    )
                    linked.append(st["station_id"])
            S.db.audit(
                cn,
                "rainwater.stations.link",
                actor=c.get("name") or c.get("username", "unknown"),
                entity="rainwater_intervention",
                entity_id=str(intervention_id),
                details={"linked": linked, "radius_km": radius_km},
            )
            return S.get_intervention(cn, intervention_id)
        try:
            return await _db(fn)
        except Exception as exc:
            _translate_error(exc)

    @r.get("/interventions/{intervention_id}/performance")
    async def intervention_performance(
        intervention_id: int,
        window_days: int = 90,
        station_id: str | None = None,
        c: dict = Depends(claims),
    ):
        from backend.rainwater.analytics import evaluate_intervention_performance

        _has_any_perm(c, ("view_rainwater_analytics", "view_rainwater", "manage_rainwater_interventions"))
        if window_days < 7 or window_days > 730:
            raise HTTPException(422, "window_days must be in [7, 730]")
        try:
            return await _db(
                lambda cn: evaluate_intervention_performance(
                    cn, intervention_id, window_days=window_days, station_id=station_id
                )
            )
        except S.NotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @r.post("/interventions/{intervention_id}/ticket", status_code=201)
    async def create_intervention_ticket(intervention_id: int, c: dict = Depends(need("create_rainwater_ticket"))):
        from backend.rainwater.governance import open_intervention_ticket

        try:
            return await _db(lambda cn: open_intervention_ticket(cn, intervention_id, c))
        except Exception as exc:
            _translate_error(exc)

    @r.get("/audit")
    async def rainwater_audit(limit: int = 200, c: dict = Depends(claims)):
        _has_any_perm(c, ("view_rainwater_analytics", "manage_rainwater_interventions", "manage_users"))
        return await _db(
            S._fetch_rows,
            "SELECT * FROM audit_log WHERE action LIKE 'rainwater.%' OR action LIKE 'ticket_%' "
            "ORDER BY id DESC LIMIT %s",
            (min(max(limit, 1), 500),),
        )

    return r
