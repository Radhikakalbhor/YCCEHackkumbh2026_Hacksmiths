"""Weather backfill / refresh jobs (precompute everything the API serves).

    python -m backend.weather.jobs backfill [--skip-reanalysis] [--only reanalysis|imd|derived|forecast] [--dry-run]
    python -m backend.weather.jobs refresh [--dry-run]   # forecast + derived recompute (no long downloads)
    (run.ps1 weather-backfill / weather-refresh)

Daily history and forecast archives are written LOCALLY (Parquet under config.WEATHER["local_dir"], append-only).
Supabase receives only small aggregates (compact season aggregates, last-90-day weather_recent, latest forecast
issue, normals, indicators, snapshots); every Supabase write prints a size estimate first and is refused above
config.WEATHER["supabase_cap_mb"]. --dry-run prints the estimates and writes nothing to Supabase.
Each step degrades gracefully: an unreachable source is logged in weather_jobs and the rest continues."""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd

from backend import config, db
from backend.weather import cells as C
from backend.weather import indicators as I
from backend.weather import providers as P
from backend.weather import store

W = config.WEATHER
DRY = {"on": False}
DAILY_COLS = ["cell_id", "date", "variable", "value", "category", "source", "resolution", "fetched_at", "quality"]
FC_VARS = {"precipitation_sum": "rain_mm", "precipitation_probability_max": "rain_prob_pct",
           "temperature_2m_max": "tmax_c", "temperature_2m_min": "tmin_c", "et0_fao_evapotranspiration": "et0_mm"}


def log(msg: str) -> None:
    print(f"[weather] {msg}", flush=True)


class Job:
    def __init__(self, conn, name: str):
        self.conn, self.name, self.details = conn, name, {"steps": {}, "missing": []}
        self.id = None
        if DRY["on"]:
            return
        self.id = int(conn.execute("INSERT INTO weather_jobs(job, started_at, status) VALUES (?,?,?) RETURNING id",
                                   (name, db.now_iso(), "running")).fetchone()[0])
        conn.commit()

    def step(self, k, v):
        self.details["steps"][k] = v
        log(f"{k}: {v}")

    def missing(self, what):
        self.details["missing"].append(what)
        log(f"MISSING {what}")

    def done(self, status="ok"):
        if self.id is None:
            return
        self.conn.execute("UPDATE weather_jobs SET finished_at=?, status=?, details=? WHERE id=?",
                          (db.now_iso(), status, json.dumps(self.details, default=str), self.id))
        self.conn.commit()


def last_complete_year() -> int:
    t = pd.Timestamp.now()
    return t.year - 1


def imd_daily(cells_df: pd.DataFrame, years: list[int], job: Job, download: bool = True) -> pd.DataFrame:
    frames = []
    for var in ("rain", "tmax", "tmin"):
        if download:
            res = P.imd_download(var, years, log=lambda m: None)
            failed = [y for y, s in res.items() if s.startswith("failed")]
            if failed:
                job.missing(f"IMD {var} years {failed} (download failed after one retry)")
        f = P.imd_cells(var, years, cells_df)
        job.step(f"imd_{var}_rows", len(f))
        if len(f):
            frames.append(f.drop(columns=["grid_lat", "grid_lon"]))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=DAILY_COLS)


def store_daily(conn, df: pd.DataFrame, since: int) -> int:
    """Daily values -> LOCAL append-only history (existing keys kept). Returns rows added."""
    if df.empty:
        return 0
    d = df[pd.to_datetime(df.date).dt.year >= since].copy()
    if "fetched_at" not in d or d["fetched_at"].isna().all():
        d["fetched_at"] = db.now_iso()
    return store.local_append("weather_daily", d[DAILY_COLS], ["cell_id", "date", "variable"])


