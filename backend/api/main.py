"""FastAPI app. Startup preloads every model/index (§4); all ingestion paths run the full 9-step pipeline.

Auth: POST /auth/login → JWT; send `Authorization: Bearer <token>`. Ingestion endpoints are open to the data feed
(DWLR stream) unless NEERSETU_REQUIRE_AUTH_INGEST=1.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any

import pandas as pd
from fastapi import Body, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

from backend import db
from backend.api.bus import bus
from backend.api.orchestrator import Orchestrator, Services
from backend.governance import auth, workflow as W
from backend.ingest import mapper
from backend.ingest.replay import ReplaySimulator

STATE: dict[str, Any] = {"conn": None, "services": None, "orch": None, "lock": None}
_replays: dict[str, ReplaySimulator] = {}


def preload(with_rag: bool = True, with_forecast: bool = True) -> None:
    c = db.connect()
    db.init_db(c)
    STATE["conn"] = c
    STATE["lock"] = asyncio.Lock()
    STATE["services"] = Services.load(with_rag=with_rag, with_forecast=with_forecast)
    STATE["orch"] = Orchestrator(c, STATE["services"], STATE["lock"])


@asynccontextmanager
async def lifespan(app: FastAPI):
    if STATE["orch"] is None:
        await asyncio.to_thread(preload, os.environ.get("NEERSETU_NO_RAG") != "1",
                                os.environ.get("NEERSETU_NO_FORECAST") != "1")
    yield


app = FastAPI(title="NeerSetu", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def conn():
    return STATE["conn"]


async def _db(fn, *a, **kw):
    async with STATE["lock"]:
        out = await asyncio.to_thread(fn, conn(), *a, **kw)
        conn().commit()
        return out


def _records(df: pd.DataFrame) -> list[dict]:
    return json.loads(df.to_json(orient="records", date_format="iso"))


# ------------------------------------------------------------------ auth
def claims(authorization: str | None = Header(None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    try:
        return auth.verify_token(authorization.split(" ", 1)[1])
    except auth.AuthError as e:
        raise HTTPException(401, str(e))


def need(perm: str):
    def dep(c: dict = Depends(claims)) -> dict:
        if not auth.can(c["role"], perm):
            raise HTTPException(403, f"role {c['role']} lacks '{perm}'")
        return c
    return dep


def ingest_guard(authorization: str | None = Header(None)) -> None:
    if os.environ.get("NEERSETU_REQUIRE_AUTH_INGEST") == "1":
        c = claims(authorization)
        if not auth.can(c["role"], "run_pipeline"):
            raise HTTPException(403, "ingest requires run_pipeline")


@app.post("/auth/login")
async def login(body: dict = Body(...)):
    try:
        tok = await _db(auth.login, body["username"], body["password"])
    except (auth.AuthError, KeyError):
        raise HTTPException(401, "invalid credentials")
    c = auth.verify_token(tok)
    return {"token": tok, "role": c["role"], "username": c["name"], "permissions": sorted(auth.PERMISSIONS[c["role"]])}


@app.post("/auth/users")
async def create_user(body: dict = Body(...), c: dict = Depends(need("manage_users"))):
    try:
        uid = await _db(auth.create_user, body["username"], body["role"], body["password"])
    except (ValueError, KeyError) as e:
        raise HTTPException(422, str(e))
    return {"id": uid}


@app.get("/auth/me")
async def me(c: dict = Depends(claims)):
    return {**c, "permissions": sorted(auth.PERMISSIONS[c["role"]])}


# ------------------------------------------------------------------ ingestion → full pipeline
async def _publish(ev: dict) -> None:
    bus.publish(ev)


def _overrides(mapping: str | None) -> dict | None:
    return json.loads(mapping) if mapping else None


@app.post("/upload", dependencies=[Depends(ingest_guard)])
async def upload(file: UploadFile = File(...), station_id: str | None = Form(None), unit: str | None = Form(None),
                 mapping: str | None = Form(None), lang: str = Form("en")):
    content = await file.read()
    try:
        return await STATE["orch"].run_bytes(content, file.filename or "upload.csv", _publish, default_station=station_id,
                                             unit=unit, overrides=_overrides(mapping), lang=lang)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(422, str(e))


@app.post("/ingest", dependencies=[Depends(ingest_guard)])
async def ingest(payload: Any = Body(...), station_id: str | None = None, unit: str | None = None, lang: str = "en"):
    try:
        return await STATE["orch"].run_records(payload, _publish, default_station=station_id, unit=unit, lang=lang)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(422, str(e))


@app.websocket("/ws/stream")
async def ws_stream(ws: WebSocket):
    """Clients push JSON records; each message runs the pipeline (RAG only when the risk state changes)."""
    await ws.accept()
    try:
        while True:
            msg = await ws.receive_text()
            try:
                r = await STATE["orch"].run_records(json.loads(msg), _publish, source="ws")
                await ws.send_json({"ok": True, "run_id": r["run_id"], "rows": r["rows"], "total_s": r["total_s"],
                                    "alerts": len(r["alerts"])})
            except (ValueError, RuntimeError, json.JSONDecodeError) as e:
                await ws.send_json({"ok": False, "error": str(e)})
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/events")
async def ws_events(ws: WebSocket):
    await ws.accept()
    q = bus.subscribe()
    try:
        while True:
            await ws.send_json(await q.get())
    except WebSocketDisconnect:
        pass
    finally:
        bus.unsubscribe(q)


async def _replay_task(rid: str, sim: ReplaySimulator, rep):
    async for batch in sim.batches():
        try:
            await STATE["orch"].run_normalized(batch, rep, _publish, source=f"replay-{rid}")
        except Exception as e:  # noqa: BLE001
            bus.publish({"type": "replay_error", "replay_id": rid, "error": str(e)})
        bus.publish({"type": "replay_progress", "replay_id": rid, "emitted": sim.emitted, "total": sim.total,
                     "sim_time": batch.timestamp.iloc[-1].isoformat()})
    bus.publish({"type": "replay_done", "replay_id": rid, "emitted": sim.emitted, "total": sim.total})


@app.post("/replay", dependencies=[Depends(ingest_guard)])
async def replay(file: UploadFile = File(...), speed: float = Form(6 * 3600), station_id: str | None = Form(None),
                 unit: str | None = Form(None), mapping: str | None = Form(None)):
    """Replay any uploaded file at `speed` data-seconds per wall-second (default 6 h of data per second)."""
    content = await file.read()
    try:
        df = mapper.read_any(content, file.filename or "replay.csv")
        stem = (file.filename or "station_0").rsplit(".", 1)[0]
        norm, rep = mapper.normalize(df, default_station=station_id or stem, overrides=_overrides(mapping),
                                     unit_override=unit)
        sim = ReplaySimulator(norm, speed=speed)
    except ValueError as e:
        raise HTTPException(422, str(e))
    rid = uuid.uuid4().hex[:12]
    _replays[rid] = sim
    asyncio.create_task(_replay_task(rid, sim, rep))
    return {"replay_id": rid, "rows": sim.total, "speed": speed, "mapping": rep.to_dict()}


@app.get("/replay/{rid}")
async def replay_status(rid: str):
    sim = _replays.get(rid)
    if not sim:
        raise HTTPException(404, "unknown replay")
    return {"replay_id": rid, "emitted": sim.emitted, "total": sim.total, "speed": sim.speed}


@app.delete("/replay/{rid}")
async def replay_stop(rid: str):
    sim = _replays.get(rid)
    if not sim:
        raise HTTPException(404, "unknown replay")
    sim.stop()
    return {"stopped": rid}


# ------------------------------------------------------------------ read APIs (role-gated)
@app.get("/health")
async def health():
    s = STATE["services"]
    return {"ok": STATE["orch"] is not None, "load_times": s.load_times if s else {}, "errors": s.errors if s else {},
            "best_models": s.best_models if s else {}}


@app.get("/map")
async def map_layer(c: dict = Depends(need("view_map"))):
    """Stations with latest risk (from open alerts), stage proxy and coordinates for the GIS map."""
    def q(cn):
        st = pd.read_sql_query("SELECT station_id, name, lat, lon, district, state FROM stations", cn)
        al = pd.read_sql_query("SELECT station_id, alert_type, severity FROM alerts WHERE status='OPEN'", cn)
        rank = {"Watch": 1, "Warning": 2, "Critical": 3}
        sev = al.assign(r=al.severity.map(rank)).groupby("station_id").r.max()
        st["risk"] = st.station_id.map(lambda s: {0: "Low", 1: "Moderate", 2: "High", 3: "Critical"}[int(sev.get(s, 0))])
        st["open_alerts"] = st.station_id.map(al.groupby("station_id").size()).fillna(0).astype(int)
        rain = pd.read_sql_query("SELECT station_id, SUM(rainfall_mm) AS rain_30d FROM readings_raw WHERE ts >= "
                                 "(SELECT datetime(MAX(ts), '-30 days') FROM readings_raw) GROUP BY station_id", cn)
        return st.merge(rain, on="station_id", how="left")
    return _records(await _db(q))


@app.get("/stations")
async def stations(c: dict = Depends(need("view_map"))):
    return _records(await _db(db.read_table, "stations"))


@app.get("/stations/{station_id}/series")
async def series(station_id: str, c: dict = Depends(need("view_map"))):
    """Trend view: raw vs clean, QC labels, rainfall, latest forecast band."""
    def q(cn):
        clean = pd.read_sql_query("SELECT ts, value_raw_m, value_clean_m, label, provisional, confidence "
                                  "FROM readings_clean WHERE station_id=? ORDER BY ts", cn, params=(station_id,))
        rain = pd.read_sql_query("SELECT ts, rainfall_mm FROM readings_raw WHERE station_id=? AND rainfall_mm IS NOT NULL "
                                 "ORDER BY ts", cn, params=(station_id,)).drop_duplicates("ts")
        fc = pd.read_sql_query("SELECT * FROM forecasts WHERE station_id=? ORDER BY id DESC LIMIT 3", cn,
                               params=(station_id,))
        return {"clean": _records(clean), "rain": _records(rain), "forecast": _records(fc)}
    return await _db(q)


@app.get("/stations/{station_id}/qc_events")
async def station_qc(station_id: str, limit: int = 500, c: dict = Depends(need("view_qc"))):
    return _records(await _db(lambda cn: pd.read_sql_query(
        "SELECT * FROM qc_events WHERE station_id=? ORDER BY id DESC LIMIT ?", cn, params=(station_id, limit))))


@app.get("/alerts")
async def alerts(status: str | None = None, lang: str = "en", c: dict = Depends(need("view_alerts"))):
    from backend.i18n.translate import Translator

    def q(cn):
        sql = "SELECT * FROM alerts" + (" WHERE status=?" if status else "") + " ORDER BY id DESC LIMIT 500"
        df = pd.read_sql_query(sql, cn, params=(status,) if status else ())
        tr = Translator(cn)
        texts = []
        for m in df["message"]:
            try:
                j = json.loads(m)
                texts.append(tr.render_alert(j["template"], j["params"], lang)["text"])
            except Exception:  # noqa: BLE001
                texts.append(m)
        df["text"] = texts
        return df
    return _records(await _db(q))


@app.get("/alerts/counts")
async def alert_counts(c: dict = Depends(need("view_alert_counts"))):
    return _records(await _db(lambda cn: pd.read_sql_query(
        "SELECT a.alert_type, a.severity, a.status, COUNT(*) n, s.district FROM alerts a LEFT JOIN stations s "
        "ON s.station_id=a.station_id GROUP BY 1,2,3,5", cn)))


@app.get("/forecasts/{station_id}")
async def forecasts(station_id: str, c: dict = Depends(need("view_forecasts"))):
    return _records(await _db(lambda cn: pd.read_sql_query(
        "SELECT * FROM forecasts WHERE station_id=? ORDER BY id DESC LIMIT 30", cn, params=(station_id,))))


@app.get("/metrics")
async def metrics(c: dict = Depends(need("view_metrics"))):
    from backend import config
    out = {}
    for name in ("qc_report", "forecast_report", "forecast_backtest", "eval_summary"):
        p = config.ROOT / "eval" / f"{name}.json"
        if p.exists():
            out[name] = json.loads(p.read_text())
    return out


@app.get("/norms")
async def norms():
    from backend.analytics.recharge import load_norms
    n = load_norms()
    return {"verified": bool(n.get("_verified")), "notice": n.get("_comment"), "norms": n}


# ------------------------------------------------------------------ governance
def _wf(fn):
    async def run(*a):
        try:
            return await _db(fn, *a)
        except auth.AuthError as e:
            raise HTTPException(403, str(e))
        except W.WorkflowError as e:
            raise HTTPException(409, str(e))
    return run


@app.get("/tickets")
async def tickets(c: dict = Depends(claims)):
    def q(cn):
        sql = ("SELECT t.*, a.station_id, a.alert_type, a.severity FROM tickets t LEFT JOIN alerts a ON a.id=t.alert_id")
        if auth.can(c["role"], "view_tickets"):
            df = pd.read_sql_query(sql + " ORDER BY t.id DESC", cn)
        elif auth.can(c["role"], "view_own_tickets"):
            df = pd.read_sql_query(sql + " WHERE t.assignee_id=? ORDER BY t.id DESC", cn, params=(int(c["sub"]),))
        elif auth.can(c["role"], "view_outcomes"):
            df = pd.read_sql_query(sql + " WHERE t.state='OUTCOME' ORDER BY t.id DESC", cn)
        else:
            raise auth.AuthError("no ticket access")
        df["notes"] = df["notes"].map(lambda n: json.loads(n) if n else {})
        return df
    try:
        return _records(await _db(q))
    except auth.AuthError as e:
        raise HTTPException(403, str(e))


@app.get("/users/officers")
async def officers(c: dict = Depends(need("assign_ticket"))):
    return _records(await _db(lambda cn: pd.read_sql_query(
        "SELECT id, username FROM users WHERE role='FIELD_OFFICER'", cn)))


@app.post("/tickets/{tid}/decision_support")
async def t_decision(tid: int, body: dict = Body(default={}), c: dict = Depends(claims)):
    def fn(cn):
        recs = body.get("recommendations")
        if recs is None:
            t = W._ticket(cn, tid)
            recs = t["notes"].get("suggested_recommendations") or [{"text": "No grounded recommendation found.",
                                                                     "citations": []}]
        return W.decision_support(cn, tid, c, recs, body.get("language", "en"))
    return await _wf(fn)()


@app.post("/tickets/{tid}/assign")
async def t_assign(tid: int, body: dict = Body(...), c: dict = Depends(claims)):
    return await _wf(lambda cn: W.assign(cn, tid, c, int(body["officer_id"]), body.get("intervention", "")))()


@app.post("/tickets/{tid}/report")
async def t_report(tid: int, body: dict = Body(...), c: dict = Depends(claims)):
    return await _wf(lambda cn: W.submit_report(cn, tid, c, float(body["lat"]), float(body["lon"]),
                                                body.get("ts") or pd.Timestamp.now(tz="UTC").isoformat(),
                                                body.get("notes", ""), body.get("photo_path")))()


@app.post("/tickets/{tid}/close")
async def t_close(tid: int, c: dict = Depends(claims)):
    return await _wf(lambda cn: W.close(cn, tid, c))()


@app.get("/tickets/{tid}/outcome")
async def t_outcome(tid: int, c: dict = Depends(need("view_tickets"))):
    return await _wf(lambda cn: W.evaluate_outcome(cn, tid))()


@app.get("/audit")
async def audit_log(limit: int = 200, c: dict = Depends(need("manage_users"))):
    return _records(await _db(lambda cn: pd.read_sql_query("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", cn,
                                                           params=(limit,))))


# ------------------------------------------------------------------ translation + exports
@app.post("/translate")
async def translate(body: dict = Body(...), c: dict = Depends(claims)):
    from backend.i18n.translate import Translator
    return await _db(lambda cn: Translator(cn).translate(body["text"], body.get("lang", "mr")))


@app.get("/export/{station_id}.csv")
async def export_csv(station_id: str, c: dict = Depends(need("export_csv"))):
    from backend.export.reports import station_csv
    data = await _db(station_csv, station_id)
    return Response(data, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{station_id}.csv"'})


@app.get("/export/{station_id}.pdf")
async def export_pdf(station_id: str, c: dict = Depends(need("export_pdf"))):
    from backend.export.reports import station_pdf
    data = await _db(station_pdf, station_id)
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{station_id}_brief.pdf"'})
