"""Weather storage.

Supabase (small, capped): weather_sources (provenance text once per source), compact weather_season_agg (one row
per cell x year x season, numeric columns + smallint source ids), weather_recent (last RECENT_DAYS days per cell, wide),
weather_forecast (latest issue only), climatology_normals, weather_indicators, weather_station_cell,
weather_gw_analytics (precomputed results), weather_jobs. Everything else lives LOCALLY (gitignored Parquet under
config.WEATHER["local_dir"], queried with DuckDB): full daily history and forecast archive.

The same DDL is applied by db.init_db (temporary test schemas); alembic 0004 converts the 0003 layout.
Local daily history is append-only (existing keys are never overwritten). Every Supabase write is preceded by a
size estimate and refused when the weather tables would exceed config.WEATHER["supabase_cap_mb"]."""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd

from backend import config

RECENT_DAYS = 90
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
CREATE TABLE IF NOT EXISTS weather_sources (
  source_id SMALLINT PRIMARY KEY,
  variable TEXT NOT NULL,
  category TEXT NOT NULL,
  source TEXT NOT NULL,
  resolution TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  UNIQUE (variable, category, source, resolution)
);
CREATE TABLE IF NOT EXISTS weather_recent (
  cell_id TEXT NOT NULL,
  date DATE NOT NULL,
  rain_mm REAL, tmax_c REAL, tmin_c REAL, et0_mm REAL, soil_moisture_0_7cm REAL,
  src_rain SMALLINT, src_tmax SMALLINT, src_tmin SMALLINT, src_et0 SMALLINT, src_sm SMALLINT,
  flags TEXT,
  PRIMARY KEY (cell_id, date)
);
CREATE TABLE IF NOT EXISTS weather_season_agg (
  cell_id TEXT NOT NULL,
  year SMALLINT NOT NULL,
  season TEXT NOT NULL,
  rain_w_sum REAL, rain_w_dry REAL, rain_w_cdd REAL, rain_i_sum REAL, rain_i_dry REAL, rain_i_cdd REAL,
  tmax_w_mean REAL, tmax_w_max REAL, tmax_w_heat REAL, tmax_i_mean REAL, tmax_i_max REAL, tmax_i_heat REAL,
  tmin_w_mean REAL, tmin_i_mean REAL, et0_w_sum REAL, et0_i_sum REAL, sm_w_mean REAL, sm_i_mean REAL,
  nd_rain_w SMALLINT, nd_rain_i SMALLINT, nd_tmax_w SMALLINT, nd_tmax_i SMALLINT, nd_tmin_w SMALLINT,
  nd_tmin_i SMALLINT, nd_et0_w SMALLINT, nd_et0_i SMALLINT, nd_sm_w SMALLINT, nd_sm_i SMALLINT,
  src_rain SMALLINT, src_tmax SMALLINT, src_tmin SMALLINT, src_et0 SMALLINT, src_sm SMALLINT,
  computed_at TEXT NOT NULL,
  PRIMARY KEY (cell_id, year, season)
);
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
WEATHER_TABLES = ["weather_station_cell", "weather_sources", "weather_recent", "weather_season_agg", "weather_forecast",
                  "climatology_normals", "weather_indicators", "weather_gw_analytics", "weather_jobs"]

# compact season-agg columns <-> (variable, kind, stat) of the long form produced by indicators.season_aggregates
VARS = {"rain_mm": "rain", "tmax_c": "tmax", "tmin_c": "tmin", "et0_mm": "et0", "soil_moisture_0_7cm": "sm"}
STAT_COLS = {
    ("rain_mm", "sum"): "sum", ("rain_mm", "dry_days"): "dry", ("rain_mm", "max_dry_spell"): "cdd",
    ("tmax_c", "mean"): "mean", ("tmax_c", "max"): "max", ("tmax_c", "heat_days"): "heat",
    ("tmin_c", "mean"): "mean", ("et0_mm", "sum"): "sum", ("soil_moisture_0_7cm", "mean"): "mean"}