def push_recent(conn, job: Job) -> int:
    """Last RECENT_DAYS days per cell from local history -> weather_recent (Supabase), older rows pruned."""
    d = store.local_daily(start=(pd.Timestamp.now() - pd.Timedelta(days=4 * 365)).date().isoformat())
    if d.empty:
        job.missing("no local daily history for weather_recent")
        return 0
    src = store.source_ids(conn, d)
    w = store.recent_wide(d, src)
    have = conn.execute("SELECT COUNT(*) FROM weather_recent").fetchone()[0]
    if not store.guard(conn, "weather_recent", len(w), replaced_rows=have, dry_run=DRY["on"], log=log):
        conn.rollback()
        return 0
    cols = list(w.columns)
    n = store.write_chunked(conn, "weather_recent", w, cols, conflict="UPDATE", key=["cell_id", "date"])
    lo = w.groupby("cell_id")["date"].min()
    for cid, first in lo.items():
        conn.execute("DELETE FROM weather_recent WHERE cell_id=%s AND date < %s", (cid, first))
    conn.commit()
    job.step("weather_recent_rows", n)
    return n


def reanalysis(conn, cells_df: pd.DataFrame, job: Job, start: str, end: str) -> int:
    """Per cell: fetch, store immediately (resumable: cells already covered for [start, end] are skipped)."""
    have = store.local_daily(variables=["et0_mm"])
    have = have.groupby("cell_id").date.agg(a="min", b="max").reset_index() if len(have) else \
        pd.DataFrame(columns=["cell_id", "a", "b"])
    done = set(have[(pd.to_datetime(have.a) <= pd.Timestamp(start)) & (pd.to_datetime(have.b) >= pd.Timestamp(end))].cell_id)
    todo = cells_df[~cells_df.cell_id.isin(done)]
    job.step("reanalysis_cells_todo", f"{len(todo)} of {len(cells_df)} (resumed: {len(done)} already stored)")
    total = 0
    for k in range(len(todo)):
        df, fails = P.openmeteo_archive(todo.iloc[k:k + 1], start, end, batch=1, pause_s=W["archive_pause_s"],
                                        log=lambda m: None)
        for f in fails:
            job.missing(f"Open-Meteo archive: {f}")
        total += store_daily(conn, df, int(start[:4])) if len(df) else 0
        log(f"reanalysis cell {k + 1}/{len(todo)} stored (rows so far {total})")
    job.step("reanalysis_rows_inserted", total)
    return total


def load_daily(conn, since: int) -> pd.DataFrame:
    """Historical daily weather comes from the LOCAL store, never from Supabase."""
    return store.local_daily(start=f"{since}-01-01")


def derived(conn, daily: pd.DataFrame, job: Job, recompute_normals: bool) -> None:
    now = db.now_iso()
    daily = daily.copy()
    daily["date"] = pd.to_datetime(daily["date"])
    dup = int(daily.duplicated(["cell_id", "date", "variable"]).sum())
    if dup:
        job.step("duplicate_daily_rows_dropped", dup)
        daily = daily.drop_duplicates(["cell_id", "date", "variable"])
    years = sorted(daily.date.dt.year.unique().tolist())
    agg = I.season_aggregates(daily, years, now)
    if recompute_normals:                                  # full backfill only: keep the complete long form locally
        agg.to_parquet(store.local_path("weather_season_agg_long"), index=False)
    if len(agg) and not recompute_normals:
        # refresh: the first year's pre-monsoon interval starts before the local data -> never overwrite it
        agg = agg[agg.year > min(years)]
    if len(agg):
        src = store.source_ids(conn, agg)
        comp = store.to_compact(agg, src, now)
        have = conn.execute("SELECT COUNT(*) FROM weather_season_agg").fetchone()[0]
        if store.guard(conn, "weather_season_agg", len(comp), replaced_rows=have, dry_run=DRY["on"], log=log):
            n = store.write_chunked(conn, "weather_season_agg", comp, list(comp.columns), conflict="UPDATE",
                                    key=["cell_id", "year", "season"])
            job.step("season_agg_rows (compact)", n)
        else:
            conn.rollback()
    if recompute_normals:
        nm = I.normals(agg, W["normals_baseline"], now)
        if store.guard(conn, "climatology_normals", len(nm), replaced_rows=len(nm), dry_run=DRY["on"], log=log):
            store.write_chunked(conn, "climatology_normals", nm, list(nm.columns), conflict="UPDATE",
                                key=["cell_id", "season", "variable", "stat"])
        job.step("normals_rows", len(nm))
        lc = nm.groupby("variable").agg(n_years=("n_years", "max"), low=("low_confidence", "mean"))
        job.step("normals_baseline_years", lc.to_dict("index"))
    else:
        nm = store.read(conn, "SELECT * FROM climatology_normals")
    ind = I.current_indicators(daily[daily.date.dt.year >= W["daily_store_start"]], nm, agg, now)
    if store.guard(conn, "weather_indicators", len(ind), replaced_rows=len(ind), dry_run=DRY["on"], log=log):
        store.write_chunked(conn, "weather_indicators", ind, list(ind.columns), conflict="UPDATE",
                            key=["cell_id", "as_of", "indicator"])
        job.step("indicator_rows", len(ind))
    conn.commit()


