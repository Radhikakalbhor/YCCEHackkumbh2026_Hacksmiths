"""Persistence (§3.8). Primary relational database: Supabase PostgreSQL; DuckDB for analytical reads.

- Uses `DATABASE_URL` (PostgreSQL via psycopg v3). Schema migrations are managed by Alembic (`alembic/`).
- `readings_raw` and `readings_seasonal_raw` are append-only: BEFORE UPDATE/DELETE triggers raise an exception.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

import pandas as pd
import psycopg

from backend import config

_ID = {"sqlite": "INTEGER PRIMARY KEY AUTOINCREMENT", "postgres": "BIGSERIAL PRIMARY KEY"}
_TS = {"sqlite": "TEXT", "postgres": "TEXT"}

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
CREATE TABLE IF NOT EXISTS readings_seasonal_raw (
  id {ID},
  batch_id TEXT NOT NULL,
  source TEXT NOT NULL,
  station_id TEXT NOT NULL,
  year INTEGER NOT NULL,
  season TEXT NOT NULL,
  period_start {TS},
  period_end {TS},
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
  period_start {TS},
  period_end {TS},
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
CREATE INDEX IF NOT EXISTS ix_alerts_station ON alerts(station_id, status);
CREATE INDEX IF NOT EXISTS ix_alerts_qc ON alerts(qc_event_id);
CREATE TABLE IF NOT EXISTS alert_state (
  station_id TEXT PRIMARY KEY,
  state TEXT NOT NULL,
  updated_at {TS} NOT NULL
);
CREATE TABLE IF NOT EXISTS station_analytics (
  station_id TEXT PRIMARY KEY,
  resolution TEXT NOT NULL,
  risk TEXT,
  risk_score DOUBLE PRECISION,
  payload TEXT NOT NULL,
  computed_at {TS} NOT NULL
);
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
CREATE TABLE IF NOT EXISTS translation_cache (
  key TEXT PRIMARY KEY,
  lang TEXT NOT NULL,
  src TEXT NOT NULL,
  dst TEXT NOT NULL,
  created_at {TS} NOT NULL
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
CREATE OR REPLACE FUNCTION neersetu_immutable_raw()
RETURNS TRIGGER AS $$
BEGIN
  RAISE EXCEPTION '% is immutable', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS readings_raw_no_update ON readings_raw;
CREATE TRIGGER readings_raw_no_update
  BEFORE UPDATE ON readings_raw FOR EACH ROW EXECUTE FUNCTION neersetu_immutable_raw();

DROP TRIGGER IF EXISTS readings_raw_no_delete ON readings_raw;
CREATE TRIGGER readings_raw_no_delete
  BEFORE DELETE ON readings_raw FOR EACH ROW EXECUTE FUNCTION neersetu_immutable_raw();

DROP TRIGGER IF EXISTS readings_seasonal_raw_no_update ON readings_seasonal_raw;
CREATE TRIGGER readings_seasonal_raw_no_update
  BEFORE UPDATE ON readings_seasonal_raw FOR EACH ROW EXECUTE FUNCTION neersetu_immutable_raw();

DROP TRIGGER IF EXISTS readings_seasonal_raw_no_delete ON readings_seasonal_raw;
CREATE TRIGGER readings_seasonal_raw_no_delete
  BEFORE DELETE ON readings_seasonal_raw FOR EACH ROW EXECUTE FUNCTION neersetu_immutable_raw();
"""


def ddl(dialect: str = "postgres") -> str:
    body = TABLES.replace("{ID}", _ID[dialect]).replace("{TS}", _TS[dialect])
    return body + (SQLITE_IMMUTABLE if dialect == "sqlite" else POSTGRES_IMMUTABLE)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------ PostgreSQL DBAPI wrapper
_QMARK_RE = re.compile(r"('(?:''|[^'])*'|\?)")


def _adapt_sql(sql: str) -> str:
    """Translate DBAPI '?' placeholders to psycopg '%s' outside single-quoted string literals."""
    if "?" not in sql:
        return sql
    return _QMARK_RE.sub(lambda m: "%s" if m.group(0) == "?" else m.group(0), sql)