KIND = {"window": "w", "interval": "i"}
RECENT_COLS = {"rain_mm": "src_rain", "tmax_c": "src_tmax", "tmin_c": "src_tmin", "et0_mm": "src_et0",
               "soil_moisture_0_7cm": "src_sm"}
SRC_COL = {v: f"src_{a}" for v, a in VARS.items()}
# conservative on-disk bytes per row (tuple + index) used for the pre-write size estimate
ROW_BYTES = {"weather_recent": 120, "weather_season_agg": 260, "weather_forecast": 380, "climatology_normals": 330,
             "weather_indicators": 330, "weather_station_cell": 560, "weather_gw_analytics": 4000}

# Stations created by test runs must never enter weather outputs.
TEST_PREFIXES = ("R31337_", "R4242_")
EXCLUDE_SQL = " AND ".join(f"station_id NOT LIKE '{p.replace('_', chr(92) + '_')}%%'" for p in TEST_PREFIXES)


def is_test_station(sid: str) -> bool:
    return str(sid).startswith(TEST_PREFIXES)


def init(conn) -> None:
    from backend import db

    ddl_sql = WEATHER_DDL if isinstance(conn, db.PgConnection) else WEATHER_DDL.replace(
        "BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    conn.executescript(ddl_sql)
    conn.commit()


# ------------------------------------------------------------------ bulk writes (chunked, retried by callers)
CHUNK = 10_000


def _raw(conn):
    """Underlying psycopg connection (for COPY)."""
    return getattr(conn, "_conn", conn)


def copy_insert(conn, table: str, df: pd.DataFrame, cols: list[str], conflict: str = "DO NOTHING",
                key: list[str] | None = None) -> int:
    """Bulk insert via COPY into a temp table, then INSERT ... ON CONFLICT. Returns rows inserted/updated."""
    if df.empty:
        return 0
    if len(df) > CHUNK:                       # keep each statement well under the server's statement timeout
        return sum(copy_insert(conn, table, df.iloc[i:i + CHUNK], cols, conflict, key) for i in range(0, len(df), CHUNK))
    from backend import db

    if not isinstance(conn, db.PgConnection):
        rows = [[_py(v) for v in row] for row in df[cols].itertuples(index=False, name=None)]
        qs = ", ".join(["%s"] * len(cols))
        if conflict == "DO NOTHING":
            sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({qs}) ON CONFLICT DO NOTHING"
        else:
            upd = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in key)
            sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({qs}) ON CONFLICT ({', '.join(key)}) DO UPDATE SET {upd}"
        cur = conn.executemany(sql, rows)
        return max(int(cur.rowcount or 0), 0)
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


def write_chunked(conn, table: str, df: pd.DataFrame, cols: list[str], conflict: str = "DO NOTHING",
                  key: list[str] | None = None) -> int:
    """Committed chunks with one reconnect+retry each (resumable for DO NOTHING / idempotent upserts)."""
    n = 0
    for i in range(0, len(df), CHUNK):
        part = df.iloc[i:i + CHUNK]
        for attempt in (0, 1):
            try:
                n += copy_insert(conn, table, part, cols, conflict, key)
                conn.commit()
                break
            except Exception:  # noqa: BLE001
                if attempt:
                    raise
                conn.reconnect()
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


# ------------------------------------------------------------------ size cap
class SizeCapExceeded(RuntimeError):
    pass


def weather_bytes(conn) -> int:
    from backend import db

    tot = 0
    if not isinstance(conn, db.PgConnection):
        for t in WEATHER_TABLES:
            try:
                r = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()
                tot += int(r[0] or 0) * ROW_BYTES.get(t, 400)
            except Exception:
                pass
        return tot
    for t in WEATHER_TABLES:
        r = conn.execute("SELECT CASE WHEN to_regclass(%s) IS NULL THEN 0 ELSE pg_total_relation_size(to_regclass(%s)) END",
                         (t, t)).fetchone()
        tot += int(r[0] or 0)
    return tot


