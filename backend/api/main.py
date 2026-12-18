"""FastAPI app: ingestion paths (Â§3.1) â€” file upload, POST /ingest, WebSocket stream, replay simulator."""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pandas as pd
from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from backend import db
from backend.api.bus import bus
from backend.ingest import mapper, service
from backend.ingest.replay import ReplaySimulator

from backend.qc import pipeline as qc_pipeline

qc_pipeline.register()   # every ingested batch runs QC → discriminator → readings_clean / qc_events

app = FastAPI(title="NeerSetu")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_conn = None
_lock = asyncio.Lock()
_replays: dict[str, ReplaySimulator] = {}


def conn():
    global _conn
    if _conn is None:
        _conn = db.connect()
        db.init_db(_conn)
    return _conn


def _publish(res: service.IngestResult, source: str) -> None:
    bus.publish({"type": "ingested", "source": source, "batch_id": res.batch_id, "rows": res.n_rows,
                 "stations": res.stations})
    for ev in res.events:
        bus.publish(ev)


async def _run(fn, *a, **kw):
    async with _lock:
        return await asyncio.to_thread(fn, conn(), *a, **kw)


def _result_json(res: service.IngestResult) -> dict:
    return {"batch_id": res.batch_id, "rows": res.n_rows, "stations": res.stations, "mapping": res.report,
            "events": res.events[-500:]}


def _records(df: pd.DataFrame) -> list[dict]:
    """JSON-safe records (NaN â†’ null)."""
    return json.loads(df.to_json(orient="records", date_format="iso"))


def _overrides(mapping: str | None) -> dict | None:
    return json.loads(mapping) if mapping else None


@app.post("/upload")
async def upload(file: UploadFile = File(...), station_id: str | None = Form(None), unit: str | None = Form(None),
                 mapping: str | None = Form(None)):
    content = await file.read()
    kw: dict[str, Any] = {"unit": unit, "overrides": _overrides(mapping)}
    if station_id:
        kw["default_station"] = station_id
    try:
        res = await _run(service.ingest_bytes, content, file.filename or "upload.csv", "upload", **kw)
    except ValueError as e:
        raise HTTPException(422, str(e))
    _publish(res, "upload")
    return _result_json(res)


@app.post("/ingest")
async def ingest(payload: Any = Body(...), station_id: str | None = None, unit: str | None = None):
    kw: dict[str, Any] = {"unit": unit}
    if station_id:
        kw["default_station"] = station_id
    try:
        res = await _run(service.ingest_records, payload, "api", **kw)
    except ValueError as e:
        raise HTTPException(422, str(e))
    _publish(res, "api")
    return _result_json(res)


@app.websocket("/ws/stream")
async def ws_stream(ws: WebSocket):
    """Clients push JSON records (single record, list, or any supported shape); each message is ingested."""
    await ws.accept()
    try:
        while True:
            msg = await ws.receive_text()
            try:
                res = await _run(service.ingest_records, json.loads(msg), "ws")
                _publish(res, "ws")
                await ws.send_json({"ok": True, **_result_json(res)})
            except (ValueError, json.JSONDecodeError) as e:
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


async def _replay_task(rid: str, sim: ReplaySimulator, rep: mapper.MappingReport):
    cad = {sid: mapper.detect_cadence_s(g.timestamp) for sid, g in sim.df.groupby("station_id")}
    async for batch in sim.batches():
        def step(c, b=batch):
            bid = f"replay-{rid}"
            for sid, g in b.groupby("station_id"):
                service.store_normalized(c, g, "replay", bid, rep, cadence_s=cad.get(sid))
            c.commit()
            ev = service.run_processors(c, b)
            c.commit()
            return ev
        async with _lock:
            events = await asyncio.to_thread(step, conn())
        bus.publish({"type": "replay_progress", "replay_id": rid, "emitted": sim.emitted, "total": sim.total,
                     "sim_time": batch.timestamp.iloc[-1].isoformat()})
        for ev in events:
            bus.publish(ev)
    bus.publish({"type": "replay_done", "replay_id": rid, "emitted": sim.emitted, "total": sim.total})


@app.post("/replay")
async def replay(file: UploadFile = File(...), speed: float = Form(6 * 3600), station_id: str | None = Form(None),
                 unit: str | None = Form(None), mapping: str | None = Form(None)):
    """Replay any uploaded file at `speed` data-seconds per wall-second (default: 6 h of data per second)."""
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


@app.get("/stations")
async def stations():
    return _records(await _run(db.read_table, "stations"))


@app.get("/stations/{station_id}/readings")
async def readings(station_id: str):
    def q(c):
        raw = pd.read_sql_query("SELECT ts, value_m, source FROM readings_raw WHERE station_id=? ORDER BY ts, id",
                                c, params=(station_id,))
        clean = pd.read_sql_query("SELECT * FROM readings_clean WHERE station_id=? ORDER BY ts", c,
                                  params=(station_id,))
        return {"raw": _records(raw), "clean": _records(clean)}
    return await _run(q)


@app.get("/qc_events")
async def qc_events(station_id: str | None = None, limit: int = 500):
    def q(c):
        sql = "SELECT * FROM qc_events" + (" WHERE station_id=?" if station_id else "") + " ORDER BY id DESC LIMIT ?"
        return _records(pd.read_sql_query(sql, c, params=((station_id, limit) if station_id else (limit,))))
    return await _run(q)
