"""Weather endpoints. All read small, indexed, paginated results precomputed by backend.weather.jobs / analytics;
no endpoint calls an external weather API. Every value is returned with its provenance (category, source,
resolution, fetched_at, quality); summaries carry a "cached_as_of" timestamp and stale flags.
RBAC: view_map for data endpoints (FIELD_OFFICER has no map access, so no weather access either);
view_metrics or view_forecasts for forecast-skill evaluations."""
from __future__ import annotations

import json

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException

from backend import config

PROV = ["category", "source", "resolution", "fetched_at", "quality"]


def _json_or_text(s):
    if not s:
        return None
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return {"note": str(s).strip(" |")}


def build(need, claims, _db, _records) -> APIRouter:
    r = APIRouter(prefix="/weather", tags=["weather"])

    def _cell_for(cn, station_id: str | None, cell_id: str | None) -> str:
        if cell_id:
            return cell_id
        if not station_id:
            raise HTTPException(422, "station_id or cell_id required")
        row = cn.execute("SELECT cell_id, location_kind, method FROM weather_station_cell WHERE station_id=?",
                         (station_id,)).fetchone()
        if row is None:
            raise HTTPException(404, f"station {station_id} has no weather mapping (unknown or excluded test station)")
        if row[0] is None:
            raise HTTPException(409, f"no location for {station_id}: {row[2]}")
        return row[0]

    def _stored(cn, scope: str, key: str, analysis: str):
        row = cn.execute("SELECT payload, computed_at, n FROM weather_gw_analytics WHERE scope=? AND key=? AND analysis=?",
                         (scope, key, analysis)).fetchone()
        if row is None:
            return None
        return {"payload": json.loads(row[0]), "computed_at": row[1], "n": row[2]}

    @r.get("/summary")
    async def summary(district: str | None = None, c: dict = Depends(need("view_map"))):
        """Regional Weather Summary card (precomputed snapshot)."""
        def q(cn):
            s = _stored(cn, "summary", district or "ALL", "weather_summary")
            if s is None:
                return {"available": False, "why": "weather refresh has not produced a summary for this region yet "
                                                   "(run.ps1 weather-refresh)", "district": district}
            out = s["payload"]
            out["available"] = True
            fc_at = out.get("cached_as_of")
            if fc_at:
                age_h = (pd.Timestamp.now(tz="UTC") - pd.Timestamp(fc_at)).total_seconds() / 3600
                out["forecast_age_hours"] = round(age_h, 1)
                out["forecast_stale"] = age_h > config.WEATHER["forecast_stale_hours"]
            return out
        return await _db(q)

    @r.get("/forecast")
    async def forecast(station_id: str | None = None, cell_id: str | None = None, c: dict = Depends(need("view_map"))):
        def q(cn):
            cid = _cell_for(cn, station_id, cell_id)
            last = cn.execute("SELECT MAX(issued_at) FROM weather_forecast WHERE cell_id=?", (cid,)).fetchone()[0]
            if last is None:
                return {"cell_id": cid, "available": False, "why": "no cached forecast for this cell"}
            df = pd.read_sql_query("SELECT date, kind, variable, value, " + ", ".join(PROV) + " FROM weather_forecast "
                                   "WHERE cell_id=%s AND issued_at=%s ORDER BY date, variable", cn, params=(cid, last))
            age_h = (pd.Timestamp.now(tz="UTC") - pd.Timestamp(last)).total_seconds() / 3600
            return {"cell_id": cid, "available": True, "cached_as_of": last, "age_hours": round(age_h, 1),
                    "stale": age_h > config.WEATHER["forecast_stale_hours"], "rows": _records(df)}
        return await _db(q)

    @r.get("/series")
    async def series(variable: str, station_id: str | None = None, cell_id: str | None = None,
                     start: str | None = None, end: str | None = None, limit: int = 1000, offset: int = 0,
                     c: dict = Depends(need("view_map"))):
        """Daily values. The last 90 days per cell come from Supabase (weather_recent); older history is read from
        the local Parquet store (DuckDB) when this server has it, else reported as unavailable."""
        from backend.weather import store

        def q(cn):
            cid = _cell_for(cn, station_id, cell_id)
            lim = min(max(limit, 1), 5000)
            lo = cn.execute("SELECT MIN(date) FROM weather_recent WHERE cell_id=?", (cid,)).fetchone()[0]
            use_recent = start is None or (lo is not None and str(start) >= str(lo))
            if use_recent:
                sql = "SELECT * FROM weather_recent WHERE cell_id=%s"
                p: list = [cid]
                if start:
                    sql += " AND date >= %s"
                    p.append(start)
                if end:
                    sql += " AND date <= %s"
                    p.append(end)
                rows = pd.read_sql_query(sql + " ORDER BY date", cn, params=tuple(p))
                df = store.recent_long(rows, store.sources_table(cn))
                df = df[df.variable == variable] if len(df) else df
                df = df.iloc[max(offset, 0):max(offset, 0) + lim + 1]
                origin = "supabase weather_recent (last %d days per cell)" % store.RECENT_DAYS
            else:
                df = store.local_daily([cid], start, end, [variable], limit=lim + 1, offset=max(offset, 0))
                if len(df):
                    df["date"] = df["date"].dt.strftime("%Y-%m-%d")
                origin = "local history (Parquet/DuckDB)" if store.local_path("weather_daily").exists() else \
                    "local history not available on this server"
            more = len(df) > lim
            df = df.iloc[:lim]
            cols = ["date", "variable", "value"] + PROV
            df = df[cols] if len(df) else pd.DataFrame(columns=cols)
            return {"cell_id": cid, "variable": variable, "rows": _records(df), "limit": lim, "offset": offset,
                    "next_offset": offset + lim if more else None, "origin": origin,
                    "missing_days": int((df["quality"] == "MISSING").sum()) if len(df) else 0}
        return await _db(q)

    @r.get("/season-agg")
    async def season_agg(station_id: str | None = None, cell_id: str | None = None, year: int | None = None,
                         season: str | None = None, variable: str | None = None, stat: str | None = None,
                         limit: int = 500, offset: int = 0, c: dict = Depends(need("view_map"))):
        """Compact per-cell season rows (station reads join through weather_station_cell), returned long with
        provenance from weather_sources and the 1991-2020 normal."""
        from backend.weather import store

        def q(cn):
            cid = _cell_for(cn, station_id, cell_id)
            sql = "SELECT * FROM weather_season_agg WHERE cell_id=%s"
            p: list = [cid]
            if year is not None:
                sql += " AND year=%s"
                p.append(year)
            if season is not None:
                sql += " AND season=%s"
                p.append(season)
            rows = pd.read_sql_query(sql + " ORDER BY year DESC, season", cn, params=tuple(p))
            df = store.from_compact(rows, store.sources_table(cn))
            if variable is not None:
                df = df[df.variable == variable]
            if stat is not None:
                df = df[df.stat == stat]
            nm = pd.read_sql_query("SELECT season, variable, stat, value AS normal, baseline_start, baseline_end, "
                                   "n_years AS normal_years, low_confidence AS normal_low_confidence "
                                   "FROM climatology_normals WHERE cell_id=%s", cn, params=(cid,))
            df = df.merge(nm, on=["season", "variable", "stat"], how="left") if len(df) else df
            lim = min(max(limit, 1), 2000)
            df = df.sort_values(["year", "season", "variable", "stat"], ascending=[False, True, True, True]) \
                .iloc[max(offset, 0):max(offset, 0) + lim] if len(df) else df
            if len(df):
                ok = df.normal.notna() & (df.normal != 0) & df.value.notna()
                df["anomaly_pct"] = None
                df.loc[ok, "anomaly_pct"] = (100 * (df.loc[ok, "value"] / df.loc[ok, "normal"] - 1)).round(1)
                df = df.drop(columns=["cell_id"])
            return {"cell_id": cid, "rows": _records(df), "limit": lim, "offset": offset,
                    "note": "window_* = nominal survey window; interval_* = weather between two surveys (pre: Dec-May,"
                            " post: Jun-Nov). Rainfall is not recharge; anomalies are proxy indicators."}
        return await _db(q)
    @r.get("/provenance")
    async def provenance(c: dict = Depends(need("view_map"))):
        def q(cn):
            meta =_stored(cn, "meta", "ALL", "provenance")
            cov = pd.read_sql_query("SELECT dataset, location_kind, COUNT(*) AS n FROM weather_station_cell "
                                    "GROUP BY 1, 2 ORDER BY 1, 2", cn)
            jobs = pd.read_sql_query("SELECT job, started_at, finished_at, status, details FROM weather_jobs "
                                     "ORDER BY id DESC LIMIT 5", cn)
            jobs["details"] = jobs["details"].map(_json_or_text)
            from backend.weather.indicators import DEFINITIONS
            from backend.weather import store
            reg = store.sources_table(cn)
            return {"sources": (meta or {}).get("payload", {}).get("sources", []), "source_registry": _records(reg),
                    "normals": (meta or {}).get("payload", {}).get("normals", []),
                    "coverage": _records(cov), "recent_jobs": _records(jobs), "definitions": DEFINITIONS,
                    "thresholds": {k: config.WEATHER[k] for k in ("dry_day_mm", "heat_day_c", "deficit_pct",
                                                                    "large_deficit_pct", "dry_spell_days", "stale_days")},
                    "notes": ["Rainfall is not recharge.",
                              "Drought-related outputs are proxy indicators, not IMD/CGWB drought assessments.",
                              "Atal seasonal wells have no location in the source data, so no weather is joined to them."],
                    "computed_at": (meta or {}).get("computed_at")}
        return await _db(q)

    @r.get("/analytics")
    async def analytics(analysis: str | None = None, scope: str = "all", key: str | None = None,
                        limit: int = 200, offset: int = 0, c: dict = Depends(need("view_map"))):
        def q(cn):
            sql = "SELECT scope, key, analysis, n, payload, computed_at FROM weather_gw_analytics WHERE scope=%s"
            p: list = [scope]
            if analysis:
                sql += " AND analysis=%s"
                p.append(analysis)
            if key:
                sql += " AND key=%s"
                p.append(key)
            sql += " AND scope NOT IN ('summary','meta') ORDER BY analysis, key LIMIT %s OFFSET %s"
            p += [min(max(limit, 1), 1000), max(offset, 0)]
            df = pd.read_sql_query(sql, cn, params=tuple(p))
            df["payload"] = df["payload"].map(json.loads)
            return {"rows": _records(df), "limit": limit, "offset": offset,
                    "note": "Rank correlations describe association, not causation; n < "
                            f"{config.WEATHER['min_n_corr']} is reported as insufficient."}
        return await _db(q)

    @r.get("/station/{station_id}")
    async def station(station_id: str, c: dict = Depends(need("view_map"))):
        """Weather evidence for one station: mapping, latest indicators, stored analytics and risk modifier."""
        def q(cn):
            m = cn.execute("SELECT * FROM weather_station_cell WHERE station_id=?", (station_id,)).fetchone()
            if m is None:
                raise HTTPException(404, f"station {station_id} has no weather mapping")
            m = dict(m)
            out = {"mapping": m}
            if m["cell_id"] is None:
                out["available"] = False
                out["why"] = m["method"]
                return out
            ind = pd.read_sql_query("SELECT indicator, as_of, value, definition, "
                                    + ", ".join(PROV) + " FROM weather_indicators WHERE cell_id=%s "
                                    "ORDER BY indicator, as_of DESC", cn, params=(m["cell_id"],)).drop_duplicates("indicator")
            out["indicators"] = _records(ind)
            for a in ("weather_stress", "rain_response_lag", "seasonal_weather_level"):
                s = _stored(cn, "station", station_id, a)
                out[a] = s and {**s["payload"], "computed_at": s["computed_at"]}
            out["available"] = True
            return out
        return await _db(q)

    @r.get("/skill")
    async def skill(c: dict = Depends(claims)):
        from backend.governance import auth
        if not (auth.can(c["role"], "view_metrics") or auth.can(c["role"], "view_forecasts")):
            raise HTTPException(403, f"role {c['role']} lacks view_metrics/view_forecasts")

        def q(cn):
            s = _stored(cn, "all", "ALL", "forecast_skill")
            return s or {"available": False, "why": "weather-vs-baseline evaluation has not run (run.ps1 weather-analytics)"}
        return await _db(q)

    return r