def guard(conn, table: str, new_rows: int, replaced_rows: int = 0, dry_run: bool = False, log=print) -> bool:
    """Print the size estimate BEFORE writing; refuse when the weather total would exceed the cap.
    Returns False in dry-run mode (caller skips the write)."""
    cap = float(config.WEATHER["supabase_cap_mb"]) * 2**20
    cur = weather_bytes(conn)
    est = max(new_rows - replaced_rows, 0) * ROW_BYTES.get(table, 400)
    msg = (f"size estimate {table}: +{new_rows} rows (~{est / 2**20:.2f} MB net) -> weather total "
           f"~{(cur + est) / 2**20:.2f} MB of cap {cap / 2**20:.0f} MB")
    log(("[dry-run] " if dry_run else "") + msg)
    if cur + est > cap:
        raise SizeCapExceeded(msg + " - refused (raise WEATHER['supabase_cap_mb'] or reduce scope)")
    return not dry_run


# ------------------------------------------------------------------ provenance source registry
def source_ids(conn, df: pd.DataFrame) -> dict[tuple, int]:
    """Register distinct (variable, category, source, resolution) once; returns key -> smallint id."""
    keys = df[["variable", "category", "source", "resolution"]].drop_duplicates()
    fetched = df["fetched_at"].max() if "fetched_at" in df else None
    have = read(conn, "SELECT source_id, variable, category, source, resolution FROM weather_sources")
    m = {tuple(r[1:]): int(r[0]) for r in have.itertuples(index=False)}
    nxt = (max(m.values()) + 1) if m else 1
    for k in keys.itertuples(index=False, name=None):
        if k in m:
            if fetched:
                from backend import db

                fn = "GREATEST" if isinstance(conn, db.PgConnection) else "MAX"
                conn.execute(f"UPDATE weather_sources SET fetched_at={fn}(fetched_at, %s) WHERE source_id=%s",
                             (str(fetched), m[k]))
            continue
        conn.execute("INSERT INTO weather_sources(source_id, variable, category, source, resolution, fetched_at) "
                     "VALUES (%s,%s,%s,%s,%s,%s)", (nxt, *k, str(fetched or "")))
        m[k] = nxt
        nxt += 1
    return m


def sources_table(conn) -> pd.DataFrame:
    return read(conn, "SELECT source_id, variable, category, source, resolution, fetched_at FROM weather_sources")


# ------------------------------------------------------------------ compact season aggregates
def to_compact(agg: pd.DataFrame, src: dict[tuple, int], computed_at: str) -> pd.DataFrame:
    """Long season aggregates -> one row per (cell_id, year, season)."""
    if agg.empty:
        return pd.DataFrame()
    a = agg.copy()
    a["kind"], a["st"] = a["stat"].str.split("_", n=1).str[0], a["stat"].str.split("_", n=1).str[1]
    a["col"] = [f"{VARS[v]}_{KIND[k]}_{STAT_COLS[(v, s)]}" if (v, s) in STAT_COLS and v in VARS else None
                for v, k, s in zip(a.variable, a.kind, a.st)]
    a = a[a.col.notna()]
    vals = a.pivot_table(index=["cell_id", "year", "season"], columns="col", values="value", aggfunc="first", dropna=False)
    a["ndcol"] = "nd_" + a.variable.map(VARS) + "_" + a.kind.map(KIND)
    nd = a.drop_duplicates(["cell_id", "year", "season", "ndcol"]).pivot_table(
        index=["cell_id", "year", "season"], columns="ndcol", values="n_days", aggfunc="first")
    a["sid"] = [src.get(k) for k in zip(a.variable, a.category, a.source, a.resolution)]
    a["srccol"] = a.variable.map(SRC_COL)
    sc = a.drop_duplicates(["cell_id", "year", "season", "srccol"]).pivot_table(
        index=["cell_id", "year", "season"], columns="srccol", values="sid", aggfunc="first")
    out = vals.join(nd, how="outer").join(sc, how="outer").reset_index()
    out["computed_at"] = computed_at
    return out


