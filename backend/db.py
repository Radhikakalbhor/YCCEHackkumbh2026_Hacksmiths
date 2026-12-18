"""Persistence (§3.8). SQLite for MVP with Postgres-compatible DDL; DuckDB for analytical reads.

- Column types are portable (TEXT, INTEGER, DOUBLE PRECISION, BOOLEAN); timestamps are ISO-8601 UTC TEXT
  in SQLite and map to TIMESTAMPTZ in Postgres via `ddl("postgres")`.
- readings_raw is append-only: UPDATE/DELETE are rejected by triggers (rules in Postgres).
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

import pandas as pd

from backend import config

_ID = {"sqlite": "INTEGER PRIMARY KEY AUTOINCREMENT", "postgres": "BIGSERIAL PRIMARY KEY"}
_TS = {"sqlite": "TEXT", "postgres": "TIMESTAMPTZ"}

TABLES = """
CREATE TABLE IF NOT EXISTS stations (
  station_id TEXT PRIMARY KEY,
  name TEXT, lat DOUBLE PRECISION, lon DOUBLE PRECISION,
  district TEXT, state TEXT,
  level_kind TEXT NOT NULL DEFAULT 'depth',
  unit TEXT NOT NULL DEFAULT 'm',
  cadence_s INTEGER,
  meta TEXT,
  created_at {TS} NOT NULL,
  resolution TEXT NOT NULL DEFAULT 'timestamp'
);
CREATE TABLE IF NOT EXISTS readings_seasonal_raw (
  id {ID},
  batch_id TEXT NOT NULL,
  source TEXT NOT NULL,
  station_id TEXT NOT NULL,
  year INTEGER NOT NULL,
  season TEXT NOT NULL,
  period_start TEXT, period_end TEXT,
  value_original DOUBLE PRECISION,
  value_m DOUBLE PRECISION,
  unit_original TEXT,
  status_original TEXT,
  quality_flag TEXT NOT NULL,
  key_original TEXT,
  ingested_at {TS} NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sraw_station ON readings_seasonal_raw(station_id, year, season);
CREATE TABLE IF NOT EXISTS readings_seasonal_clean (
  station_id TEXT NOT NULL,
  year INTEGER NOT NULL,
  season TEXT NOT NULL,
  period_start TEXT, period_end TEXT,
  value_raw_m DOUBLE PRECISION,
  value_clean_m DOUBLE PRECISION,
  quality_flag TEXT NOT NULL,
  label TEXT NOT NULL,
  usable BOOLEAN NOT NULL,
  reason TEXT,
  method TEXT NOT NULL,
  raw_id INTEGER,
  updated_at {TS} NOT NULL,
  PRIMARY KEY (station_id, year, season)
);
CREATE TABLE IF NOT EXISTS station_analytics (
  station_id TEXT PRIMARY KEY,
  resolution TEXT NOT NULL,
  risk TEXT, risk_score DOUBLE PRECISION,
  payload TEXT NOT NULL,
  computed_at {TS} NOT NULL
);
CREATE TABLE IF NOT EXISTS readings_raw (
  id {ID},
  batch_id TEXT NOT NULL,
  source TEXT NOT NULL,
  station_id TEXT NOT NULL,
  ts {TS},
  ts_original TEXT,
  value_original DOUBLE PRECISION,
  value_m DOUBLE PRECISION,
  unit_original TEXT,
  discharge DOUBLE PRECISION,
  rainfall_mm DOUBLE PRECISION,
  payload TEXT,
  ingested_at {TS} NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_raw_station_ts ON readings_raw(station_id, ts);
CREATE TABLE IF NOT EXISTS readings_clean (
  station_id TEXT NOT NULL,
  ts {TS} NOT NULL,
  value_raw_m DOUBLE PRECISION,
  value_clean_m DOUBLE PRECISION,
  label TEXT NOT NULL,
  provisional BOOLEAN NOT NULL,
  confidence DOUBLE PRECISION,
  repaired BOOLEAN NOT NULL,
  updated_at {TS} NOT NULL,
  PRIMARY KEY (station_id, ts)
);
CREATE TABLE IF NOT EXISTS qc_events (
  id {ID},
  station_id TEXT NOT NULL,
  ts {TS} NOT NULL,
  layer TEXT NOT NULL,
  label TEXT NOT NULL,
  provisional BOOLEAN NOT NULL,
  confidence DOUBLE PRECISION,
  why TEXT,
  created_at {TS} NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_qc_station_ts ON qc_events(station_id, ts);
CREATE TABLE IF NOT EXISTS forecasts (
  id {ID},
  station_id TEXT NOT NULL,
  issued_at {TS} NOT NULL,
  horizon TEXT NOT NULL,
  target_ts {TS} NOT NULL,
  yhat DOUBLE PRECISION, lo DOUBLE PRECISION, hi DOUBLE PRECISION,
  model TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
  id {ID},
  station_id TEXT NOT NULL,
  ts {TS} NOT NULL,
  alert_type TEXT NOT NULL,
  severity TEXT NOT NULL,
  message TEXT,
  status TEXT NOT NULL DEFAULT 'OPEN',
  qc_event_id INTEGER REFERENCES qc_events(id),
  created_at {TS} NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_alerts_qc ON alerts(qc_event_id);
CREATE INDEX IF NOT EXISTS ix_alerts_station ON alerts(station_id, status);
CREATE TABLE IF NOT EXISTS users (
  id {ID},
  username TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL CHECK (role IN ('POLICYMAKER','RESEARCHER','WATER_MANAGER','FIELD_OFFICER','ADMIN')),
  password_hash TEXT NOT NULL,
  created_at {TS} NOT NULL
);
CREATE TABLE IF NOT EXISTS tickets (
  id {ID},
  alert_id INTEGER REFERENCES alerts(id),
  state TEXT NOT NULL CHECK (state IN ('ALERT','DECISION_SUPPORT','FIELD_IMPLEMENTATION','GEO_TAGGED_OFFICER_REPORT','OUTCOME')),
  assignee_id INTEGER REFERENCES users(id),
  notes TEXT,
  created_at {TS} NOT NULL,
  updated_at {TS} NOT NULL
);
CREATE TABLE IF NOT EXISTS officer_reports (
  id {ID},
  ticket_id INTEGER NOT NULL REFERENCES tickets(id),
  user_id INTEGER REFERENCES users(id),
  lat DOUBLE PRECISION NOT NULL, lon DOUBLE PRECISION NOT NULL,
  ts {TS} NOT NULL,
  notes TEXT,
  photo_path TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
  id {ID},
  ts {TS} NOT NULL,
  actor TEXT,
  action TEXT NOT NULL,
  entity TEXT,
  entity_id TEXT,
  details TEXT
);
"""

SQLITE_IMMUTABLE = """
CREATE TRIGGER IF NOT EXISTS readings_raw_no_update BEFORE UPDATE ON readings_raw
BEGIN SELECT RAISE(ABORT, 'readings_raw is immutable'); END;
CREATE TRIGGER IF NOT EXISTS readings_raw_no_delete BEFORE DELETE ON readings_raw
BEGIN SELECT RAISE(ABORT, 'readings_raw is immutable'); END;
CREATE TRIGGER IF NOT EXISTS readings_seasonal_raw_no_update BEFORE UPDATE ON readings_seasonal_raw
BEGIN SELECT RAISE(ABORT, 'readings_seasonal_raw is immutable'); END;
CREATE TRIGGER IF NOT EXISTS readings_seasonal_raw_no_delete BEFORE DELETE ON readings_seasonal_raw
BEGIN SELECT RAISE(ABORT, 'readings_seasonal_raw is immutable'); END;
"""

POSTGRES_IMMUTABLE = """
CREATE OR REPLACE RULE readings_raw_no_update AS ON UPDATE TO readings_raw DO INSTEAD NOTHING;
CREATE OR REPLACE RULE readings_raw_no_delete AS ON DELETE TO readings_raw DO INSTEAD NOTHING;
CREATE OR REPLACE RULE readings_seasonal_raw_no_update AS ON UPDATE TO readings_seasonal_raw DO INSTEAD NOTHING;
CREATE OR REPLACE RULE readings_seasonal_raw_no_delete AS ON DELETE TO readings_seasonal_raw DO INSTEAD NOTHING;
"""


def ddl(dialect: str = "sqlite") -> str:
    body = TABLES.replace("{ID}", _ID[dialect]).replace("{TS}", _TS[dialect])
    return body + (SQLITE_IMMUTABLE if dialect == "sqlite" else POSTGRES_IMMUTABLE)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path or config.DB_PATH)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(stations)")}
    if cols and "resolution" not in cols:                    # migrate DBs created before seasonal support
        conn.execute("ALTER TABLE stations ADD COLUMN resolution TEXT NOT NULL DEFAULT 'timestamp'")
    conn.executescript(ddl("sqlite"))
    conn.commit()


@contextmanager
def session(path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        init_db(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _j(v: Any) -> str | None:
    if v is None:
        return None
    return v if isinstance(v, str) else json.dumps(v, default=str)


def upsert_station(conn, station_id: str, **kw) -> None:
    cols = ["name", "lat", "lon", "district", "state", "level_kind", "unit", "cadence_s", "meta", "resolution"]
    vals = {c: kw.get(c) for c in cols}
    vals["meta"] = _j(vals["meta"])
    existing = conn.execute("SELECT 1 FROM stations WHERE station_id=?", (station_id,)).fetchone()
    if existing:
        sets = {c: v for c, v in vals.items() if v is not None}
        if sets:
            conn.execute(
                f"UPDATE stations SET {', '.join(f'{c}=?' for c in sets)} WHERE station_id=?",
                (*sets.values(), station_id),
            )
    else:
        vals["level_kind"] = vals["level_kind"] or "depth"
        vals["unit"] = vals["unit"] or "m"
        vals["resolution"] = vals["resolution"] or "timestamp"
        conn.execute(
            f"INSERT INTO stations(station_id, {', '.join(cols)}, created_at) VALUES (?{', ?' * len(cols)}, ?)",
            (station_id, *vals.values(), now_iso()),
        )


def existing_station(conn, station_id: str) -> bool:
    return conn.execute("SELECT 1 FROM stations WHERE station_id=?", (station_id,)).fetchone() is not None


def upsert_stations_bulk(conn, rows: list[dict]) -> None:
    """Batch insert/update of station metadata (seasonal path: thousands of wells per file)."""
    t = now_iso()
    conn.executemany(
        "INSERT INTO stations(station_id, name, lat, lon, level_kind, unit, meta, resolution, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(station_id) DO UPDATE SET name=excluded.name,"
        " lat=COALESCE(excluded.lat, stations.lat), lon=COALESCE(excluded.lon, stations.lon),"
        " level_kind=excluded.level_kind, unit=excluded.unit, meta=excluded.meta, resolution=excluded.resolution",
        [(r["station_id"], r.get("name"), r.get("lat"), r.get("lon"), r.get("level_kind") or "depth",
          r.get("unit") or "m", _j(r.get("meta")), r.get("resolution") or "timestamp", t) for r in rows])


def insert_seasonal_raw(conn, rows: list[tuple]) -> int:
    t = now_iso()
    conn.executemany(
        "INSERT INTO readings_seasonal_raw(batch_id, source, station_id, year, season, period_start, period_end,"
        " value_original, value_m, unit_original, status_original, quality_flag, key_original, ingested_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [(*r, t) for r in rows])
    return len(rows)


def insert_raw(conn, rows: Iterable[dict]) -> int:
    t = now_iso()
    data = [
        (
            r["batch_id"], r["source"], r["station_id"], r.get("ts"), r.get("ts_original"),
            r.get("value_original"), r.get("value_m"), r.get("unit_original"),
            r.get("discharge"), r.get("rainfall_mm"), _j(r.get("payload")), t,
        )
        for r in rows
    ]
    conn.executemany(
        "INSERT INTO readings_raw(batch_id, source, station_id, ts, ts_original, value_original, value_m,"
        " unit_original, discharge, rainfall_mm, payload, ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        data,
    )
    return len(data)


def upsert_clean(conn, rows: Iterable[dict]) -> None:
    t = now_iso()
    conn.executemany(
        "INSERT INTO readings_clean(station_id, ts, value_raw_m, value_clean_m, label, provisional, confidence,"
        " repaired, updated_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(station_id, ts) DO UPDATE SET"
        " value_raw_m=excluded.value_raw_m, value_clean_m=excluded.value_clean_m, label=excluded.label,"
        " provisional=excluded.provisional, confidence=excluded.confidence, repaired=excluded.repaired,"
        " updated_at=excluded.updated_at",
        [
            (r["station_id"], r["ts"], r.get("value_raw_m"), r.get("value_clean_m"), r["label"],
             bool(r["provisional"]), r.get("confidence"), bool(r.get("repaired", False)), t)
            for r in rows
        ],
    )


def insert_qc_events(conn, rows: Iterable[dict]) -> None:
    t = now_iso()
    conn.executemany(
        "INSERT INTO qc_events(station_id, ts, layer, label, provisional, confidence, why, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [(r["station_id"], r["ts"], r["layer"], r["label"], bool(r["provisional"]), r.get("confidence"),
          _j(r.get("why")), t) for r in rows],
    )


def audit(conn, action: str, actor: str | None = None, entity: str | None = None,
          entity_id: str | None = None, details: Any = None) -> None:
    conn.execute(
        "INSERT INTO audit_log(ts, actor, action, entity, entity_id, details) VALUES (?,?,?,?,?,?)",
        (now_iso(), actor, action, entity, entity_id, _j(details)),
    )


def read_raw(conn, station_id: str | None = None) -> pd.DataFrame:
    q = "SELECT * FROM readings_raw" + (" WHERE station_id=?" if station_id else "") + " ORDER BY id"
    return pd.read_sql_query(q, conn, params=(station_id,) if station_id else ())


def read_table(conn, table: str) -> pd.DataFrame:
    if table not in {"stations", "readings_raw", "readings_clean", "qc_events", "forecasts", "alerts",
                     "tickets", "officer_reports", "audit_log", "users", "readings_seasonal_raw",
                     "readings_seasonal_clean", "station_analytics"}:
        raise ValueError(table)
    return pd.read_sql_query(f"SELECT * FROM {table}", conn)


def duck_query(sql: str, conn: sqlite3.Connection, tables: Iterable[str]) -> pd.DataFrame:
    """Run analytical SQL in DuckDB over snapshots of the named SQLite tables."""
    import duckdb

    d = duckdb.connect()
    for t in tables:
        d.register(t, read_table(conn, t))
    try:
        return d.execute(sql).df()
    finally:
        d.close()


if __name__ == "__main__":
    with session() as c:
        pass
    print(f"schema ready at {config.DB_PATH}")