def forecast(conn, cells_df: pd.DataFrame, job: Job) -> int:
    df, fails = P.openmeteo_forecast(cells_df, log=log)
    for f in fails:
        job.missing(f"Open-Meteo forecast: {f}")
    if df.empty:
        job.missing("forecast: no data (offline?) - API serves the last cached forecast")
        return 0
    issued = pd.Timestamp.now(tz="UTC").floor("h").isoformat()
    now = db.now_iso()
    rows = []
    for src, var in FC_VARS.items():
        if src not in df:
            job.missing(f"forecast variable {src}")
            continue
        v = pd.to_numeric(df[src], errors="coerce")
        cat = np.where(df.kind == "past_analysis", "forecast", "forecast")
        rows.append(pd.DataFrame({"cell_id": df.cell_id, "issued_at": issued, "date": df.date, "kind": df.kind,
                                  "variable": var, "value": v, "category": cat,
                                  "source": np.where(df.kind == "past_analysis",
                                                     f"Open-Meteo Forecast API past_days model analysis ({src})",
                                                     f"Open-Meteo Forecast API ({src})"),
                                  "resolution": "daily/model grid", "fetched_at": now,
                                  "quality": np.where(v.isna(), "MISSING", "OK")}))
    cur = df.drop_duplicates("cell_id")
    rows.append(pd.DataFrame({"cell_id": cur.cell_id, "issued_at": issued,
                              "date": pd.to_datetime(cur.current_time).dt.date, "kind": "current",
                              "variable": "current_temp_c", "value": pd.to_numeric(cur.current_temp_c, errors="coerce"),
                              "category": "forecast", "source": "Open-Meteo Forecast API current temperature_2m",
                              "resolution": "15-min/model grid", "fetched_at": now,
                              "quality": np.where(cur.current_temp_c.isna(), "MISSING", "OK")}))
    out = pd.concat(rows, ignore_index=True)
    store.local_append("weather_forecast", out, ["cell_id", "issued_at", "date", "variable"])   # full archive, local
    if not store.guard(conn, "weather_forecast", len(out), replaced_rows=len(out), dry_run=DRY["on"], log=log):
        return 0
    n = store.write_chunked(conn, "weather_forecast", out, list(out.columns))
    conn.execute("DELETE FROM weather_forecast WHERE issued_at < %s", (issued,))   # Supabase keeps the latest issue
    conn.commit()
    job.step("forecast_rows", n)
    return n


def _prov(df: pd.DataFrame) -> dict:
    if df.empty:
        return {}
    r = df.iloc[0]
    return {"category": r["category"], "source": r["source"], "resolution": r["resolution"],
            "fetched_at": str(df["fetched_at"].max()), "quality": "OK" if (df["quality"] == "OK").all() else
            ("PARTIAL" if (df["quality"] == "OK").any() else "MISSING")}


