"""Drop the duplicate 6-hourly table vidarbha_groundwater_6hourly (identical to readings_raw source='vidarbha_csv'),
with its unused index ix_vidarbha_gw_district_time. Nothing else is touched.

Safety (checked inside the migration transaction, aborting on any mismatch): both tables have the same row count,
per-station counts and value sums match, and the local backup data/weather_local/vidarbha_6hourly_backup.parquet
(or NEERSETU_WEATHER_LOCAL) has exactly the same number of rows.

Revision ID: 0005_drop_vidarbha_duplicate
Revises: 0004_compact_weather
Create Date: 2026-12-19
"""
from __future__ import annotations

import os
from pathlib import Path

from alembic import op

revision = "0005_drop_vidarbha_duplicate"
down_revision = "0004_compact_weather"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    one = lambda sql: bind.exec_driver_sql(sql).scalar()  # noqa: E731
    if not one("SELECT to_regclass('public.vidarbha_groundwater_6hourly') IS NOT NULL"):
        return
    n_v = one("SELECT COUNT(*) FROM vidarbha_groundwater_6hourly")
    n_r = one("SELECT COUNT(*) FROM readings_raw WHERE source='vidarbha_csv'")
    mism = one("""
        WITH d AS (SELECT station FROM vidarbha_stations GROUP BY station HAVING COUNT(*) > 1),
        v AS (SELECT CASE WHEN station IN (SELECT station FROM d) THEN station || ' (' || district || ')' ELSE station END sid,
                     COUNT(*) n, ROUND(SUM(groundwater_level_m)::numeric, 3) s FROM vidarbha_groundwater_6hourly GROUP BY 1),
        r AS (SELECT station_id sid, COUNT(*) n, ROUND(SUM(value_m)::numeric, 3) s FROM readings_raw
              WHERE source='vidarbha_csv' GROUP BY 1)
        SELECT COUNT(*) FROM v FULL JOIN r ON r.sid=v.sid
        WHERE v.sid IS NULL OR r.sid IS NULL OR v.n <> r.n OR v.s IS DISTINCT FROM r.s""")
    import pyarrow.parquet as pq
    root = Path(os.environ.get("NEERSETU_WEATHER_LOCAL") or Path(__file__).resolve().parents[2] / "data" / "weather_local")
    bk = root / "vidarbha_6hourly_backup.parquet"
    n_bk = pq.ParquetFile(bk).metadata.num_rows if bk.exists() else None
    if n_v != n_r or mism != 0 or n_bk != n_v:
        raise RuntimeError(f"refusing to drop vidarbha_groundwater_6hourly: rows table={n_v} readings_raw={n_r} "
                           f"per-station mismatches={mism} local backup rows={n_bk}")
    bind.exec_driver_sql("DROP INDEX IF EXISTS ix_vidarbha_gw_district_time")
    bind.exec_driver_sql("DROP TABLE vidarbha_groundwater_6hourly")


def downgrade() -> None:
    raise RuntimeError("restore vidarbha_groundwater_6hourly from data/weather_local/vidarbha_6hourly_backup.parquet")