def from_compact(rows: pd.DataFrame, sources: pd.DataFrame) -> pd.DataFrame:
    """Compact rows -> long rows (cell_id, year, season, variable, stat, value, window_start, window_end, n_days,
    n_expected, category, source, resolution, fetched_at, quality). Quality is derived from coverage exactly as when
    the value was computed: OK = all days, PARTIAL >= 90%, MISSING otherwise (value NULL)."""
    from backend.weather import indicators as I
    if rows is None or rows.empty:
        return pd.DataFrame(columns=["cell_id", "year", "season", "variable", "stat", "value", "window_start",
                                     "window_end", "n_days", "n_expected", "category", "source", "resolution",
                                     "fetched_at", "quality"])
    sm = sources.set_index("source_id") if len(sources) else pd.DataFrame()
    out = []
    for r in rows.to_dict("records"):
        y, sea = int(r["year"]), r["season"]
        periods = {"window": I.window(y, sea)}
        iv = I.interval(y, sea)
        if iv:
            periods["interval"] = iv
        for (var, st), short in STAT_COLS.items():
            a = VARS[var]
            sid = r.get(f"src_{a}")
            for kind, (ws, we) in periods.items():
                col = f"{a}_{KIND[kind]}_{short}"
                nd = r.get(f"nd_{a}_{KIND[kind]}")
                if col not in r or (pd.isna(r.get(col)) and (nd is None or pd.isna(nd))):
                    continue
                n_exp = (we - ws).days + 1
                ndi = 0 if nd is None or pd.isna(nd) else int(nd)
                q = "OK" if ndi == n_exp else ("PARTIAL" if ndi >= 0.9 * n_exp else "MISSING")
                p = sm.loc[int(sid)] if sid is not None and not pd.isna(sid) and int(sid) in sm.index else None
                v = r.get(col)
                out.append({"cell_id": r["cell_id"], "year": y, "season": sea, "variable": var, "stat": f"{kind}_{st}",
                            "value": None if v is None or pd.isna(v) else float(v),
                            "window_start": ws.date().isoformat(), "window_end": we.date().isoformat(),
                            "n_days": ndi, "n_expected": n_exp,
                            "category": None if p is None else p.category, "source": None if p is None else p.source,
                            "resolution": None if p is None else p.resolution,
                            "fetched_at": None if p is None else p.fetched_at, "quality": q})
    return pd.DataFrame(out)


def recent_wide(daily: pd.DataFrame, src: dict[tuple, int], days: int = RECENT_DAYS) -> pd.DataFrame:
    """Last `days` days per cell (ending at the cell's latest date) in the wide weather_recent layout."""
    if daily.empty:
        return pd.DataFrame()
    d = daily.copy()
    d["date"] = pd.to_datetime(d["date"])
    last = d.groupby("cell_id")["date"].transform("max")
    d = d[d["date"] > last - pd.Timedelta(days=days)]
    d = d[d.variable.isin(RECENT_COLS)]
    w = d.pivot_table(index=["cell_id", "date"], columns="variable", values="value", aggfunc="first", dropna=False)
    d["sid"] = [src.get(k) for k in zip(d.variable, d.category, d.source, d.resolution)]
    s = d.pivot_table(index=["cell_id", "date"], columns="variable", values="sid", aggfunc="first")
    s.columns = [RECENT_COLS[c] for c in s.columns]
    out = w.join(s, how="outer").reset_index()
    fl = d[d["quality"] == "PARTIAL"] if "quality" in d else d.iloc[:0]
    flags = fl.groupby(["cell_id", "date"]).variable.apply(lambda x: ",".join(f"{v}:PARTIAL" for v in x))
    out = out.merge(flags.rename("flags").reset_index(), on=["cell_id", "date"], how="left")
    for c in list(RECENT_COLS) + list(RECENT_COLS.values()) + ["flags"]:
        if c not in out:
            out[c] = None
    out["date"] = out["date"].dt.date
    return out