def _agg(v: pd.Series) -> dict | None:
    v = pd.to_numeric(v, errors="coerce").dropna()
    if v.empty:
        return None
    return {"mean": round(float(v.mean()), 2), "min": round(float(v.min()), 2), "max": round(float(v.max()), 2),
            "n_cells": int(len(v))}


def snapshots(conn, job: Job) -> None:
    """Precompute the Regional Weather Summary per district (+ ALL) and the provenance metadata."""
    now = db.now_iso()
    m = store.read(conn, "SELECT station_id, cell_id, district, dataset FROM weather_station_cell WHERE cell_id IS NOT NULL")
    last = conn.execute("SELECT MAX(issued_at) FROM weather_forecast").fetchone()[0]
    fc = store.read(conn, "SELECT * FROM weather_forecast WHERE issued_at=%s", (last,)) if last else pd.DataFrame()
    ind = store.read(conn, "SELECT * FROM weather_indicators "
                           "ORDER BY cell_id, indicator, as_of DESC").drop_duplicates(["cell_id", "indicator"])
    rows = []
    regions = {"ALL": m}
    regions.update({d: g for d, g in m.groupby("district") if d})
    for key, g in regions.items():
        cs = set(g.cell_id)
        out = {"region": key, "cells": len(cs), "stations": int(g.station_id.nunique()),
               "cached_as_of": last, "missing": []}
        if key == "ALL":
            out["districts"] = sorted(k for k in regions if k != "ALL")
        f = fc[fc.cell_id.isin(cs)] if len(fc) else fc
        if len(f):
            cur = f[f.variable == "current_temp_c"]
            out["current_temp_c"] = {"value": _agg(cur.value), "observed_at": str(cur.date.max()), **_prov(cur)}
            past = f[(f.kind == "past_analysis") & (f.variable == "rain_mm")].copy()
            past["date"] = pd.to_datetime(past["date"])
            if len(past):
                t = past.date.max()
                per = past.groupby("cell_id").apply(lambda x: pd.Series({
                    "r7": x[x.date > t - pd.Timedelta(days=7)].value.sum(min_count=7),
                    "r30": x[x.date > t - pd.Timedelta(days=30)].value.sum(min_count=30),
                    "dry": I.dry_run_ending(x.set_index("date").value.sort_index(), t)}), include_groups=False)
                out["recent"] = {"as_of": str(t.date()), "rain_7d_mm": _agg(per.r7), "rain_30d_mm": _agg(per.r30),
                                 "consecutive_dry_days": _agg(per.dry),
                                 "note": "model analysis of past days (Open-Meteo forecast API past_days), not gauge data",
                                 **_prov(past)}
            nxt = f[(f.kind.isin(["today", "forecast"])) & (f.variable.isin(["rain_mm", "rain_prob_pct", "tmax_c"]))]
            if len(nxt):
                daily = nxt.pivot_table(index="date", columns="variable", values="value", aggfunc="mean").reset_index()
                tot = nxt[nxt.variable == "rain_mm"].groupby("cell_id").value.sum(min_count=1)
                out["forecast_7d"] = {"rain_total_mm": _agg(tot), "days": _jsonable(daily), **_prov(nxt)}
        else:
            out["missing"].append("forecast cache empty")
        i = ind[ind.cell_id.isin(cs)]
        obs = {}
        for name, x in i.groupby("indicator"):
            obs[name] = {"value": _agg(x.value), "as_of": str(x.as_of.max()), "definition": x.definition.iloc[0], **_prov(x)}
        out["observed_indicators"] = obs
        if not obs:
            out["missing"].append("no observed indicators")
        rows.append(("summary", key, "weather_summary", out["cells"], json.dumps(out, default=str), now))
    srcs = store.local_summary()                      # coverage of the LOCAL daily history
    if srcs.empty:
        srcs = store.sources_table(conn)
    nm = store.read(conn, "SELECT variable, MIN(baseline_start) AS baseline_start, MAX(baseline_end) AS baseline_end, "
                          "MIN(n_years) AS min_years, MAX(n_years) AS max_years, "
                          "SUM(CASE WHEN low_confidence THEN 1 ELSE 0 END) AS low_confidence_rows, COUNT(*) AS rows, "
                          "MIN(source) AS source FROM climatology_normals GROUP BY 1 ORDER BY 1")
    meta = {"sources": _jsonable(srcs), "normals": _jsonable(nm),
            "forecast": {"source": "Open-Meteo Forecast API", "last_issued_at": last}}
    rows.append(("meta", "ALL", "provenance", None, json.dumps(meta, default=str), now))
    df = pd.DataFrame(rows, columns=["scope", "key", "analysis", "n", "payload", "computed_at"])
    if store.guard(conn, "weather_gw_analytics", len(df), replaced_rows=len(df), dry_run=DRY["on"], log=log):
        store.write_chunked(conn, "weather_gw_analytics", df, list(df.columns), conflict="UPDATE",
                            key=["scope", "key", "analysis"])
    conn.commit()
    job.step("snapshots", len(df))


