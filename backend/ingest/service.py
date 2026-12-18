"""Ingestion service: normalize → persist raw immutably → hand off to registered processors (QC pipeline)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import pandas as pd

from backend import db
from backend.ingest import mapper

# Processors receive (conn, normalized_frame) for newly-ingested rows and return a list of event dicts.
Processor = Callable[[Any, pd.DataFrame], list[dict]]
PROCESSORS: list[Processor] = []


def register_processor(fn: Processor) -> Processor:
    if fn not in PROCESSORS:
        PROCESSORS.append(fn)
    return fn


@dataclass
class IngestResult:
    batch_id: str
    n_rows: int
    stations: list[str]
    report: dict
    events: list[dict] = field(default_factory=list)


def store_normalized(conn, norm: pd.DataFrame, source: str, batch_id: str, report: mapper.MappingReport | None = None,
                     cadence_s: int | None = None) -> None:
    for sid, g in norm.groupby("station_id", sort=False):
        lat = g["lat"].dropna().iloc[0] if "lat" in g and g["lat"].notna().any() else None
        lon = g["lon"].dropna().iloc[0] if "lon" in g and g["lon"].notna().any() else None
        db.upsert_station(conn, str(sid), lat=lat, lon=lon,
                          level_kind=report.level_kind if report else None,
                          unit=report.unit if report else None,
                          cadence_s=cadence_s or (mapper.detect_cadence_s(g.timestamp) if len(g) > 2 else None))

    def opt(r, k):
        v = r.get(k)
        return None if v is None or pd.isna(v) else float(v)

    rows = []
    for r in norm.to_dict("records"):
        rows.append({
            "batch_id": batch_id, "source": source, "station_id": str(r["station_id"]),
            "ts": r["timestamp"].isoformat(), "ts_original": r.get("ts_original"),
            "value_original": opt(r, "value_original"), "value_m": opt(r, "water_level_m"),
            "unit_original": report.unit if report else "m",
            "discharge": opt(r, "discharge"), "rainfall_mm": opt(r, "rainfall_mm"),
        })
    db.insert_raw(conn, rows)


def run_processors(conn, norm: pd.DataFrame) -> list[dict]:
    events: list[dict] = []
    for p in PROCESSORS:
        events.extend(p(conn, norm) or [])
    return events


def ingest_frame(conn, df: pd.DataFrame, source: str, default_station: str = "station_0",
                 overrides: dict[str, str] | None = None, unit: str | None = None,
                 process: bool = True) -> IngestResult:
    norm, rep = mapper.normalize(df, default_station=default_station, overrides=overrides, unit_override=unit)
    batch_id = uuid.uuid4().hex
    store_normalized(conn, norm, source, batch_id, rep)
    db.audit(conn, "ingest", actor=source, entity="readings_raw", entity_id=batch_id,
             details={"rows": len(norm), "mapping": rep.to_dict()})
    conn.commit()
    events = run_processors(conn, norm) if process else []
    conn.commit()
    return IngestResult(batch_id, len(norm), sorted(norm.station_id.unique().tolist()), rep.to_dict(), events)


def ingest_bytes(conn, content: bytes, filename: str, source: str = "upload", **kw) -> IngestResult:
    df = mapper.read_any(content, filename)
    stem = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].rsplit(".", 1)[0] or "station_0"
    kw.setdefault("default_station", stem)
    return ingest_frame(conn, df, source, **kw)


def ingest_records(conn, payload: Any, source: str = "api", **kw) -> IngestResult:
    return ingest_frame(conn, mapper.records_to_frame(payload), source, **kw)