def recent_long(rows: pd.DataFrame, sources: pd.DataFrame) -> pd.DataFrame:
    """weather_recent rows -> long rows with provenance (NULL value -> quality MISSING)."""
    sm = sources.set_index("source_id") if len(sources) else pd.DataFrame()
    out = []
    for r in rows.to_dict("records"):
        flags = r.get("flags") or ""
        for var, scol in RECENT_COLS.items():
            sid = r.get(scol)
            if sid is None or pd.isna(sid):
                continue
            p = sm.loc[int(sid)] if int(sid) in sm.index else None
            v = r.get(var)
            q = "MISSING" if v is None or pd.isna(v) else ("PARTIAL" if f"{var}:PARTIAL" in flags else "OK")
            out.append({"cell_id": r["cell_id"], "date": str(r["date"])[:10], "variable": var,
                        "value": None if v is None or pd.isna(v) else float(v),
                        "category": None if p is None else p.category, "source": None if p is None else p.source,
                        "resolution": None if p is None else p.resolution,
                        "fetched_at": None if p is None else p.fetched_at, "quality": q})
    return pd.DataFrame(out)


# ------------------------------------------------------------------ local history (Parquet + DuckDB)
def local_dir() -> Path:
    p = Path(os.environ.get("NEERSETU_WEATHER_LOCAL") or config.WEATHER["local_dir"])
    p.mkdir(parents=True, exist_ok=True)
    return p


def local_path(name: str) -> Path:
    return local_dir() / f"{name}.parquet"


def local_append(name: str, df: pd.DataFrame, key: list[str]) -> int:
    """Append-only merge into a local Parquet file: existing keys are kept as they are. Returns rows added."""
    if df.empty:
        return 0
    p = local_path(name)
    new = df.copy()
    if "date" in new:
        new["date"] = pd.to_datetime(new["date"])
    if p.exists():
        old = pd.read_parquet(p)
        merged = pd.concat([old, new], ignore_index=True).drop_duplicates(key, keep="first")
        added = len(merged) - len(old)
    else:
        merged, added = new.drop_duplicates(key, keep="first"), None
    tmp = p.with_suffix(".tmp.parquet")
    merged.to_parquet(tmp, index=False)
    os.replace(tmp, p)
    return int(added if added is not None else len(merged))


def local_daily(cells: list[str] | None = None, start: str | None = None, end: str | None = None,
                variables: list[str] | None = None, limit: int | None = None, offset: int = 0) -> pd.DataFrame:
    """Query the local daily history with DuckDB (empty frame when no local history exists)."""
    p = local_path("weather_daily")
    cols = ["cell_id", "date", "variable", "value", "category", "source", "resolution", "fetched_at", "quality"]
    if not p.exists():
        return pd.DataFrame(columns=cols)
    import duckdb
    where, params = [], []
    if cells is not None:
        if not cells:
            return pd.DataFrame(columns=cols)
        where.append(f"cell_id IN ({','.join('?' * len(cells))})")
        params += list(cells)
    if variables:
        where.append(f"variable IN ({','.join('?' * len(variables))})")
        params += list(variables)
    if start:
        where.append("date >= CAST(? AS DATE)")
        params.append(start)
    if end:
        where.append("date <= CAST(? AS DATE)")
        params.append(end)
    sql = f"SELECT {', '.join(cols)} FROM read_parquet(?)" + (" WHERE " + " AND ".join(where) if where else "")
    sql += " ORDER BY cell_id, variable, date"
    if limit is not None:
        sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"
    with duckdb.connect() as con:
        df = con.execute(sql, [str(p), *params]).df()
    df["date"] = pd.to_datetime(df["date"])
    return df


def local_summary() -> pd.DataFrame:
    p = local_path("weather_daily")
    if not p.exists():
        return pd.DataFrame()
    import duckdb
    with duckdb.connect() as con:
        return con.execute(
            "SELECT variable, category, source, resolution, CAST(MIN(date) AS VARCHAR) AS first_date, "
            "CAST(MAX(date) AS VARCHAR) AS last_date, MAX(fetched_at) AS fetched_at, COUNT(DISTINCT cell_id) AS cells, "
            "SUM(CASE WHEN quality='MISSING' THEN 1 ELSE 0 END) AS missing_days, COUNT(*) AS rows "
            "FROM read_parquet(?) GROUP BY 1, 2, 3, 4 ORDER BY 1", [str(p)]).df()


def _nan_to_none(df: pd.DataFrame) -> pd.DataFrame:
    return df.replace({np.nan: None})
