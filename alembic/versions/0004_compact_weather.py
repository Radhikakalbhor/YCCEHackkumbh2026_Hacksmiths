"""Compact weather storage: weather_sources lookup, per-cell compact weather_season_agg, weather_recent (last 90
days per cell); drops the 0003 long tables weather_daily and weather_season_agg after verification.

Safety: before dropping anything the migration checks that the local Parquet export of each dropped table exists
and has exactly the same row count (data/weather_local/<table>.parquet, or NEERSETU_WEATHER_LOCAL). Everything runs
in one transaction (PostgreSQL transactional DDL): any failed check rolls the whole conversion back.

Revision ID: 0004_compact_weather
Revises: 0003_weather_tables
Create Date: 2026-12-19
"""
from __future__ import annotations

import os
from pathlib import Path

from alembic import op

revision = "0004_compact_weather"
down_revision = "0003_weather_tables"
branch_labels = None
depends_on = None

COMPACT_COLS = {  # new column -> (variable, old stat)
    "rain_w_sum": ("rain_mm", "window_sum"), "rain_w_dry": ("rain_mm", "window_dry_days"),
    "rain_w_cdd": ("rain_mm", "window_max_dry_spell"), "rain_i_sum": ("rain_mm", "interval_sum"),
    "rain_i_dry": ("rain_mm", "interval_dry_days"), "rain_i_cdd": ("rain_mm", "interval_max_dry_spell"),
    "tmax_w_mean": ("tmax_c", "window_mean"), "tmax_w_max": ("tmax_c", "window_max"),
    "tmax_w_heat": ("tmax_c", "window_heat_days"), "tmax_i_mean": ("tmax_c", "interval_mean"),
    "tmax_i_max": ("tmax_c", "interval_max"), "tmax_i_heat": ("tmax_c", "interval_heat_days"),
    "tmin_w_mean": ("tmin_c", "window_mean"), "tmin_i_mean": ("tmin_c", "interval_mean"),
    "et0_w_sum": ("et0_mm", "window_sum"), "et0_i_sum": ("et0_mm", "interval_sum"),
    "sm_w_mean": ("soil_moisture_0_7cm", "window_mean"), "sm_i_mean": ("soil_moisture_0_7cm", "interval_mean"),
}
ND = {"rain": "rain_mm", "tmax": "tmax_c", "tmin": "tmin_c", "et0": "et0_mm", "sm": "soil_moisture_0_7cm"}


def _local_rows(table: str) -> int | None:
    import pyarrow.parquet as pq
    root = Path(os.environ.get("NEERSETU_WEATHER_LOCAL") or Path(__file__).resolve().parents[2] / "data" / "weather_local")
    p = root / f"{table}.parquet"
    return pq.ParquetFile(p).metadata.num_rows if p.exists() else None