class PgRow:
    """sqlite3.Row-compatible row supporting positional, slice, and column-name access plus dict(row)."""
    __slots__ = ("_cols", "_vals", "_map")

    def __init__(self, cols: tuple[str, ...], vals: tuple[Any, ...]):
        self._cols = cols
        self._vals = vals
        self._map = dict(zip(cols, vals))

    def keys(self) -> tuple[str, ...]:
        return self._cols

    def get(self, key: str, default: Any = None) -> Any:
        return self._map.get(key, default)

    def __getitem__(self, key: int | slice | str) -> Any:
        if isinstance(key, str):
            return self._map[key]
        return self._vals[key]

    def __iter__(self):
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def __repr__(self) -> str:
        return f"PgRow({self._map!r})"


class PgCursor:
    def __init__(self, cur: psycopg.Cursor):
        self._cur = cur
        self.lastrowid: int | None = None

    @property
    def description(self):
        return self._cur.description

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    def _wrap(self, row: tuple | None) -> PgRow | None:
        if row is None:
            return None
        cols = tuple(d.name for d in self._cur.description) if self._cur.description else ()
        return PgRow(cols, row)

    def execute(self, sql: str, params: Any = ()) -> "PgCursor":
        q = _adapt_sql(sql)
        p = tuple(params) if isinstance(params, list) else params
        self._cur.execute(q, p if p != () else None)
        return self

    def executemany(self, sql: str, seq: Iterable[Any]) -> "PgCursor":
        items = list(seq)
        if not items:
            return self
        self._cur.executemany(_adapt_sql(sql), items)
        return self

    def fetchone(self) -> PgRow | None:
        return self._wrap(self._cur.fetchone())

    def fetchall(self) -> list[PgRow]:
        rows = self._cur.fetchall()
        if not rows or not self._cur.description:
            return []
        cols = tuple(d.name for d in self._cur.description)
        return [PgRow(cols, r) for r in rows]

    def fetchmany(self, size: int | None = None) -> list[PgRow]:
        rows = self._cur.fetchmany(size)
        if not rows or not self._cur.description:
            return []
        cols = tuple(d.name for d in self._cur.description)
        return [PgRow(cols, r) for r in rows]

    def close(self) -> None:
        self._cur.close()

    def __iter__(self):
        while True:
            r = self.fetchone()
            if r is None:
                break
            yield r


