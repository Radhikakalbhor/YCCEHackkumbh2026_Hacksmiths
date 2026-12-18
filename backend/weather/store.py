"""Weather tables (additive). The same DDL is applied by alembic revision 0003 (production) and by db.init_db
(temporary test schemas). Raw weather (weather_daily, weather_forecast) is append-only: inserts use
ON CONFLICT DO NOTHING, so a refresh never overwrites a stored value. Derived tables are recomputed by the jobs."""
from __future__ import annotations

import io

import pandas as pd

WEATHER_DDL = """
CREATE TABLE IF NOT EXISTS weather_station_cell (
  station_id TEXT PRIMARY KEY,
  dataset TEXT NOT NULL,
  location_kind TEXT NOT NULL,
  cell_id TEXT,
  cell_lat DOUBLE PRECISION, cell_lon DOUBLE PRECISION,
  station_lat DOUBLE PRECISION, station_lon DOUBLE PRECISION,
  district TEXT,
  method TEXT NOT NULL,
  assigned_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_wsc_cell ON weather_station_cell(cell_id);
CREATE INDEX IF NOT EXISTS ix_wsc_dataset ON weather_station_cell(dataset, location_kind);
CREATE TABLE IF NOT EXISTS weather_daily (
  cell_id TEXT NOT NULL,
  date DATE NOT NULL,
  variable TEXT NOT NULL,
  value DOUBLE PRECISION,
  category TEXT NOT NULL,
  source TEXT NOT NULL,
  resolution TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  quality TEXT NOT NULL,
  PRIMARY KEY (cell_id, date, variable)
);
CREATE INDEX IF NOT EXISTS ix_wd_var_date ON weather_daily(variable, date);
CREATE TABLE IF NOT EXISTS weather_forecast (
  cell_id TEXT NOT NULL,
  issued_at TEXT NOT NULL,
  date DATE NOT NULL,
  kind TEXT NOT NULL,
  variable TEXT NOT NULL,
  value DOUBLE PRECISION,
  category TEXT NOT NULL,
  source TEXT NOT NULL,
  resolution TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  quality TEXT NOT NULL,
  PRIMARY KEY (cell_id, issued_at, date, variable)
);
CREATE INDEX IF NOT EXISTS ix_wf_issued ON weather_forecast(issued_at);
CREATE TABLE IF NOT EXISTS weather_season_agg (
  cell_id TEXT NOT NULL,
  year INTEGER NOT NULL,
  season TEXT NOT NULL,
  variable TEXT NOT NULL,
  stat TEXT NOT NULL,
  value DOUBLE PRECISION,
  window_start DATE NOT NULL, window_end DATE NOT NULL,
  n_days INTEGER NOT NULL, n_expected INTEGER NOT NULL,
  category TEXT NOT NULL, source TEXT NOT NULL, resolution TEXT NOT NULL,
  fetched_at TEXT NOT NULL, quality TEXT NOT NULL,
  PRIMARY KEY (cell_id, year, season, variable, stat)
);
CREATE INDEX IF NOT EXISTS ix_wsa_cell_year_season ON weather_season_agg(cell_id, year, season);
CREATE TABLE IF NOT EXISTS climatology_normals (
  cell_id TEXT NOT NULL,
  season TEXT NOT NULL,
  variable TEXT NOT NULL,
  stat TEXT NOT NULL,
  value DOUBLE PRECISION,
  sd DOUBLE PRECISION,
  baseline_start INTEGER NOT NULL, baseline_end INTEGER NOT NULL,
  n_years INTEGER NOT NULL,
  low_confidence BOOLEAN NOT NULL,
  category TEXT NOT NULL, source TEXT NOT NULL, resolution TEXT NOT NULL,
  fetched_at TEXT NOT NULL, quality TEXT NOT NULL,
  PRIMARY KEY (cell_id, season, variable, stat)
);
CREATE TABLE IF NOT EXISTS weather_indicators (
  cell_id TEXT NOT NULL,
  as_of DATE NOT NULL,
  indicator TEXT NOT NULL,
  value DOUBLE PRECISION,
  definition TEXT NOT NULL,
  category TEXT NOT NULL, source TEXT NOT NULL, resolution TEXT NOT NULL,
  fetched_at TEXT NOT NULL, quality TEXT NOT NULL,
  PRIMARY KEY (cell_id, as_of, indicator)
);
CREATE INDEX IF NOT EXISTS ix_wi_asof ON weather_indicators(as_of);
CREATE TABLE IF NOT EXISTS weather_gw_analytics (
  scope TEXT NOT NULL,
  key TEXT NOT NULL,
  analysis TEXT NOT NULL,
  n INTEGER,
  payload TEXT NOT NULL,
  computed_at TEXT NOT NULL,
  PRIMARY KEY (scope, key, analysis)
);
CREATE INDEX IF NOT EXISTS ix_wga_analysis ON weather_gw_analytics(analysis, scope);
CREATE TABLE IF NOT EXISTS weather_jobs (
  id BIGSERIAL PRIMARY KEY,
  job TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,
  details TEXT
);
"""

# Stations created by test runs must never enter weather outputs.
TEST_PREFIXES = ("R31337_", "R4242_")
EXCLUDE_SQL = " AND ".join(f"station_id NOT LIKE '{p.replace('_', chr(92) + '_')}%%'" for p in TEST_PREFIXES)


def is_test_station(sid: str) -> bool:
    return str(sid).startswith(TEST_PREFIXES)


def init(conn) -> None:
    conn.executescript(WEATHER_DDL)
    conn.commit()


def _raw(conn):
    """Underlying psycopg connection (for COPY)."""
    return getattr(conn, "_conn", conn)


def copy_insert(conn, table: str, df: pd.DataFrame, cols: list[str], conflict: str = "DO NOTHING",
                key: list[str] | None = None) -> int:
    """Bulk insert via COPY into a temp table, then INSERT ... ON CONFLICT. Returns rows inserted/updated."""
    if df.empty:
        return 0
    raw = _raw(conn)
    tmp = f"_tmp_{table}"
    with raw.cursor() as cur:
        cur.execute(f"CREATE TEMP TABLE IF NOT EXISTS {tmp} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP")
        cur.execute(f"TRUNCATE {tmp}")
        with cur.copy(f"COPY {tmp} ({', '.join(cols)}) FROM STDIN") as cp:
            for row in df[cols].itertuples(index=False, name=None):
                cp.write_row([_py(v) for v in row])
        if conflict == "DO NOTHING":
            cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM {tmp} "
                        f"ON CONFLICT DO NOTHING")
        else:
            upd = ", ".join(f"{c}=EXCLUDED.{c}" for c in cols if c not in key)
            cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM {tmp} "
                        f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET {upd}")
        n = cur.rowcount
        cur.execute(f"DROP TABLE IF EXISTS {tmp}")
    return n


def _py(v):
    """COPY-safe python value: NaN/NA -> NULL, numpy scalars -> python, integral floats stay exact for INT columns."""
    if v is None or v is pd.NA or v is pd.NaT:
        return None
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):
        v = v.item()
    if isinstance(v, float):
        if v != v:
            return None
        return int(v) if v.is_integer() and abs(v) < 2**53 else v      # "2" is valid for INT and DOUBLE columns
    return v


def read(conn, sql: str, params=()) -> pd.DataFrame:
    return pd.read_sql_query(sql, conn, params=params)
