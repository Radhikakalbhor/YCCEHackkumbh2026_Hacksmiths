"""End-to-end pipeline orchestrator (§2 steps 1-9, §4 latency budget).

 1 ingest+parse → 2 QC layers → 3 classification → [4 analytics] → (5 forecast ∥ 7 RAG) → 6 risk+alerts
 → 8 translation → 9 tickets + UI push
Every step emits a WebSocket event {type: pipeline_step, run_id, step, name, status, elapsed_s, duration_s, summary}.
All models / indexes are loaded once by `Services.load()` at startup. Heavy work runs in worker threads; SQLite access
is serialised by one lock. Alerts fire only on QC-validated readings (alerts.engine).
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import numpy as np
import pandas as pd

from backend import config, db
from backend.ingest import mapper, service

Emit = Callable[[dict], Any]
STEP_NAMES = {1: "ingest", 2: "qc_layers", 3: "classification", 4: "analytics", 5: "forecast", 6: "risk_alerts",
              7: "rag", 8: "translation", 9: "tickets_push"}
RAG_TOP_N = int(os.environ.get("NEERSETU_RAG_TOP_N", 1))


@dataclass
class Services:
    disc: Any = None
    forecaster: Any = None
    rag: Any = None
    best_models: dict = field(default_factory=dict)
    load_times: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)
    rag_cache: dict = field(default_factory=dict)

    @classmethod
    def load(cls, with_rag: bool = True, with_forecast: bool = True) -> "Services":
        s = cls()
        if (config.ROOT / "data" / "processed" / "rag" / "index_meta.json").exists():
            os.environ.setdefault("HF_HUB_OFFLINE", "1")             # cached models → never touch the network
        t = time.perf_counter()
        from backend.qc import iforest
        from backend.qc.pipeline import get_discriminator
        s.disc = get_discriminator()
        iforest.get_model()
        s.load_times["qc"] = round(time.perf_counter() - t, 2)
        if with_forecast:
            t = time.perf_counter()
            try:
                from backend.forecast.infer import Forecaster
                s.forecaster = Forecaster()
                s.best_models = _best_models()
            except Exception as e:  # noqa: BLE001
                s.errors["forecast"] = f"{type(e).__name__}: {e}"
            s.load_times["forecast"] = round(time.perf_counter() - t, 2)
        if with_rag:
            t = time.perf_counter()
            try:
                from backend.rag.engine import RAG
                s.rag = RAG()
                s.load_times["rag_warmup"] = s.rag.warmup()
            except Exception as e:  # noqa: BLE001
                s.errors["rag"] = f"{type(e).__name__}: {e}"
            s.load_times["rag"] = round(time.perf_counter() - t, 2)
        return s


def _best_models() -> dict:
    """Per-horizon model with the lowest blind-holdout RMSE (eval/forecast_report.json); xgboost if unknown."""
    p = config.ROOT / "eval" / "forecast_report.json"
    out = {}
    if p.exists():
        m = json.loads(p.read_text())["metrics"]
        for h in ("7d", "1m", "6m"):
            cands = {k: v[h]["rmse"] for k, v in m.items() if h in v and np.isfinite(v[h]["rmse"])}
            out[h] = min(cands, key=cands.get) if cands else "xgboost"
    return out or {"7d": "xgboost", "1m": "xgboost", "6m": "xgboost"}


class Orchestrator:
    def __init__(self, conn, services: Services, lock: asyncio.Lock | None = None):
        self.conn, self.s = conn, services
        self.lock = lock or asyncio.Lock()
        from backend.alerts.engine import AlertEngine
        from backend.i18n.translate import Translator
        self.alerts = AlertEngine(conn)
        self.translator = Translator(conn)

    async def _db(self, fn, *a, **kw):
        async with self.lock:
            out = await asyncio.to_thread(fn, *a, **kw)
            self.conn.commit()
            return out

    # ------------------------------------------------------------------ public entry points
    async def run_bytes(self, content: bytes, filename: str, emit: Emit, default_station: str | None = None,
                        overrides: dict | None = None, unit: str | None = None, **kw) -> dict:
        def parse():
            df = mapper.read_any(content, filename)
            stem = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].rsplit(".", 1)[0] or "station_0"
            return mapper.normalize(df, default_station=default_station or stem, overrides=overrides,
                                    unit_override=unit)
        return await self._run(parse, emit, source="upload", **kw)

    async def run_records(self, payload: Any, emit: Emit, source: str = "api", default_station: str | None = None,
                          unit: str | None = None, **kw) -> dict:
        def parse():
            return mapper.normalize(mapper.records_to_frame(payload), default_station=default_station or "station_0",
                                    unit_override=unit)
        return await self._run(parse, emit, source=source, **kw)

    async def run_normalized(self, norm: pd.DataFrame, report, emit: Emit, source: str = "replay", **kw) -> dict:
        return await self._run(lambda: (norm, report), emit, source=source, **kw)

    # ------------------------------------------------------------------ the pipeline
    async def _run(self, parse, emit: Emit, source: str, lang: str = "en", run_rag: bool = True) -> dict:
        run_id = uuid.uuid4().hex[:10]
        t0 = time.perf_counter()
        timings: dict[str, float] = {}
        result: dict[str, Any] = {"run_id": run_id, "source": source, "lang": lang}

        async def step(n: int, coro_fn: Callable[[], Awaitable], summarize=lambda r: {}):
            await _emit(emit, {"type": "pipeline_step", "run_id": run_id, "step": n, "name": STEP_NAMES[n],
                               "status": "start", "elapsed_s": round(time.perf_counter() - t0, 3)})
            ts = time.perf_counter()
            try:
                out = await coro_fn()
                status, err = "done", None
            except Exception as e:  # noqa: BLE001
                out, status, err = None, "error", f"{type(e).__name__}: {e}"
            dur = time.perf_counter() - ts
            timings[STEP_NAMES[n]] = round(dur, 3)
            ev = {"type": "pipeline_step", "run_id": run_id, "step": n, "name": STEP_NAMES[n], "status": status,
                  "elapsed_s": round(time.perf_counter() - t0, 3), "duration_s": round(dur, 3)}
            if err:
                ev["error"] = err
            else:
                try:
                    ev["summary"] = summarize(out)
                except Exception:  # noqa: BLE001
                    ev["summary"] = {}
            await _emit(emit, ev)
            if err and n in (1, 2, 3):
                raise RuntimeError(f"step {n} {STEP_NAMES[n]} failed: {err}")
            return out

        # 1 ingest: parse + map schema + store raw immutably
        async def s1():
            norm, rep = await asyncio.to_thread(parse)
            batch = uuid.uuid4().hex

            seasonal = getattr(rep, "resolution", "timestamp") == "seasonal"

            def store():
                if seasonal:
                    service.store_seasonal(self.conn, norm, source, batch, rep)
                else:
                    service.store_normalized(self.conn, norm, source, batch, rep)
                db.audit(self.conn, "ingest", actor=source,
                         entity="readings_seasonal_raw" if seasonal else "readings_raw", entity_id=batch,
                         details={"rows": len(norm), "mapping": rep.to_dict() if hasattr(rep, "to_dict") else None})
            await self._db(store)
            return norm, rep
        norm, rep = await step(1, s1, lambda r: {"rows": len(r[0]), "stations": int(r[0].station_id.nunique()),
                                                  "unit": getattr(r[1], "unit", None),
                                                  "resolution": getattr(r[1], "resolution", "timestamp"),
                                                  "has_coordinates": getattr(r[1], "has_coordinates", None),
                                                  "timestamp_format": getattr(r[1], "timestamp_format", None)})
        touched = sorted(norm["station_id"].astype(str).unique())
        ingest_coords: dict[str, tuple[float | None, float | None]] = {}
        if "lat" in norm and "lon" in norm:
            for sid, g in norm.groupby("station_id", sort=False):
                la = g["lat"].dropna().iloc[0] if g["lat"].notna().any() else None
                lo = g["lon"].dropna().iloc[0] if g["lon"].notna().any() else None
                ingest_coords[str(sid)] = (float(la) if la is not None else None, float(lo) if lo is not None else None)
        result.update({"rows": len(norm), "stations": touched, "resolution": getattr(rep, "resolution", "timestamp"),
                       "mapping": rep.to_dict() if hasattr(rep, "to_dict") else None})
        if getattr(rep, "resolution", "timestamp") == "seasonal":
            return await self._run_seasonal(step, emit, result, touched, timings, t0, lang, run_rag, ingest_coords)

        # 2 QC layers, 3 classification
        from backend.qc import pipeline as qcp
        layers = await step(2, lambda: self._db(qcp.stage_layers, self.conn, touched),
                            lambda r: {"stations_with_layers": len(r[0])})
        qc_events = await step(3, lambda: self._db(qcp.stage_classify, self.conn, layers[0], layers[1], touched),
                               lambda r: _qc_summary(r))
        result["qc"] = _qc_summary(qc_events)

        # 4 analytics (validated data only)
        clean = await self._db(self._load_clean, touched)
        analytics = await step(4, lambda: asyncio.to_thread(self._analytics, clean),
                               lambda r: {s: {"risk": v["risk"].level, "stage_proxy": v["stage_category"]}
                                          for s, v in r.items()})
        analytics = analytics or {}

        # 5 forecast ∥ 7 RAG
        rag_targets = sorted(analytics, key=lambda s: -analytics[s]["risk"].score)[:RAG_TOP_N] if run_rag else []
        fc_task = asyncio.create_task(step(5, lambda: asyncio.to_thread(self._forecast, clean, touched),
                                           lambda r: {s: {h: round(v["yhat_depth_m"], 2) for h, v in f["horizons"].items()}
                                                      for s, f in r.items()}))
        rag_task = asyncio.create_task(step(7, lambda: asyncio.to_thread(self._rag, analytics, rag_targets),
                                            lambda r: {s: {"status": a["status"], "recs": len(a["recommendations"]),
                                                           "generator": a.get("generator")} for s, a in r.items()}))
        forecasts, rag = await fc_task, None
        forecasts = forecasts or {}
        if forecasts:
            await self._db(self._store_forecasts, forecasts)
        await self._db(self._store_analytics, analytics, forecasts)

        # 6 risk + alerts (needs forecast; runs while RAG may still be generating)
        alerts = await step(6, lambda: self._db(self._alerts, clean, analytics, forecasts),
                            lambda r: {"events": len(r), "raised": sum(e["action"] == "raised" for e in r)})
        alerts = alerts or []
        rag = (await rag_task) or {}

        # 8 translation
        translated = await step(8, lambda: self._db(self._translate, alerts, rag, lang),
                                lambda r: {"alerts": len(r["alerts"]), "offline_mode": r["offline_mode"]})

        # 9 tickets + push
        tickets = await step(9, lambda: self._db(self._tickets, alerts, rag, ingest_coords),
                             lambda r: {"tickets": r})
        result.update({"analytics": {s: _analytics_public(v) for s, v in analytics.items()},
                       "forecasts": forecasts, "alerts": alerts, "rag": rag, "translation": translated,
                       "tickets": tickets, "timings_s": timings,
                       "total_s": round(time.perf_counter() - t0, 3)})
        result = json_safe(result)
        await _emit(emit, {"type": "pipeline_done", "run_id": run_id, "total_s": result["total_s"],
                           "timings_s": timings, "stations": touched,
                           "alerts": [{k: a[k] for k in ("station_id", "trigger", "severity", "action")} for a in alerts]})
        return result

    # ------------------------------------------------------------------ seasonal (year + season) pipeline
    async def _run_seasonal(self, step, emit: Emit, result: dict, touched: list[str], timings: dict, t0: float,
                            lang: str, run_rag: bool, ingest_coords: dict | None = None) -> dict:
        """Steps 2-9 for coarse seasonal series: rule/statistical QC (no 6-hourly discriminator), seasonal analytics,
        seasonal/annual forecasts, seasonal alerts; translation, RAG and tickets as in the DWLR path."""
        from backend.alerts import seasonal as sal
        from backend.analytics import seasonal as san
        from backend.forecast import seasonal as sfc
        from backend.qc import seasonal as sqc

        def layers():
            raw = sqc.latest_raw(self.conn, touched)
            return sqc.classify(raw)
        labelled = await step(2, lambda: self._db(layers),
                              lambda r: {"readings": len(r), "method": sqc.METHOD,
                                         "flagged": int((~r.usable).sum())})
        qc_events = await step(3, lambda: self._db(sqc.persist, self.conn, labelled, touched),
                               lambda r: sqc.summary(r, len(labelled)))
        result["qc"] = sqc.summary(qc_events, len(labelled))
        clean = await self._db(sqc.load_clean, self.conn, touched)
        analytics = await step(4, lambda: asyncio.to_thread(san.analyze_all, clean), _risk_dist) or {}

        rag_targets = sorted([s for s in analytics if analytics[s]["risk"]["level"] in ("High", "Critical")],
                             key=lambda s: -analytics[s]["risk"]["score"])[:RAG_TOP_N] if run_rag else []
        uy = {s: a["usable_years"] for s, a in analytics.items()}
        fc_task = asyncio.create_task(step(5, lambda: asyncio.to_thread(sfc.forecast_all, clean, uy),
                                           lambda r: {h: {"best": v.get("best"), "n_train": v.get("n_train"),
                                                          "n_test": v.get("n_test"),
                                                          "rmse": (v.get("models", {}).get(v.get("best"), {})
                                                                   .get("rmse"))}
                                                      for h, v in r[1]["horizons"].items()}))
        rag_task = asyncio.create_task(step(7, lambda: asyncio.to_thread(self._rag_seasonal, analytics, rag_targets),
                                            lambda r: {s: {"status": a["status"], "recs": len(a["recommendations"])}
                                                       for s, a in r.items()}))
        fc = await fc_task
        forecasts, fc_report = fc if fc else ({}, {})
        if fc_report:
            sfc.save_report(fc_report)
        await self._db(self._store_seasonal, analytics, forecasts)
        alerts = await step(6, lambda: self._db(sal.process_all, self.conn, clean, analytics),
                            lambda r: {"events": len(r), "raised": sum(e["action"] == "raised" for e in r)}) or []
        rag = (await rag_task) or {}
        translated = await step(8, lambda: self._db(self._translate, alerts, rag, lang),
                                lambda r: {"alerts": len(r["alerts"]), "offline_mode": r["offline_mode"]})
        tickets = await step(9, lambda: self._db(self._tickets, alerts, rag, ingest_coords), lambda r: {"tickets": len(r)})
        result.update({"analytics_summary": _risk_dist(analytics), "forecast_report": fc_report,
                       "alerts_summary": {"events": len(alerts), "by_trigger": _count(alerts, "trigger"),
                                          "by_action": _count(alerts, "action")},
                       "alerts": alerts[:200], "rag": rag,
                       "translation": {**(translated or {}), "alerts": (translated or {}).get("alerts", [])[:200]},
                       "tickets": tickets, "timings_s": timings, "total_s": round(time.perf_counter() - t0, 3)})
        result["stations_count"] = len(touched)
        result["stations"] = touched[:200]
        result = json_safe(result)
        await _emit(emit, {"type": "pipeline_done", "run_id": result["run_id"], "total_s": result["total_s"],
                           "timings_s": timings, "stations": touched[:50], "stations_count": len(touched),
                           "resolution": "seasonal",
                           "alerts": [{k: a[k] for k in ("station_id", "trigger", "severity", "action")}
                                      for a in alerts[:50]]})
        return result

    def _rag_seasonal(self, analytics: dict, targets: list[str]) -> dict:
        if self.s.rag is None or not targets:
            return {}
        from backend.rag.engine import State, build_query
        out = {}
        for s in targets:
            a = analytics[s]
            t = a["slopes"].get(a["trend_season"] or "", {})
            st = State(state=None, trend_m_per_year=(0.2 if (t.get("slope_m_per_yr") or 0) > 0.1 else None),
                       season="pre-monsoon", risk_level=a["risk"]["level"])
            key = build_query(st)[0]
            if key not in self.s.rag_cache:
                self.s.rag_cache[key] = self.s.rag.answer(st, llm_timeout=25).to_dict()
            out[s] = self.s.rag_cache[key]
        return out

    def _store_seasonal(self, analytics: dict, forecasts: dict) -> None:
        now = db.now_iso()
        rows, frows = [], []
        for s, a in analytics.items():
            a = {**a, "forecast": forecasts.get(s, {})}
            rows.append((s, "seasonal", a["risk"]["level"], float(a["risk"]["score"]), json.dumps(json_safe(a)), now))
        for s, f in forecasts.items():
            for h, v in f.items():
                if v.get("available"):
                    frows.append((s, now, h, v["target_period"][0], v["yhat_depth_m"], v["lo"], v["hi"], v["model"]))
        self.conn.executemany("INSERT INTO station_analytics(station_id, resolution, risk, risk_score, payload, "
                              "computed_at) VALUES (?,?,?,?,?,?) ON CONFLICT(station_id) DO UPDATE SET "
                              "resolution=excluded.resolution, risk=excluded.risk, risk_score=excluded.risk_score, "
                              "payload=excluded.payload, computed_at=excluded.computed_at", rows)
        self.conn.executemany("INSERT INTO forecasts(station_id, issued_at, horizon, target_ts, yhat, lo, hi, model) "
                              "VALUES (?,?,?,?,?,?,?,?)", frows)

    def _store_analytics(self, analytics: dict, forecasts: dict) -> None:
        """Persist the DWLR-path analytics summary so the dashboards can read risk/slopes without re-running."""
        now = db.now_iso()
        rows = []
        for s, a in analytics.items():
            pub = {**_analytics_public(a), "resolution": "timestamp", "forecast": forecasts.get(s, {})}
            rows.append((s, "timestamp", a["risk"].level, float(a["risk"].score), json.dumps(json_safe(pub)), now))
        self.conn.executemany("INSERT INTO station_analytics(station_id, resolution, risk, risk_score, payload, "
                              "computed_at) VALUES (?,?,?,?,?,?) ON CONFLICT(station_id) DO UPDATE SET "
                              "resolution=excluded.resolution, risk=excluded.risk, risk_score=excluded.risk_score, "
                              "payload=excluded.payload, computed_at=excluded.computed_at", rows)

    # ------------------------------------------------------------------ step implementations
    def _load_clean(self, sids: list[str]) -> dict:
        out = {}
        for s in sids:
            c = pd.read_sql_query("SELECT ts, value_raw_m, value_clean_m, label, provisional FROM readings_clean "
                                  "WHERE station_id=? ORDER BY ts", self.conn, params=(s,))
            raw = pd.read_sql_query("SELECT ts, rainfall_mm FROM readings_raw WHERE station_id=?", self.conn, params=(s,))
            meta = self.conn.execute("SELECT level_kind, district, state, lat, lon, meta FROM stations WHERE station_id=?",
                                     (s,)).fetchone()
            out[s] = {"clean": c, "rain": raw, "meta": dict(meta) if meta else {}}
        return out

    def _analytics(self, clean: dict) -> dict:
        from backend.alerts.engine import validated_daily
        from backend.analytics.recharge import analyze_station

        out = {}
        for s, d in clean.items():
            kind = d["meta"].get("level_kind") or "depth"
            daily = validated_daily(d["clean"], kind)
            if len(daily) < 30:
                continue
            rain = d["rain"].assign(ts=pd.to_datetime(d["rain"]["ts"], utc=True, format="ISO8601"))
            rain_d = rain.set_index("ts")["rainfall_mm"].resample("1D").sum(min_count=1)
            df = pd.DataFrame({"timestamp": daily.index, "depth": daily["depth"].to_numpy(),
                               "rainfall_mm": rain_d.reindex(daily.index).to_numpy()})
            a = analyze_station(df, aquifer=(json.loads(d["meta"]["meta"]).get("aquifer", "unknown")
                                             if d["meta"].get("meta") else "unknown"))
            st = a["stage"]["stage_of_extraction_pct_proxy"].dropna()
            s30 = a["slopes"]["slope_30d_m_per_day"].dropna()
            a["stage_pct"] = float(st.iloc[-1]) if len(st) else None
            a["stage_category"] = a["stage"]["stage_category_proxy"].dropna().iloc[-1] if len(st) else None
            a["slope_30d"] = float(s30.iloc[-1]) if len(s30) else None
            a["validated_daily"] = daily
            a["meta"] = d["meta"]
            out[s] = a
        return out

    def _forecast(self, clean: dict, sids: list[str]) -> dict:
        if self.s.forecaster is None:
            return {}
        from backend.alerts.engine import validated_daily
        rows = []
        for s, d in clean.items():
            daily = validated_daily(d["clean"], d["meta"].get("level_kind") or "depth")
            if len(daily) < 30:
                continue
            rain = d["rain"].assign(ts=pd.to_datetime(d["rain"]["ts"], utc=True, format="ISO8601"))
            rain_d = rain.set_index("ts")["rainfall_mm"].resample("1D").sum(min_count=1)
            full = pd.date_range(daily.index.min(), daily.index.max(), freq="D")
            rows.append(pd.DataFrame({"station_id": s, "date": full, "depth": daily["depth"].reindex(full).to_numpy(),
                                      "rainfall_mm": rain_d.reindex(full).to_numpy()}))
        if not rows:
            return {}
        panel = pd.concat(rows, ignore_index=True)
        out = {}
        for s in panel.station_id.unique():
            per_h = {}
            for h, model in self.s.best_models.items():
                r = self.s.forecaster.predict(panel, s, model=model)
                per_h[h] = {**r["horizons"][h], "model": model}
            out[s] = {"origin": r["origin"], "horizons": per_h, "latency_ms": None}
        return out

    def _store_forecasts(self, forecasts: dict) -> None:
        now = db.now_iso()
        for s, f in forecasts.items():
            for h, v in f["horizons"].items():
                self.conn.execute("INSERT INTO forecasts(station_id, issued_at, horizon, target_ts, yhat, lo, hi, model) "
                                  "VALUES (?,?,?,?,?,?,?,?)", (s, now, h, v["target_date"], v["yhat_depth_m"], v["lo"],
                                                               v["hi"], v["model"]))

    def _rag(self, analytics: dict, targets: list[str]) -> dict:
        if self.s.rag is None or not targets:
            return {}
        from backend.alerts.engine import season_of
        from backend.rag.engine import State
        out = {}
        for s in targets:
            a = analytics[s]
            last_day = a["validated_daily"].index[-1]
            st = State(district=a["meta"].get("district"), state=a["meta"].get("state"),
                       stage_category=a["stage_category"],
                       slope_30d_m_per_day=(0.02 if (a["slope_30d"] or 0) > 0.01 else None),   # discretised
                       trend_m_per_year=(0.2 if (a["trend_m_per_year"] or 0) > 0.1 else None),
                       season=season_of(last_day.month), risk_level=a["risk"].level)
            from backend.weather.rag_state import weather_fields
            for k, v in weather_fields(self.conn, s).items():       # weather proxies, if precomputed
                setattr(st, k, v)
            from backend.rag.engine import build_query
            key = build_query(st)[0]
            if key not in self.s.rag_cache:
                self.s.rag_cache[key] = self.s.rag.answer(st, llm_timeout=25).to_dict()
            out[s] = self.s.rag_cache[key]
        return out

    def _alerts(self, clean: dict, analytics: dict, forecasts: dict) -> list[dict]:
        from backend.alerts.engine import validated_daily
        events = []
        for s, d in clean.items():
            daily = validated_daily(d["clean"], d["meta"].get("level_kind") or "depth")
            ctx = {}
            if s in analytics:
                ctx = {"stage_category": analytics[s]["stage_category"], "stage_pct": analytics[s]["stage_pct"]}
            if s in forecasts:
                ctx["forecast"] = forecasts[s]["horizons"]
            events += self.alerts.process(s, daily, ctx)
        return events

    def _translate(self, alerts: list[dict], rag: dict, lang: str) -> dict:
        out = {"alerts": [], "rag": {}, "offline_mode": False, "lang": lang}
        for a in alerts:
            if a["action"] not in ("raised", "escalated"):
                continue
            r = self.translator.render_alert(f"alert.{a['trigger']}", {"station_id": a["station_id"],
                                                                       "severity": a["severity"], **a["info"]}, lang)
            out["alerts"].append({"alert_id": a["alert_id"], **r})
        for s, ans in rag.items():
            items = []
            for rec in ans["recommendations"]:
                t = self.translator.translate(rec["text"], lang) if lang != "en" else {"text": rec["text"],
                                                                                         "offline_mode": False}
                out["offline_mode"] |= bool(t.get("offline_mode"))
                items.append({**rec, "text_translated": t["text"], "offline_mode": t.get("offline_mode", False)})
            out["rag"][s] = items
        return out

    def _tickets(self, alerts: list[dict], rag: dict, coords: dict | None = None) -> list[int]:
        from backend.governance import workflow as W
        ids = []
        coords = coords or {}
        for a in alerts:
            if a["action"] in ("raised", "escalated") and a["severity"] in ("Warning", "Critical"):
                la, lo = coords.get(a["station_id"], (None, None))
                tid = W.open_ticket(self.conn, a["alert_id"], lat=la, lon=lo)
                if a["station_id"] in rag:
                    t = W._ticket(self.conn, tid)
                    t["notes"]["suggested_recommendations"] = rag[a["station_id"]]["recommendations"]
                    self.conn.execute("UPDATE tickets SET notes=?, updated_at=? WHERE id=?",
                                      (json.dumps(t["notes"]), db.now_iso(), tid))
                ids.append(tid)
        return sorted(set(ids))


def json_safe(o):
    """Recursively make a result JSON-compliant: NaN/inf → None, numpy scalars → Python, timestamps → ISO."""
    if isinstance(o, dict):
        return {str(k): json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [json_safe(v) for v in o]
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return f if np.isfinite(f) else None
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, pd.Timestamp):
        return o.isoformat()
    return o


def _qc_summary(events: list[dict] | None) -> dict:
    events = events or []
    by = {}
    for e in events:
        by[e["label"]] = by.get(e["label"], 0) + 1
    return {"events": len(events), "by_label": by,
            "escalations": sum(1 for e in events if e.get("escalate"))}


def _count(items: list[dict], key: str) -> dict:
    out: dict = {}
    for e in items:
        out[e[key]] = out.get(e[key], 0) + 1
    return out


def _risk_dist(analytics: dict | None) -> dict:
    analytics = analytics or {}
    return {"stations": len(analytics),
            "risk": _count([{"r": a["risk"]["level"]} for a in analytics.values()], "r"),
            "low_confidence": sum(1 for a in analytics.values() if a.get("low_confidence"))}


def _analytics_public(a: dict) -> dict:
    from backend.analytics.recharge import match_cgwb_assessment

    meta = a.get("meta") or {}
    cgwb = match_cgwb_assessment(meta.get("district"), meta.get("block"))
    return {"risk": a["risk"].level, "risk_score": a["risk"].score, "risk_reasons": a["risk"].reasons,
            "stage_pct_proxy": a["stage_pct"], "stage_category_proxy": a["stage_category"], "stage_is_proxy": True,
            "cgwb_annual_assessment": cgwb,
            "slope_30d_m_per_day": a["slope_30d"], "trend_m_per_year": a["trend_m_per_year"],
            "depth_percentile": a["depth_percentile"], "rain_lag_days": a["rain_corr"]["best_lag_days"],
            "norms_verified": bool(_norms_verified())}


def _norms_verified() -> bool:
    from backend.analytics.recharge import load_norms
    return bool(load_norms().get("_verified", False))


async def _emit(emit: Emit, ev: dict) -> None:
    r = emit(ev)
    if asyncio.iscoroutine(r):
        await r