class PgConnection:
    """psycopg v3 connection wrapper with sqlite3-compatible API and automatic reconnect on dropped sockets."""

    def __init__(self, conn: psycopg.Connection, dsn: str | None = None):
        self._conn = conn
        self._dsn = dsn

    def _ensure_alive(self) -> None:
        if self._conn.closed or self._conn.broken:
            self._conn = _open_pg_conn(self._dsn)

    def reconnect(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
        self._conn = _open_pg_conn(self._dsn)

    def cursor(self) -> PgCursor:
        self._ensure_alive()
        return PgCursor(self._conn.cursor())

    def execute(self, sql: str, params: Any = ()) -> PgCursor:
        cur = self.cursor()
        return cur.execute(sql, params)

    def executemany(self, sql: str, seq: Iterable[Any]) -> PgCursor:
        cur = self.cursor()
        return cur.executemany(sql, seq)

    def executescript(self, sql: str) -> None:
        self._ensure_alive()
        self._conn.execute(sql)

    def commit(self) -> None:
        if not self._conn.closed:
            self._conn.commit()

    def rollback(self) -> None:
        if not self._conn.closed:
            self._conn.rollback()

    def close(self) -> None:
        if not self._conn.closed:
            self._conn.close()

    def __enter__(self) -> "PgConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is not None:
                try:
                    self.rollback()
                except Exception:
                    pass
            else:
                self.commit()
        finally:
            try:
                self.close()
            except Exception:
                pass


_PCT_RE = re.compile(r"('(?:''|[^'])*'|%s)")


def _adapt_sqlite_sql(sql: str) -> str:
    """Translate psycopg '%s' placeholders to sqlite3 '?' outside single-quoted literals."""
    if "%s" not in sql:
        return sql
    return _PCT_RE.sub(lambda m: "?" if m.group(0) == "%s" else m.group(0), sql)


class SqliteCursor:
    def __init__(self, cur: sqlite3.Cursor):
        self._cur = cur

    @property
    def description(self):
        return self._cur.description

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    @property
    def lastrowid(self) -> int | None:
        return self._cur.lastrowid

    def _wrap(self, row: tuple | None) -> PgRow | None:
        if row is None:
            return None
        cols = tuple(d[0] for d in self._cur.description) if self._cur.description else ()
        return PgRow(cols, tuple(row))

    def execute(self, sql: str, params: Any = ()) -> "SqliteCursor":
        q = _adapt_sqlite_sql(sql)
        p = tuple(params) if isinstance(params, list) else params
        self._cur.execute(q, p if p else ())
        return self

    def executemany(self, sql: str, seq: Iterable[Any]) -> "SqliteCursor":
        items = list(seq)
        if not items:
            return self
        self._cur.executemany(_adapt_sqlite_sql(sql), items)
        return self

    def fetchone(self) -> PgRow | None:
        return self._wrap(self._cur.fetchone())

    def fetchall(self) -> list[PgRow]:
        rows = self._cur.fetchall()
        if not rows or not self._cur.description:
            return []
        cols = tuple(d[0] for d in self._cur.description)
        return [PgRow(cols, tuple(r)) for r in rows]

    def fetchmany(self, size: int | None = None) -> list[PgRow]:
        rows = self._cur.fetchmany(size) if size is not None else self._cur.fetchmany()
        if not rows or not self._cur.description:
            return []
        cols = tuple(d[0] for d in self._cur.description)
        return [PgRow(cols, tuple(r)) for r in rows]

    def close(self) -> None:
        self._cur.close()

    def __iter__(self):
        while True:
            r = self.fetchone()
            if r is None:
                break
            yield r


class SqliteConnection:
    """sqlite3 connection wrapper with PgConnection-compatible API when DATABASE_URL is not configured."""

    def __init__(self, path: str | Path):
        self._raw_path = str(path)
        self._path = Path(path)
        if self._raw_path != ":memory:":
            self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = self._open()

    def _open(self) -> sqlite3.Connection:
        c = sqlite3.connect(self._raw_path, timeout=30.0, check_same_thread=False)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        c.execute("PRAGMA foreign_keys=ON")
        c.create_function(
            "to_regclass",
            1,
            lambda name: name if c.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?", (name,)
            ).fetchone() else None,
        )
        return c

    def reconnect(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
        self._conn = self._open()

    def cursor(self) -> SqliteCursor:
        return SqliteCursor(self._conn.cursor())

    def execute(self, sql: str, params: Any = ()) -> SqliteCursor:
        return self.cursor().execute(sql, params)

    def executemany(self, sql: str, seq: Iterable[Any]) -> SqliteCursor:
        return self.cursor().executemany(sql, seq)

    def executescript(self, sql: str) -> None:
        self._conn.executescript(sql)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is not None:
                self.rollback()
            else:
                self.commit()
        finally:
            self.close()


def _pg_dsn(url: str | None = None) -> str:
    dsn = (url or config.DATABASE_URL).strip()
    if not dsn:
        raise RuntimeError("DATABASE_URL is not configured. Set it in .env or environment variables.")
    if "sslmode=" not in dsn:
        sep = "&" if "?" in dsn else "?"
        dsn = f"{dsn}{sep}sslmode=require"
    return dsn


def _open_pg_conn(dsn: str | None = None) -> psycopg.Connection:
    conn = psycopg.connect(
        _pg_dsn(dsn),
        autocommit=False,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
    )
    schema = os.environ.get("NEERSETU_PG_SCHEMA", "").strip()
    if schema:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
            conn.close()
            raise ValueError(f"invalid schema name: {schema!r}")
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        conn.execute(f"SET search_path TO {schema}")
        conn.commit()
    return conn


def connect(dsn: str | Path | None = None) -> PgConnection | SqliteConnection:
    url = str(dsn) if isinstance(dsn, Path) else dsn
    if url and (url.startswith("postgres://") or url.startswith("postgresql://")):
        return PgConnection(_open_pg_conn(url), url)
    if config.DATABASE_URL.strip():
        return PgConnection(_open_pg_conn(None), None)
    return SqliteConnection(url if url else config.DB_PATH)


def init_db(conn: PgConnection | SqliteConnection) -> None:
    from backend.rainwater.models import rainwater_ddl
    from backend.weather.store import WEATHER_DDL

    if isinstance(conn, PgConnection):
        conn.executescript(ddl("postgres"))
        conn.executescript(WEATHER_DDL)          # additive weather tables (also alembic 0003)
        conn.executescript(rainwater_ddl("postgres"))
        conn.execute("ALTER TABLE tickets ADD COLUMN IF NOT EXISTS source_type TEXT NOT NULL DEFAULT 'alert'")
        conn.execute("ALTER TABLE tickets ADD COLUMN IF NOT EXISTS rainwater_intervention_id INTEGER")
    else:
        conn.executescript(ddl("sqlite"))
        conn.executescript(WEATHER_DDL.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT"))
        conn.executescript(rainwater_ddl("sqlite"))
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tickets)").fetchall()}
        if "source_type" not in cols:
            conn.execute("ALTER TABLE tickets ADD COLUMN source_type TEXT NOT NULL DEFAULT 'alert'")
        if "rainwater_intervention_id" not in cols:
            conn.execute("ALTER TABLE tickets ADD COLUMN rainwater_intervention_id INTEGER")
    conn.commit()


@contextmanager
def session(dsn: str | Path | None = None) -> Iterator[PgConnection]:
    conn = connect(dsn)
    try:
        init_db(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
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
    existing = conn.execute("SELECT 1 FROM stations WHERE station_id=%s", (station_id,)).fetchone()
    if existing:
        sets = {c: v for c, v in vals.items() if v is not None}
        if sets:
            conn.execute(
                f"UPDATE stations SET {', '.join(f'{c}=%s' for c in sets)} WHERE station_id=%s",
                (*sets.values(), station_id),
            )
    else:
        vals["level_kind"] = vals["level_kind"] or "depth"
        vals["unit"] = vals["unit"] or "m"
        vals["resolution"] = vals["resolution"] or "timestamp"
        conn.execute(
            f"INSERT INTO stations(station_id, {', '.join(cols)}, created_at) VALUES (%s{', %s' * len(cols)}, %s)",
            (station_id, *vals.values(), now_iso()),
        )


def existing_station(conn, station_id: str) -> bool:
    return conn.execute("SELECT 1 FROM stations WHERE station_id=%s", (station_id,)).fetchone() is not None


def upsert_stations_bulk(conn, rows: list[dict]) -> None:
    """Batch insert/update of station metadata (seasonal path: thousands of wells per file)."""
    t = now_iso()
    conn.executemany(
        "INSERT INTO stations(station_id, name, lat, lon, level_kind, unit, meta, resolution, created_at)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(station_id) DO UPDATE SET name=EXCLUDED.name,"
        " lat=COALESCE(EXCLUDED.lat, stations.lat), lon=COALESCE(EXCLUDED.lon, stations.lon),"
        " level_kind=EXCLUDED.level_kind, unit=EXCLUDED.unit, meta=EXCLUDED.meta, resolution=EXCLUDED.resolution",
        [(r["station_id"], r.get("name"), r.get("lat"), r.get("lon"), r.get("level_kind") or "depth",
          r.get("unit") or "m", _j(r.get("meta")), r.get("resolution") or "timestamp", t) for r in rows],
    )


def insert_seasonal_raw(conn, rows: list[tuple]) -> int:
    t = now_iso()
    conn.executemany(
        "INSERT INTO readings_seasonal_raw(batch_id, source, station_id, year, season, period_start, period_end,"
        " value_original, value_m, unit_original, status_original, quality_flag, key_original, ingested_at)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        [(*r, t) for r in rows],
    )
    return len(rows)


def _pg_copy(conn: PgConnection, sql: str, rows: list[tuple]) -> None:
    with conn._conn.cursor().copy(sql) as copy:
        for r in rows:
            copy.write_row(r)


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
    if not data:
        return 0
    if isinstance(conn, PgConnection) and len(data) > 50:
        _pg_copy(
            conn,
            "COPY readings_raw(batch_id, source, station_id, ts, ts_original, value_original, value_m,"
            " unit_original, discharge, rainfall_mm, payload, ingested_at) FROM STDIN",
            data,
        )
        return len(data)
    conn.executemany(
        "INSERT INTO readings_raw(batch_id, source, station_id, ts, ts_original, value_original, value_m,"
        " unit_original, discharge, rainfall_mm, payload, ingested_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        data,
    )
    return len(data)


def upsert_clean(conn, rows: Iterable[dict]) -> None:
    t = now_iso()
    data = [
        (r["station_id"], r["ts"], r.get("value_raw_m"), r.get("value_clean_m"), r["label"],
         bool(r["provisional"]), r.get("confidence"), bool(r.get("repaired", False)), t)
        for r in rows
    ]
    if not data:
        return
    if isinstance(conn, PgConnection) and len(data) > 50:
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS _stg_clean (LIKE readings_clean) ON COMMIT DROP")
        conn.execute("TRUNCATE _stg_clean")
        _pg_copy(
            conn,
            "COPY _stg_clean(station_id, ts, value_raw_m, value_clean_m, label, provisional, confidence,"
            " repaired, updated_at) FROM STDIN",
            data,
        )
        conn.execute(
            "INSERT INTO readings_clean(station_id, ts, value_raw_m, value_clean_m, label, provisional,"
            " confidence, repaired, updated_at) SELECT station_id, ts, value_raw_m, value_clean_m, label,"
            " provisional, confidence, repaired, updated_at FROM _stg_clean ON CONFLICT(station_id, ts) DO UPDATE SET"
            " value_raw_m=EXCLUDED.value_raw_m, value_clean_m=EXCLUDED.value_clean_m, label=EXCLUDED.label,"
            " provisional=EXCLUDED.provisional, confidence=EXCLUDED.confidence, repaired=EXCLUDED.repaired,"
            " updated_at=EXCLUDED.updated_at"
        )
        return
    conn.executemany(
        "INSERT INTO readings_clean(station_id, ts, value_raw_m, value_clean_m, label, provisional, confidence,"
        " repaired, updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(station_id, ts) DO UPDATE SET"
        " value_raw_m=EXCLUDED.value_raw_m, value_clean_m=EXCLUDED.value_clean_m, label=EXCLUDED.label,"
        " provisional=EXCLUDED.provisional, confidence=EXCLUDED.confidence, repaired=EXCLUDED.repaired,"
        " updated_at=EXCLUDED.updated_at",
        data,
    )


def insert_qc_events(conn, rows: Iterable[dict]) -> None:
    t = now_iso()
    data = [
        (r["station_id"], r["ts"], r["layer"], r["label"], bool(r["provisional"]), r.get("confidence"),
         _j(r.get("why")), t)
        for r in rows
    ]
    if not data:
        return
    if isinstance(conn, PgConnection) and len(data) > 50:
        _pg_copy(
            conn,
            "COPY qc_events(station_id, ts, layer, label, provisional, confidence, why, created_at) FROM STDIN",
            data,
        )
        return
    conn.executemany(
        "INSERT INTO qc_events(station_id, ts, layer, label, provisional, confidence, why, created_at)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        data,
    )


def audit(conn, action: str, actor: str | None = None, entity: str | None = None,
          entity_id: str | None = None, details: Any = None) -> None:
    conn.execute(
        "INSERT INTO audit_log(ts, actor, action, entity, entity_id, details) VALUES (%s,%s,%s,%s,%s,%s)",
        (now_iso(), actor, action, entity, entity_id, _j(details)),
    )


def read_raw(conn, station_id: str | None = None) -> pd.DataFrame:
    q = "SELECT * FROM readings_raw" + (" WHERE station_id=%s" if station_id else "") + " ORDER BY id"
    return pd.read_sql_query(q, conn, params=(station_id,) if station_id else ())


def read_table(conn, table: str) -> pd.DataFrame:
    if table not in {"stations", "readings_raw", "readings_clean", "qc_events", "forecasts", "alerts",
                     "tickets", "officer_reports", "audit_log", "users", "readings_seasonal_raw",
                     "readings_seasonal_clean", "station_analytics", "alert_state", "translation_cache",
                     "atal_seasonal_levels", "vidarbha_stations"}:
        raise ValueError(table)
    return pd.read_sql_query(f"SELECT * FROM {table}", conn)


def load_vidarbha_station_series(conn, station: str, district: str | None = None) -> pd.DataFrame:
    """Retrieve 6-hourly Vidarbha telemetry from PostgreSQL in NeerSetu's normalized QC/analytics format."""
    # served from readings_raw + stations (the duplicate vidarbha_groundwater_6hourly table was dropped in 0005)
    sql = (
        "SELECT s.name AS station_id, r.ts::timestamptz AS timestamp, r.value_m AS water_level_m, "
        "s.lat, s.lon, s.district, (s.meta::json->>'rl_msl')::double precision AS rl_msl "
        "FROM readings_raw r JOIN stations s ON s.station_id=r.station_id "
        "WHERE r.source='vidarbha_csv' AND s.name=%s"
    )
    params: list[Any] = [station]
    if district:
        sql += " AND s.district=%s"
        params.append(district)
    sql += " ORDER BY r.ts"
    return pd.read_sql_query(sql, conn, params=tuple(params))


def duck_query(sql: str, conn: PgConnection, tables: Iterable[str]) -> pd.DataFrame:
    """Run analytical SQL in DuckDB over snapshots of the named PostgreSQL tables."""
    import duckdb

    d = duckdb.connect()
    for t in tables:
        d.register(t, read_table(conn, t))
    try:
        return d.execute(sql).df()
    finally:
        d.close()