def upgrade() -> None:
    from backend.weather.store import WEATHER_DDL
    bind = op.get_bind()
    one = lambda sql: bind.exec_driver_sql(sql).scalar()  # noqa: E731
    run = bind.exec_driver_sql                            # raw SQL: no ':' bind parsing; literal % must be written %%
    has_daily = one("SELECT to_regclass('public.weather_daily') IS NOT NULL")
    old_agg = one("SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() "
                  "AND table_name='weather_season_agg' AND column_name='variable')")
    if old_agg:
        run("ALTER TABLE weather_season_agg RENAME TO weather_season_agg_long_old")
        run("ALTER INDEX IF EXISTS weather_season_agg_pkey RENAME TO weather_season_agg_long_old_pkey")
        run("DROP INDEX IF EXISTS ix_wsa_cell_year_season")
    run(WEATHER_DDL)                                   # creates weather_sources, weather_recent, compact agg
    if not (has_daily or old_agg):
        return
    src_union = []
    if has_daily:
        src_union.append("SELECT variable, category, source, resolution, fetched_at FROM weather_daily")
    if old_agg:
        src_union.append("SELECT variable, category, source, resolution, fetched_at FROM weather_season_agg_long_old")
    run(f"""
        INSERT INTO weather_sources(source_id, variable, category, source, resolution, fetched_at)
        SELECT (COALESCE((SELECT MAX(source_id) FROM weather_sources), 0)
                + ROW_NUMBER() OVER (ORDER BY variable, source, resolution))::smallint,
               variable, category, source, resolution, MAX(fetched_at)
        FROM ({' UNION ALL '.join(src_union)}) x
        WHERE NOT EXISTS (SELECT 1 FROM weather_sources s WHERE s.variable=x.variable AND s.category=x.category
                          AND s.source=x.source AND s.resolution=x.resolution)
        GROUP BY variable, category, source, resolution""")
    if old_agg:
        vals = ",\n".join(f"MAX(a.value) FILTER (WHERE a.variable='{v}' AND a.stat='{st}') AS {c}"
                          for c, (v, st) in COMPACT_COLS.items())
        nds = ",\n".join(f"MAX(a.n_days) FILTER (WHERE a.variable='{v}' AND a.stat LIKE '{k}%%') AS nd_{a}_{k[0]}"
                         for a, v in ND.items() for k in ("window", "interval"))
        srcs = ",\n".join(f"MAX(s.source_id) FILTER (WHERE a.variable='{v}') AS src_{a}" for a, v in ND.items())
        nd_cols = ", ".join(f"nd_{a}_{k}" for a in ND for k in ("w", "i"))
        src_cols = ", ".join(f"src_{a}" for a in ND)
        run(f"""
            INSERT INTO weather_season_agg (cell_id, year, season, {', '.join(COMPACT_COLS)}, {nd_cols}, {src_cols}, computed_at)
            SELECT a.cell_id, a.year, a.season, {vals}, {nds}, {srcs}, MAX(a.fetched_at)
            FROM weather_season_agg_long_old a
            LEFT JOIN weather_sources s ON s.variable=a.variable AND s.category=a.category AND s.source=a.source
                 AND s.resolution=a.resolution
            GROUP BY a.cell_id, a.year, a.season""")
        n_new = one("SELECT COUNT(*) FROM weather_season_agg")
        n_keys = one("SELECT COUNT(*) FROM (SELECT DISTINCT cell_id, year, season FROM weather_season_agg_long_old) k")
        s_old = one("SELECT COALESCE(ROUND(SUM(value)::numeric, 0), 0) FROM weather_season_agg_long_old "
                    "WHERE variable='rain_mm' AND stat='interval_sum'")
        s_new = one("SELECT COALESCE(ROUND(SUM(rain_i_sum)::numeric, 0), 0) FROM weather_season_agg")
        n_old = one("SELECT COUNT(*) FROM weather_season_agg_long_old")
        local = _local_rows("weather_season_agg")
        if n_new != n_keys or abs(float(s_old) - float(s_new)) > max(1.0, 1e-5 * abs(float(s_old))) or local != n_old:
            raise RuntimeError(f"season-agg verification failed: compact={n_new} keys={n_keys} "
                               f"rain_sum old={s_old} new={s_new} local_parquet={local} table={n_old}")
        run("DROP TABLE weather_season_agg_long_old")
    if has_daily:
        recent = ",\n".join(f"MAX(d.value) FILTER (WHERE d.variable='{v}') AS {v}" for v in
                            ("rain_mm", "tmax_c", "tmin_c", "et0_mm", "soil_moisture_0_7cm"))
        rsrc = ",\n".join(f"MAX(s.source_id) FILTER (WHERE d.variable='{v}') AS src_{a}" for a, v in ND.items())
        run(f"""
            INSERT INTO weather_recent(cell_id, date, rain_mm, tmax_c, tmin_c, et0_mm, soil_moisture_0_7cm,
                                       src_rain, src_tmax, src_tmin, src_et0, src_sm, flags)
            SELECT d.cell_id, d.date, {recent}, {rsrc},
                   STRING_AGG(CASE WHEN d.quality='PARTIAL' THEN d.variable || ':PARTIAL' END, ',')
            FROM weather_daily d
            JOIN (SELECT cell_id, MAX(date) AS mx FROM weather_daily GROUP BY cell_id) m ON m.cell_id=d.cell_id
            LEFT JOIN weather_sources s ON s.variable=d.variable AND s.category=d.category AND s.source=d.source
                 AND s.resolution=d.resolution
            WHERE d.date > m.mx - 90
            GROUP BY d.cell_id, d.date
            ON CONFLICT (cell_id, date) DO NOTHING""")
        c_new = one("SELECT COUNT(DISTINCT cell_id) FROM weather_recent")
        c_old = one("SELECT COUNT(DISTINCT cell_id) FROM weather_daily")
        n_old = one("SELECT COUNT(*) FROM weather_daily")
        local = _local_rows("weather_daily")
        if c_new != c_old or local != n_old:
            raise RuntimeError(f"weather_recent verification failed: cells new={c_new} old={c_old} "
                               f"local_parquet={local} table={n_old}")
        run("DROP TABLE weather_daily")


def downgrade() -> None:
    raise RuntimeError("0004 is not reversible in-database: restore weather_daily / long season aggregates from "
                       "data/weather_local/*.parquet")