def _jsonable(df: pd.DataFrame) -> list[dict]:
    return json.loads(df.to_json(orient="records", date_format="iso"))


def run(task: str, only: str | None = None, skip_reanalysis: bool = False,
        reanalysis_start: str = "2022-11-01", reanalysis_end: str = "2025-12-31", dry_run: bool = False) -> dict:
    DRY["on"] = dry_run
    conn = db.connect()
    store.init(conn)                    # weather tables only (never re-creates triggers on existing tables)
    job = Job(conn, f"weather-{task}" + (f":{only}" if only else ""))
    try:
        if not dry_run:
            C.assign(conn)
        job.step("coverage", C.coverage(conn))
        cdf = C.cells(conn)
        job.step("cells", len(cdf))
        if task == "backfill":
            imd = pd.DataFrame(columns=DAILY_COLS)
            if only in (None, "imd", "derived"):
                yrs = list(range(W["normals_baseline"][0], last_complete_year() + 1))
                imd = imd_daily(cdf, yrs, job, download=only != "derived")
                conn.reconnect()                # extraction is long and offline: the pooler drops idle sessions
                if only != "derived":
                    job.step("imd_daily_added_locally", store_daily(conn, imd, W["daily_store_start"]))
            if only == "reanalysis" or (only is None and not skip_reanalysis):
                reanalysis(conn, cdf, job, reanalysis_start, reanalysis_end)
            if only in (None, "derived", "imd"):
                rest = load_daily(conn, W["daily_store_start"])
                rest = rest[~rest.variable.isin(["rain_mm", "tmax_c", "tmin_c"])] if len(imd) else rest
                derived(conn, pd.concat([imd.drop(columns=["fetched_at"], errors="ignore"), rest], ignore_index=True),
                        job, recompute_normals=len(imd) > 0)
            if only in (None, "forecast"):
                forecast(conn, cdf, job)
            if only != "forecast":
                push_recent(conn, job)
            if only != "reanalysis":
                snapshots(conn, job)
        else:                                   # refresh
            forecast(conn, cdf, job)
            derived(conn, load_daily(conn, W["daily_store_start"]), job, recompute_normals=False)
            push_recent(conn, job)
            snapshots(conn, job)
        job.done("ok" if not job.details["missing"] else "partial")
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        job.details["error"] = f"{type(e).__name__}: {e}"[:300]
        job.done("failed")
        raise
    finally:
        conn.close()
    return job.details


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("task", choices=["backfill", "refresh"])
    ap.add_argument("--only", choices=["imd", "reanalysis", "derived", "forecast"])
    ap.add_argument("--skip-reanalysis", action="store_true")
    ap.add_argument("--reanalysis-start", default="2022-11-01")
    ap.add_argument("--reanalysis-end", default="2025-12-31")
    ap.add_argument("--dry-run", action="store_true", help="print Supabase size estimates, write nothing there")
    a = ap.parse_args()
    t0 = time.time()
    run(a.task, a.only, a.skip_reanalysis, a.reanalysis_start, a.reanalysis_end, a.dry_run)
    log(f"done in {time.time() - t0:.0f}s")
