"""FastAPI app. Startup preloads every model/index (§4); all ingestion paths run the full 9-step pipeline.

Auth: POST /auth/login → JWT; send `Authorization: Bearer <token>`. Ingestion endpoints are open to the data feed
(DWLR stream) unless NEERSETU_REQUIRE_AUTH_INGEST=1.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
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


@app.middleware("http")
async def json_errors(request, call_next):
    """Unhandled errors (e.g. a remote-DB timeout) become JSON inside the CORS layer, so the browser sees the
    status instead of an opaque 'Failed to fetch'. Only the exception class is returned (no DSN/SQL)."""
    import logging

    from fastapi.responses import JSONResponse
    try:
        return await call_next(request)
    except Exception as e:  # noqa: BLE001
        logging.getLogger("neersetu.api").exception("unhandled error on %s %s", request.method, request.url.path)
        db_err = type(e).__module__.startswith("psycopg")
        return JSONResponse({"detail": f"{'database' if db_err else 'server'} error: {type(e).__name__}"},
                            status_code=503 if db_err else 500)


app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def conn():
    return STATE["conn"]


async def _db(fn, *a, **kw):
    import psycopg

    def run():
        cn = conn()
        try:
            out = fn(cn, *a, **kw)
            cn.commit()
            return out
        except (psycopg.OperationalError, psycopg.InterfaceError):
            cn.reconnect()
            out = fn(cn, *a, **kw)
            cn.commit()
            return out
        except Exception:
            try:
                cn.rollback()
            except Exception:
                pass
            raise

    async with STATE["lock"]:
        return await asyncio.to_thread(run)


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
    except ValueError:                      # undecodable header/body (base64/JSON/UTF-8): not a server error
        raise HTTPException(401, "malformed token")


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
    if ev.get("type") == "pipeline_step":
        lr = STATE.get("last_run")
        if not lr or lr.get("run_id") != ev["run_id"]:
            lr = STATE["last_run"] = {"run_id": ev["run_id"], "steps": {}, "done": False}
        lr["steps"][str(ev["step"])] = ev
    elif ev.get("type") == "pipeline_done" and STATE.get("last_run", {}) and STATE["last_run"]["run_id"] == ev["run_id"]:
        STATE["last_run"].update({"done": True, "total_s": ev["total_s"], "stations_count":
                                  ev.get("stations_count", len(ev.get("stations", [])))})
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
        if rep.resolution == "seasonal":
            raise ValueError("seasonal (year + season) data has no observation timestamps to replay; use /upload")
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
    """Every station with its risk class and coordinates. Risk comes from the stored analytics (§3.3) when
    available, else from open alerts. Stations without coordinates are returned with lat/lon = null and
    has_coords = false; the client lists them instead of placing markers (coordinates are never generated)."""
    def q(cn):
        st = pd.read_sql_query("SELECT s.station_id, s.name, s.lat, s.lon, s.district, s.state, s.resolution, "
                               "a.risk AS risk_analytics, a.risk_score FROM stations s "
                               "LEFT JOIN station_analytics a ON a.station_id=s.station_id", cn)
        al = pd.read_sql_query("SELECT station_id, alert_type, severity FROM alerts WHERE status='OPEN'", cn)
        rank = {"Watch": 1, "Warning": 2, "Critical": 3}
        sev = al.assign(r=al.severity.map(rank)).groupby("station_id").r.max()
        by_alert = st.station_id.map(lambda s: {0: "Low", 1: "Moderate", 2: "High", 3: "Critical"}[int(sev.get(s, 0))])
        st["risk"] = st["risk_analytics"].fillna(by_alert)
        st["risk_source"] = st["risk_analytics"].notna().map({True: "analytics", False: "open_alerts"})
        st["open_alerts"] = st.station_id.map(al.groupby("station_id").size()).fillna(0).astype(int)
        st["has_coords"] = st.lat.notna() & st.lon.notna() & st.lat.between(-90, 90) & st.lon.between(-180, 180)
        qf = pd.read_sql_query("SELECT station_id, COUNT(*) n FROM qc_events WHERE label NOT IN "
                               "('NORMAL','TRUE_DEPLETION','STATUS_MISSING','GAP') GROUP BY station_id", cn)
        st["qc_flags"] = st.station_id.map(qf.set_index("station_id").n).fillna(0).astype(int)  # sensor/QC faults
        mx_ts = cn.execute("SELECT MAX(ts) FROM readings_raw WHERE rainfall_mm IS NOT NULL").fetchone()[0]
        if mx_ts:
            cutoff = (pd.Timestamp(mx_ts, tz="UTC") if pd.Timestamp(mx_ts).tzinfo is None else pd.Timestamp(mx_ts)) - pd.Timedelta(days=30)
            rain = pd.read_sql_query(
                "SELECT station_id, SUM(rainfall_mm) AS rain_30d FROM readings_raw "
                "WHERE rainfall_mm IS NOT NULL AND ts >= %s GROUP BY station_id",
                cn, params=(cutoff.isoformat(),),
            )
        else:
            rain = pd.DataFrame(columns=["station_id", "rain_30d"])
        return st.drop(columns="risk_analytics").merge(rain, on="station_id", how="left")
    return _records(await _db(q))


@app.get("/summary")
async def summary(c: dict = Depends(need("view_map"))):
    """Dataset-level counts for dashboard headers and empty states."""
    def q(cn):
        one = lambda sql: cn.execute(sql).fetchone()[0]  # noqa: E731
        risk = pd.read_sql_query("SELECT COALESCE(risk,'(not analysed)') AS risk, COUNT(*) n FROM stations s LEFT JOIN "
                                 "station_analytics a ON a.station_id=s.station_id GROUP BY 1", cn)
        res = pd.read_sql_query("SELECT resolution, COUNT(*) n FROM stations GROUP BY 1", cn)
        def opt_count(tbl: str) -> int:
            if cn.execute("SELECT to_regclass(%s)", (tbl,)).fetchone()[0] is None:
                return 0
            return one(f"SELECT COUNT(*) FROM {tbl}")

        return {"stations": one("SELECT COUNT(*) FROM stations"),
                "stations_with_coords": one("SELECT COUNT(*) FROM stations WHERE lat IS NOT NULL AND lon IS NOT NULL"),
                "by_resolution": dict(zip(res.resolution, res.n.astype(int))),
                "risk": dict(zip(risk.risk, risk.n.astype(int))),
                "readings_timestamp": one("SELECT COUNT(*) FROM readings_raw"),
                "readings_seasonal": one("SELECT COUNT(*) FROM readings_seasonal_raw"),
                "open_alerts": one("SELECT COUNT(*) FROM alerts WHERE status='OPEN'"),
                "qc_events": one("SELECT COUNT(*) FROM qc_events"),
                "datasets": {
                    "atal_seasonal_levels": opt_count("atal_seasonal_levels"),
                    "vidarbha_stations": opt_count("vidarbha_stations"),
                    # 6-hourly Vidarbha readings live in readings_raw (duplicate table removed in alembic 0005)
                    "vidarbha_groundwater_6hourly": one("SELECT COUNT(*) FROM readings_raw WHERE source='vidarbha_csv'"),
                },
                "last_run": STATE.get("last_run")}
    return await _db(q)


@app.get("/pipeline/last")
async def pipeline_last():
    """Step events (real elapsed/duration per stage) of the most recent pipeline run, for late-joining clients."""
    return STATE.get("last_run") or {}


@app.get("/stations")
async def stations(c: dict = Depends(need("view_map"))):
    return _records(await _db(db.read_table, "stations"))


@app.get("/stations/{station_id}/series")
async def series(station_id: str, c: dict = Depends(need("view_map"))):
    """Trend view: raw vs clean, QC labels, rainfall, latest forecast band. Seasonal stations return their
    year/season readings with nominal periods (resolution='seasonal'); nothing is interpolated."""
    def q(cn):
        r = cn.execute("SELECT resolution FROM stations WHERE station_id=?", (station_id,)).fetchone()
        if r is None:
            raise HTTPException(404, f"unknown station {station_id}")
        if r[0] == "seasonal":
            s = pd.read_sql_query("SELECT c.year, c.season, c.period_start, c.period_end, c.value_raw_m, "
                                  "c.value_clean_m, c.quality_flag, r.status_original, c.label, c.usable, c.reason "
                                  "FROM readings_seasonal_clean c LEFT JOIN readings_seasonal_raw r ON r.id=c.raw_id "
                                  "WHERE c.station_id=? ORDER BY c.period_start", cn, params=(station_id,))
            fc = pd.read_sql_query("SELECT * FROM forecasts WHERE station_id=? AND issued_at=(SELECT MAX(issued_at) "
                                   "FROM forecasts WHERE station_id=?)", cn, params=(station_id, station_id))
            return {"resolution": "seasonal", "seasonal": _records(s), "forecast": _records(fc), "clean": [],
                    "rain": []}
        clean =pd.read_sql_query("SELECT ts, value_raw_m, value_clean_m, label, provisional, confidence "
                                  "FROM readings_clean WHERE station_id=? ORDER BY ts", cn, params=(station_id,))
        rain = pd.read_sql_query("SELECT ts, rainfall_mm FROM readings_raw WHERE station_id=? AND rainfall_mm IS NOT NULL "
                                 "ORDER BY ts", cn, params=(station_id,)).drop_duplicates("ts")
        fc = pd.read_sql_query("SELECT * FROM forecasts WHERE station_id=? ORDER BY id DESC LIMIT 3", cn,
                               params=(station_id,))
        return {"resolution": "timestamp", "clean": _records(clean), "rain": _records(rain), "forecast": _records(fc)}
    return await _db(q)


@app.get("/stations/{station_id}/analytics")
async def station_analytics(station_id: str, c: dict = Depends(need("view_map"))):
    """Stored §3.3 analytics (risk with reasons, slopes, recharge per year, forecasts with intervals)."""
    def q(cn):
        st = cn.execute("SELECT station_id, name, lat, lon, district, state, resolution, meta FROM stations "
                        "WHERE station_id=?", (station_id,)).fetchone()
        if st is None:
            raise HTTPException(404, f"unknown station {station_id}")
        a = cn.execute("SELECT payload, computed_at FROM station_analytics WHERE station_id=?", (station_id,)).fetchone()
        st = dict(st)
        st["meta"] = json.loads(st["meta"]) if st.get("meta") else {}
        if a is None:
            return {"station": st, "analytics": None,
                    "why_empty": "no analytics yet: needs ≥30 QC-valid days (DWLR) or a processed seasonal file"}
        return {"station": st, "analytics": json.loads(a[0]), "computed_at": a[1]}
    return await _db(q)


@app.get("/stations/{station_id}/qc_events")
async def station_qc(station_id: str, limit: int = 500, c: dict = Depends(need("view_qc"))):
    return _records(await _db(lambda cn: pd.read_sql_query(
        "SELECT * FROM qc_events WHERE station_id=? ORDER BY id DESC LIMIT ?", cn, params=(station_id, limit))))


@app.get("/qc/summary")
async def qc_summary(c: dict = Depends(need("view_map"))):
    """Global SQL-aggregated QC summary keeping 6-hourly DWLR and seasonal evaluations distinct."""
    def q(cn):
        dwlr_rows = cn.execute("SELECT label, COUNT(*) FROM readings_clean GROUP BY label").fetchall()
        dwlr_labels = {r[0]: int(r[1]) for r in dwlr_rows}
        dwlr_total = sum(dwlr_labels.values())
        dwlr_usable = dwlr_labels.get("NORMAL", 0) + dwlr_labels.get("TRUE_DEPLETION", 0)
        dwlr_flagged = dwlr_total - dwlr_labels.get("NORMAL", 0)

        seas_rows = cn.execute("SELECT label, usable, COUNT(*) FROM readings_seasonal_clean GROUP BY label, usable").fetchall()
        seas_labels: dict[str, int] = {}
        seas_usable = 0
        for lbl, usable, cnt in seas_rows:
            n = int(cnt)
            seas_labels[lbl] = seas_labels.get(lbl, 0) + n
            if usable:
                seas_usable += n
        seas_total = sum(seas_labels.values())
        seas_flagged = seas_total - seas_usable

        affected_dwlr = int(cn.execute(
            "SELECT COUNT(DISTINCT station_id) FROM readings_clean WHERE label NOT IN ('NORMAL')"
        ).fetchone()[0])
        affected_seas = int(cn.execute(
            "SELECT COUNT(DISTINCT station_id) FROM readings_seasonal_clean WHERE usable=FALSE"
        ).fetchone()[0])
        affected_total = int(cn.execute(
            "SELECT COUNT(DISTINCT station_id) FROM qc_events WHERE label NOT IN ('NORMAL')"
        ).fetchone()[0])

        latest = pd.read_sql_query(
            "SELECT id, station_id, ts, layer, label, provisional, confidence, why "
            "FROM qc_events ORDER BY id DESC LIMIT 25",
            cn,
        )
        return {
            "total_evaluated": dwlr_total + seas_total,
            "total_usable": dwlr_usable + seas_usable,
            "total_flagged": dwlr_flagged + seas_flagged,
            "affected_stations": affected_total,
            "sensor_spike_count": dwlr_labels.get("SENSOR_SPIKE", 0),
            "sensor_drift_count": dwlr_labels.get("SENSOR_DRIFT", 0),
            "flatline_count": dwlr_labels.get("SENSOR_FLATLINE", 0),
            "missing_gap_count": dwlr_labels.get("GAP", 0) + seas_labels.get("STATUS_MISSING", 0),
            "true_depletion_count": dwlr_labels.get("TRUE_DEPLETION", 0),
            "dwlr": {
                "evaluated": dwlr_total,
                "usable": dwlr_usable,
                "flagged": dwlr_flagged,
                "affected_stations": affected_dwlr,
                "labels": dwlr_labels,
            },
            "seasonal": {
                "evaluated": seas_total,
                "usable": seas_usable,
                "flagged": seas_flagged,
                "affected_stations": affected_seas,
                "labels": seas_labels,
            },
            "latest_events": _records(latest),
        }
    return await _db(q)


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


@app.get("/forecasts/{station_id}/compare")
async def forecasts_compare(station_id: str, c: dict = Depends(need("view_map"))):
    """Multi-horizon GWL (6 trained models) + stage-proxy (3 trained models) + real-history benchmark + anomaly summary."""
    from backend.alerts.engine import validated_daily
    from backend.api.orchestrator import json_safe

    fc = STATE["services"].forecaster if STATE.get("services") else None

    def load_data(cn):
        st = cn.execute("SELECT station_id, resolution, level_kind FROM stations WHERE station_id=%s", (station_id,)).fetchone()
        if st is None:
            raise HTTPException(404, f"unknown station {station_id}")
        clean = pd.read_sql_query(
            "SELECT ts, value_raw_m, value_clean_m, label, provisional FROM readings_clean WHERE station_id=%s ORDER BY ts",
            cn, params=(station_id,),
        )
        rain = pd.read_sql_query(
            "SELECT ts, rainfall_mm FROM readings_raw WHERE station_id=%s AND rainfall_mm IS NOT NULL",
            cn, params=(station_id,),
        )
        qc_counts = pd.read_sql_query(
            "SELECT label, COUNT(*) AS n FROM readings_clean WHERE station_id=%s GROUP BY label",
            cn, params=(station_id,),
        )
        alerts_df = pd.read_sql_query(
            "SELECT id, ts, alert_type, severity, status FROM alerts WHERE station_id=%s ORDER BY id DESC LIMIT 10",
            cn, params=(station_id,),
        )
        an_row = cn.execute("SELECT payload FROM station_analytics WHERE station_id=%s", (station_id,)).fetchone()
        return dict(st), clean, rain, qc_counts, alerts_df, (json.loads(an_row[0]) if an_row else {})

    st, clean, rain, qc_counts, alerts_df, an_payload = await _db(load_data)
    anomalies = {
        "qc_label_counts": {r["label"]: int(r["n"]) for _, r in qc_counts.iterrows()},
        "recent_alerts": _records(alerts_df),
    }
    if st["resolution"] == "seasonal":
        return json_safe({
            "available": False,
            "resolution": "seasonal",
            "reason": "Seasonal stations use annual/seasonal forecasts; 7d/1m/6m daily models apply to 6-hourly/daily DWLR stations.",
            "anomalies": anomalies,
        })
    if fc is None:
        return json_safe({"available": False, "reason": "Forecast models not loaded on server.", "anomalies": anomalies})

    daily = validated_daily(clean, st.get("level_kind") or "depth")
    if len(daily) < 30:
        return json_safe({
            "available": False,
            "resolution": "timestamp",
            "reason": f"Needs >= 30 QC-validated days for 7d/1m/6m forecasting (have {len(daily)}).",
            "anomalies": anomalies,
        })

    def compute():
        full = pd.date_range(daily.index.min(), daily.index.max(), freq="D")
        if len(rain):
            r_ts = rain.assign(ts=pd.to_datetime(rain["ts"], utc=True, format="ISO8601"))
            rain_d = r_ts.set_index("ts")["rainfall_mm"].resample("1D").sum(min_count=1).reindex(full).to_numpy()
        else:
            rain_d = float("nan")
        panel = pd.DataFrame({"station_id": station_id, "date": full, "depth": daily["depth"].reindex(full).to_numpy(), "rainfall_mm": rain_d})
        gwl = fc.predict_all(panel, station_id)
        stage_now = an_payload.get("stage_pct_proxy")
        stage = fc.predict_stage(panel, station_id, stage_now)
        benchmark = fc.benchmark_station(panel, station_id)
        return {
            "available": True,
            "resolution": "timestamp",
            "best_models": STATE["services"].best_models,
            "gwl": gwl,
            "stage": stage,
            "benchmark": benchmark,
            "anomalies": anomalies,
            "model_training_note": "GWL models (6) and stage-proxy models (3) were pre-trained on synthetic DWLR series; benchmark metrics above are evaluated on this station's real QC-validated history.",
        }

    return json_safe(await asyncio.to_thread(compute))


@app.get("/metrics")
async def metrics(c: dict = Depends(need("view_metrics"))):
    from backend import config
    out = {}
    for name in ("qc_report", "forecast_report", "forecast_backtest", "eval_summary", "seasonal_forecast_report"):
        p = config.ROOT / "eval" / f"{name}.json"
        if p.exists():
            out[name] = json.loads(p.read_text())
    return out


@app.get("/norms")
async def norms():
    from backend.analytics.recharge import load_norms
    n = load_norms()
    return {"verified": bool(n.get("_verified")), "notice": n.get("_comment"), "norms": n}


@app.get("/analytics/summary")
async def analytics_summary(c: dict = Depends(need("view_map"))):
    """Aggregated recharge/recovery & trend indicators from persisted station_analytics (no fabricated values)."""
    from statistics import median
    from backend.analytics.recharge import load_norms

    def q(cn):
        risk_rows = cn.execute(
            "SELECT resolution, COALESCE(risk, 'Insufficient data'), COUNT(*) "
            "FROM station_analytics GROUP BY 1, 2"
        ).fetchall()
        by_res_risk: dict[str, dict[str, int]] = {}
        total_risk: dict[str, int] = {}
        for res, rk, cnt in risk_rows:
            n = int(cnt)
            by_res_risk.setdefault(res, {})[rk] = n
            total_risk[rk] = total_risk.get(rk, 0) + n

        has_rain = bool(cn.execute("SELECT EXISTS(SELECT 1 FROM readings_raw WHERE rainfall_mm IS NOT NULL)").fetchone()[0])
        rows = cn.execute("SELECT station_id, resolution, risk, payload FROM station_analytics").fetchall()

        dwlr_slopes: list[float] = []
        seas_pre_slopes: list[float] = []
        seas_post_slopes: list[float] = []
        rises: list[float] = []
        trend_counts = {"falling": 0, "rising": 0, "steady": 0, "insufficient": 0}
        recovery_counts = {"recovered": 0, "no_recovery": 0, "no_paired_year": 0}
        deepening: list[dict] = []

        for sid, res, risk, raw_p in rows:
            try:
                p = json.loads(raw_p) if raw_p else {}
            except Exception:
                continue
            if res == "seasonal":
                ts = p.get("trend_season") or "pre"
                sl_obj = (p.get("slopes") or {}).get(ts) or {}
                s_val = sl_obj.get("slope_m_per_yr")
                if (p.get("slopes") or {}).get("pre", {}).get("slope_m_per_yr") is not None:
                    seas_pre_slopes.append(float(p["slopes"]["pre"]["slope_m_per_yr"]))
                if (p.get("slopes") or {}).get("post", {}).get("slope_m_per_yr") is not None:
                    seas_post_slopes.append(float(p["slopes"]["post"]["slope_m_per_yr"]))
                rec = p.get("recharge") or []
                if rec and rec[-1].get("rise_m") is not None:
                    last_rise = float(rec[-1]["rise_m"])
                    rises.append(last_rise)
                    if last_rise > 0:
                        recovery_counts["recovered"] += 1
                    else:
                        recovery_counts["no_recovery"] += 1
                else:
                    recovery_counts["no_paired_year"] += 1
            else:
                s_val = p.get("trend_m_per_year")
                if s_val is not None:
                    dwlr_slopes.append(float(s_val))

            if s_val is None or s_val != s_val:
                trend_counts["insufficient"] += 1
            else:
                sv = float(s_val)
                if sv > 0.05:
                    trend_counts["falling"] += 1
                elif sv < -0.05:
                    trend_counts["rising"] += 1
                else:
                    trend_counts["steady"] += 1
                deepening.append({"station_id": sid, "resolution": res, "risk": risk or "Insufficient data", "slope_m_per_yr": round(sv, 3)})

        deepening.sort(key=lambda x: -x["slope_m_per_yr"])
        n = load_norms()
        return {
            "stations_analyzed": len(rows),
            "risk_distribution": total_risk,
            "risk_by_resolution": by_res_risk,
            "trends": {
                **trend_counts,
                "dwlr_median_slope_m_per_yr": round(median(dwlr_slopes), 3) if dwlr_slopes else None,
                "seasonal_pre_median_slope_m_per_yr": round(median(seas_pre_slopes), 3) if seas_pre_slopes else None,
                "seasonal_post_median_slope_m_per_yr": round(median(seas_post_slopes), 3) if seas_post_slopes else None,
            },
            "seasonal_recovery": {
                **recovery_counts,
                "median_latest_rise_m": round(median(rises), 2) if rises else None,
                "mean_latest_rise_m": round(sum(rises) / len(rises), 2) if rises else None,
                "note": "Observed pre-to-post monsoon water-level rise (m), NOT measured recharge volume.",
            },
            "top_deepening": deepening[:15],
            "availability": {
                "has_rainfall": has_rain,
                "rainfall_reason": None if has_rain else "Data unavailable — zero rainfall observations exist in the database.",
                "has_extraction": False,
                "extraction_reason": "Data unavailable — extraction volumes and annual extractable groundwater resources are missing.",
                "has_aquifer_classification": False,
                "aquifer_reason": "Data unavailable — no per-station aquifer lithology/classification exists in the database.",
                "norms_verified": bool(n.get("_verified")),
                "norms_reason": None if n.get("_verified") else "Specific-yield (Sy) and infiltration factor (RIF) values in norms.json are unverified placeholders (GEC-2015 PDF unavailable).",
            },
        }
    return await _db(q)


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


@app.post("/tickets/{tid}/photo")
async def t_photo(tid: int, file: UploadFile = File(...), c: dict = Depends(claims)):
    auth.require(c, "submit_report")
    def check(cn):
        t = W._ticket(cn, tid)
        W._expect(t, "FIELD_IMPLEMENTATION")
        if str(t["assignee_id"]) != str(c["sub"]):
            raise auth.AuthError("only the assigned officer can upload a photo for this ticket")
    await _wf(check)()
    ext = ("." + (file.filename or "photo.jpg").rsplit(".", 1)[-1].lower()) if "." in (file.filename or "") else ".jpg"
    if ext not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise HTTPException(422, "unsupported image format; use jpg, png, or webp")
    data = await file.read()
    if not data or len(data) > 5 * 1024 * 1024:
        raise HTTPException(422, "photo must be non-empty and <= 5 MB")
    from backend import config
    up_dir = config.ROOT / "data" / "processed" / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    name = f"ticket_{tid}_{uuid.uuid4().hex[:8]}{ext}"
    (up_dir / name).write_bytes(data)
    return {"photo_path": f"uploads/{name}"}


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


@app.post("/assistant/ask")
async def assistant_ask(body: dict = Body(...), c: dict = Depends(need("view_map"))):
    from backend.rag.assistant import answer_question
    q = str(body.get("question") or "").strip()
    lang = str(body.get("lang") or "en")
    return await _db(lambda cn: answer_question(cn, q, lang=lang, services=STATE.get("services")))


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


# ------------------------------------------------------------------ imported CSV datasets (Supabase PostgreSQL)
@app.get("/datasets/summary")
async def datasets_summary(c: dict = Depends(need("view_map"))):
    def q(cn):
        one = lambda sql: cn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "atal_seasonal_levels": {
                "rows": one("SELECT COUNT(*) FROM atal_seasonal_levels"),
                "min_year": one("SELECT MIN(year) FROM atal_seasonal_levels"),
                "max_year": one("SELECT MAX(year) FROM atal_seasonal_levels"),
                "unique_wells": one("SELECT COUNT(DISTINCT source_row) FROM atal_seasonal_levels"),
            },
            "vidarbha_stations": {
                "rows": one("SELECT COUNT(*) FROM vidarbha_stations"),
                "districts": one("SELECT COUNT(DISTINCT district) FROM vidarbha_stations"),
            },
            "vidarbha_groundwater_6hourly": {           # served from readings_raw + stations (same response shape)
                "rows": one("SELECT COUNT(*) FROM readings_raw WHERE source='vidarbha_csv'"),
                "stations": one("SELECT COUNT(DISTINCT s.name) FROM stations s WHERE s.station_id IN "
                                "(SELECT DISTINCT station_id FROM readings_raw WHERE source='vidarbha_csv')"),
                "min_ts": str(one("SELECT MIN(ts)::timestamptz FROM readings_raw WHERE source='vidarbha_csv'")),
                "max_ts": str(one("SELECT MAX(ts)::timestamptz FROM readings_raw WHERE source='vidarbha_csv'")),
            },
        }
    return await _db(q)


@app.get("/datasets/vidarbha/stations")
async def dataset_vidarbha_stations(district: str | None = None, c: dict = Depends(need("view_map"))):
    def q(cn):
        sql = "SELECT * FROM vidarbha_stations"
        params: tuple = ()
        if district:
            sql += " WHERE district=%s"
            params = (district,)
        sql += " ORDER BY station, district"
        return pd.read_sql_query(sql, cn, params=params)
    return _records(await _db(q))


@app.get("/datasets/vidarbha/series")
async def dataset_vidarbha_series(station: str | None = None, district: str | None = None,
                                  limit: int = 1000, c: dict = Depends(need("view_map"))):
    """6-hourly Vidarbha readings from readings_raw + stations (the duplicate vidarbha_groundwater_6hourly table was
    dropped in alembic 0005 after an exact row-level equivalence check). sl_no is the original CSV serial number,
    looked up in the local backup (data/weather_local/vidarbha_6hourly_backup.parquet); null if that file is absent."""
    def q(cn):
        clauses, params = ["r.source='vidarbha_csv'"], []
        if station:
            clauses.append("s.name=%s")
            params.append(station)
        if district:
            clauses.append("s.district=%s")
            params.append(district)
        sql = ("SELECT s.name AS station, s.district, NULLIF(s.meta::json->>'tehsil', '') AS tehsil, "
               "s.lat AS latitude, s.lon AS longitude, (s.meta::json->>'rl_msl')::double precision AS rl_msl, "
               "r.ts::timestamptz AS acquired_at, r.ts_original AS acquired_at_raw, r.value_m AS groundwater_level_m "
               "FROM readings_raw r JOIN stations s ON s.station_id=r.station_id "
               f"WHERE {' AND '.join(clauses)} ORDER BY r.ts LIMIT %s")
        params.append(min(max(limit, 1), 10000))
        return pd.read_sql_query(sql, cn, params=tuple(params))
    df = await _db(q)
    df.insert(0, "sl_no", _vidarbha_sl_no(df))
    return _records(df)


def _vidarbha_sl_no(df: pd.DataFrame) -> list:
    from backend import config
    p = Path(config.WEATHER["local_dir"]) / "vidarbha_6hourly_backup.parquet"
    if df.empty or not p.exists():
        return [None] * len(df)
    import duckdb
    keys = df[["station", "district", "acquired_at"]].copy()
    keys["acquired_at"] = pd.to_datetime(keys["acquired_at"], utc=True)
    keys["i"] = range(len(keys))
    with duckdb.connect() as con:
        con.register("k", keys)
        m = con.execute("SELECT k.i, b.sl_no FROM k JOIN read_parquet(?) b ON b.station=k.station AND "
                        "b.district=k.district AND b.acquired_at=k.acquired_at", [str(p)]).df()
    out = [None] * len(df)
    for i, v in zip(m["i"], m["sl_no"]):
        out[int(i)] = int(v)
    return out


@app.get("/datasets/atal/levels")
async def dataset_atal_levels(source_row: int | None = None, year: int | None = None,
                              season: str | None = None, status: str | None = None,
                              limit: int = 1000, c: dict = Depends(need("view_map"))):
    def q(cn):
        clauses, params = [], []
        for col, val in (("source_row", source_row), ("year", year), ("season", season), ("status", status)):
            if val is not None:
                clauses.append(f"{col}=%s")
                params.append(val)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM atal_seasonal_levels{where} ORDER BY source_row, year, season LIMIT %s"
        params.append(min(max(limit, 1), 10000))
        return pd.read_sql_query(sql, cn, params=tuple(params))
    return _records(await _db(q))


# ------------------------------------------------------------------ read-only demo mode (imported datasets only)
@app.get("/demo/stations")
async def demo_stations(limit: int = 24, c: dict = Depends(need("view_map"))):
    """Real imported stations with persisted QC-validated readings, ordered by data richness.
    Strictly read-only: queries only existing PostgreSQL tables; never invents or modifies records."""
    lim = min(max(limit, 1), 100)

    def q(cn):
        rows = cn.execute("""
            SELECT s.station_id, s.name, s.district, s.state, s.lat, s.lon,
                   s.unit, s.level_kind, s.resolution,
                   (SELECT min(r.ts) FROM readings_raw r WHERE r.station_id = s.station_id) AS date_min,
                   (SELECT max(r.ts) FROM readings_raw r WHERE r.station_id = s.station_id) AS date_max,
                   (SELECT count(*) FROM readings_raw r WHERE r.station_id = s.station_id) AS raw_count,
                   (SELECT count(*) FROM readings_clean cl WHERE cl.station_id = s.station_id) AS clean_count,
                   (SELECT count(*) FROM qc_events q WHERE q.station_id = s.station_id) AS qc_event_count,
                   (SELECT count(*) FROM qc_events q WHERE q.station_id = s.station_id AND q.label = 'TRUE_DEPLETION') AS true_depletion_count,
                   (SELECT count(*) FROM alerts a WHERE a.station_id = s.station_id) AS alert_count,
                   (SELECT count(*) FROM alerts a WHERE a.station_id = s.station_id AND a.status = 'OPEN') AS open_alert_count,
                   (SELECT count(*) FROM forecasts f WHERE f.station_id = s.station_id) AS forecast_count
            FROM stations s
            WHERE s.resolution != 'seasonal'
              AND EXISTS (SELECT 1 FROM readings_clean cl WHERE cl.station_id = s.station_id)
            ORDER BY open_alert_count DESC, true_depletion_count DESC, qc_event_count DESC, raw_count DESC
            LIMIT %s
        """, (lim,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in ("date_min", "date_max"):
                if d.get(k) is not None:
                    d[k] = str(d[k])
            for k in ("lat", "lon"):
                if d.get(k) is not None:
                    d[k] = float(d[k])
            out.append(d)
        return {
            "read_only": True,
            "synthetic_data": False,
            "external_sources": False,
            "source_tables": ["stations", "readings_raw", "readings_clean", "qc_events", "alerts", "forecasts"],
            "stations": out,
        }

    return await _db(q)


@app.get("/demo/station/{station_id}")
async def demo_station_detail(station_id: str, limit: int = 500, c: dict = Depends(need("view_map"))):
    """Strictly read-only trace for one real imported station with full provenance metadata."""
    lim = min(max(limit, 50), 2000)

    def q(cn):
        st = cn.execute(
            "SELECT station_id, name, district, state, lat, lon, unit, level_kind, resolution, cadence_s, meta "
            "FROM stations WHERE station_id = %s",
            (station_id,),
        ).fetchone()
        if not st:
            raise HTTPException(404, f"station not found: {station_id}")
        station = dict(st)
        for k in ("lat", "lon"):
            if station.get(k) is not None:
                station[k] = float(station[k])
        if isinstance(station.get("meta"), str):
            try:
                station["meta"] = json.loads(station["meta"])
            except Exception:
                pass

        stats = cn.execute("""
            SELECT
                (SELECT count(*) FROM readings_raw WHERE station_id = %s) AS raw_count,
                (SELECT min(ts) FROM readings_raw WHERE station_id = %s) AS date_min,
                (SELECT max(ts) FROM readings_raw WHERE station_id = %s) AS date_max,
                (SELECT count(*) FROM readings_raw WHERE station_id = %s AND rainfall_mm IS NOT NULL) AS rainfall_non_null,
                (SELECT count(*) FROM readings_clean WHERE station_id = %s) AS clean_count,
                (SELECT count(*) FROM forecasts WHERE station_id = %s) AS forecast_count
        """, (station_id,) * 6).fetchone()
        st_counts = {k: (str(v) if k in ("date_min", "date_max") and v is not None else v) for k, v in dict(stats).items()}

        # Source records sample + chronological downsampled series preserving real values and timestamps
        raw_sources = [r[0] for r in cn.execute(
            "SELECT DISTINCT source FROM readings_raw WHERE station_id = %s AND source IS NOT NULL LIMIT 10",
            (station_id,),
        ).fetchall()]

        series_rows = cn.execute("""
            SELECT cl.ts, cl.value_raw_m, cl.value_clean_m, cl.label, cl.provisional, cl.confidence,
                   cl.repaired, r.value_original, r.unit_original, r.source
            FROM readings_clean cl
            LEFT JOIN readings_raw r ON r.station_id = cl.station_id AND r.ts = cl.ts
            WHERE cl.station_id = %s
            ORDER BY cl.ts ASC
        """, (station_id,)).fetchall()
        total_series = len(series_rows)
        if total_series > lim:
            step = total_series / lim
            sampled = [series_rows[min(int(i * step), total_series - 1)] for i in range(lim - 1)]
            sampled.append(series_rows[-1])
        else:
            sampled = series_rows

        series = []
        for r in sampled:
            series.append({
                "ts": str(r["ts"]),
                "value_raw_m": float(r["value_raw_m"]) if r["value_raw_m"] is not None else None,
                "value_clean_m": float(r["value_clean_m"]) if r["value_clean_m"] is not None else None,
                "value_original": float(r["value_original"]) if r["value_original"] is not None else None,
                "unit_original": r["unit_original"],
                "source": r["source"],
                "label": r["label"],
                "provisional": bool(r["provisional"]) if r["provisional"] is not None else None,
                "confidence": float(r["confidence"]) if r["confidence"] is not None else None,
                "repaired": bool(r["repaired"]) if r["repaired"] is not None else None,
            })

        qc_counts = [
            {"label": r["label"], "count": int(r["n"])}
            for r in cn.execute(
                "SELECT label, count(*) AS n FROM qc_events WHERE station_id = %s GROUP BY label ORDER BY n DESC",
                (station_id,),
            ).fetchall()
        ]
        qc_events = [
            {
                "id": r["id"],
                "ts": str(r["ts"]),
                "layer": r["layer"],
                "label": r["label"],
                "provisional": bool(r["provisional"]) if r["provisional"] is not None else None,
                "why": r["why"],
            }
            for r in cn.execute(
                "SELECT id, ts, layer, label, provisional, why FROM qc_events "
                "WHERE station_id = %s ORDER BY ts DESC LIMIT 25",
                (station_id,),
            ).fetchall()
        ]

        alerts = [
            {
                "id": r["id"],
                "ts": str(r["ts"]),
                "alert_type": r["alert_type"],
                "severity": r["severity"],
                "status": r["status"],
                "message": r["message"],
            }
            for r in cn.execute(
                "SELECT id, ts, alert_type, severity, status, message FROM alerts "
                "WHERE station_id = %s ORDER BY ts DESC LIMIT 25",
                (station_id,),
            ).fetchall()
        ]

        ar = cn.execute("SELECT * FROM station_analytics WHERE station_id = %s", (station_id,)).fetchone()
        analytics = None
        if ar:
            ad = dict(ar)
            if isinstance(ad.get("payload"), str):
                try:
                    analytics = json.loads(ad["payload"])
                except Exception:
                    analytics = None
            elif isinstance(ad.get("payload"), dict):
                analytics = ad["payload"]
            if analytics is None:
                analytics = {k: (str(v) if k == "computed_at" and v is not None else v) for k, v in ad.items() if k != "payload"}

        forecasts = [
            {
                "horizon": r["horizon"],
                "target_ts": str(r["target_ts"]) if r.get("target_ts") is not None else None,
                "model": r.get("model"),
                "yhat_depth_m": float(r["yhat"]) if r.get("yhat") is not None else None,
                "lo": float(r["lo"]) if r.get("lo") is not None else None,
                "hi": float(r["hi"]) if r.get("hi") is not None else None,
            }
            for r in [dict(x) for x in cn.execute(
                "SELECT horizon, target_ts, model, yhat, lo, hi FROM forecasts "
                "WHERE station_id = %s ORDER BY target_ts DESC LIMIT 20",
                (station_id,),
            ).fetchall()]
        ]

        return {
            "read_only": True,
            "synthetic_data": False,
            "external_sources": False,
            "station": station,
            "counts": st_counts,
            "raw_sources": raw_sources,
            "series_total": total_series,
            "series_returned": len(series),
            "series": series,
            "qc_counts": qc_counts,
            "qc_events": qc_events,
            "alerts": alerts,
            "analytics": analytics,
            "persisted_forecasts": forecasts,
            "missing_data": {
                "rainfall_in_groundwater_dataset": st_counts["rainfall_non_null"] == 0,
                "rainfall_reason": (
                    "readings_raw.rainfall_mm has 0 non-null values for this station; "
                    "rainfall-dependent recharge and lag metrics are unavailable"
                ),
                "extraction_volumes_available": False,
                "extraction_reason": "Official annual extraction volume and extractable resource datasets are not imported",
                "aquifer_metadata_available": False,
                "norms_verified": False,
            },
            "provenance": {
                "historical_observation": "readings_raw (ts, value_original, unit_original, value_m, source)",
                "qc_classification": "readings_clean (value_raw_m, value_clean_m, label, repaired) and qc_events (ts, layer, label, why)",
                "analytical_result": "station_analytics and alerts (alert_type, severity, status, message)",
                "model_forecast": "forecasts (horizon, target_ts, model, yhat, lo, hi) and GET /forecasts/{station_id}/compare",
                "station_metadata": "stations (station_id, name, district, state, lat, lon, unit, level_kind, resolution)",
            },
        }

    return await _db(q)


# ------------------------------------------------------------------ weather intelligence (precomputed reads only)
from backend.api.weather_api import build as _weather_router  # noqa: E402

app.include_router(_weather_router(need, claims, _db, _records))
