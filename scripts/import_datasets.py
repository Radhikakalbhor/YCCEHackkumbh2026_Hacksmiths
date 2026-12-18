"""Idempotent, transactional bulk import of the three CSVs in datasets/ into Supabase PostgreSQL."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import psycopg

from backend import config

DATASETS_DIR = config.ROOT / "datasets"


def _none(v):
    return None if v is None or pd.isna(v) else v


def _int_or_none(v):
    return None if v is None or pd.isna(v) else int(v)


def _float_or_none(v):
    return None if v is None or pd.isna(v) else float(v)


def import_atal(conn: psycopg.Connection) -> dict:
    p = DATASETS_DIR / "cleaned-atal-levels - Copy.csv"
    df = pd.read_csv(p)
    with conn.transaction():
        conn.execute("CREATE TEMP TABLE _stg_atal (LIKE atal_seasonal_levels) ON COMMIT DROP")
        with conn.cursor().copy(
            "COPY _stg_atal (source_row, year, season, depth_m, status) FROM STDIN"
        ) as copy:
            for r in df.itertuples(index=False, name=None):
                copy.write_row((int(r[0]), int(r[1]), str(r[2]), _float_or_none(r[3]), str(r[4])))
        conn.execute(
            "INSERT INTO atal_seasonal_levels (source_row, year, season, depth_m, status) "
            "SELECT source_row, year, season, depth_m, status FROM _stg_atal "
            "ON CONFLICT (source_row, year, season) DO NOTHING"
        )
    pg_count = conn.execute("SELECT COUNT(*) FROM atal_seasonal_levels").fetchone()[0]
    return {"file": p.name, "csv_rows": len(df), "pg_rows": pg_count, "table": "atal_seasonal_levels"}


def import_vidarbha_stations(conn: psycopg.Connection) -> dict:
    p = DATASETS_DIR / "vidarbha_stations_with_coordinates - Copy.csv"
    df = pd.read_csv(p)
    with conn.transaction():
        conn.execute(
            "CREATE TEMP TABLE _stg_vs ("
            "station TEXT, agency TEXT, state TEXT, district_lgd_code INTEGER, district TEXT, "
            "tehsil TEXT, block TEXT, village TEXT, latitude DOUBLE PRECISION, longitude DOUBLE PRECISION, "
            "rl_msl DOUBLE PRECISION, basin TEXT, river TEXT) ON COMMIT DROP"
        )
        with conn.cursor().copy(
            "COPY _stg_vs (station, agency, state, district_lgd_code, district, tehsil, block, village, "
            "latitude, longitude, rl_msl, basin, river) FROM STDIN"
        ) as copy:
            for r in df.itertuples(index=False, name=None):
                copy.write_row((
                    str(r[0]), str(r[1]), str(r[2]), int(r[3]), str(r[4]),
                    _none(r[5]), _none(r[6]), _none(r[7]),
                    float(r[8]), float(r[9]), _float_or_none(r[10]), _none(r[11]), _none(r[12]),
                ))
        conn.execute(
            "INSERT INTO vidarbha_stations (station, agency, state, district_lgd_code, district, "
            "tehsil, block, village, latitude, longitude, rl_msl, basin, river) "
            "SELECT station, agency, state, district_lgd_code, district, tehsil, block, village, "
            "latitude, longitude, rl_msl, basin, river FROM _stg_vs "
            "ON CONFLICT (station, district_lgd_code, latitude, longitude) DO NOTHING"
        )
    pg_count = conn.execute("SELECT COUNT(*) FROM vidarbha_stations").fetchone()[0]
    return {"file": p.name, "csv_rows": len(df), "pg_rows": pg_count, "table": "vidarbha_stations"}


def import_vidarbha_6hourly(conn: psycopg.Connection, chunk_size: int = 50_000) -> dict:
    p = DATASETS_DIR / "vidarbha_groundwater_6_hourly_2021_2025 - Copy.csv"
    total_csv = 0
    with conn.transaction():
        conn.execute("CREATE TEMP TABLE _stg_vgw (LIKE vidarbha_groundwater_6hourly) ON COMMIT DROP")
        with conn.cursor().copy(
            "COPY _stg_vgw (sl_no, station, agency, state_lgd_code, state, district_lgd_code, district, "
            "tehsil, block, village, river, basin, tributary, subtributary, subsubtributary, local_river, "
            "latitude, longitude, rl_msl, acquired_at, acquired_at_raw, groundwater_level_m) FROM STDIN"
        ) as copy:
            for chunk in pd.read_csv(p, chunksize=chunk_size, low_memory=False):
                total_csv += len(chunk)
                ts_parsed = pd.to_datetime(chunk["Data Acquisition Time"], format="%d-%m-%Y %H:%M", utc=True)
                for r, dt in zip(chunk.itertuples(index=False, name=None), ts_parsed):
                    copy.write_row((
                        int(r[0]), str(r[1]), str(r[2]), int(r[3]), str(r[4]), int(r[5]), str(r[6]),
                        _none(r[7]), _none(r[8]), _none(r[9]), _none(r[10]), _none(r[11]),
                        _none(r[12]), _none(r[13]), _none(r[14]), _none(r[15]),
                        float(r[16]), float(r[17]), _float_or_none(r[18]),
                        dt.to_pydatetime(), str(r[19]), _float_or_none(r[20]),
                    ))
        conn.execute(
            "INSERT INTO vidarbha_groundwater_6hourly SELECT * FROM _stg_vgw "
            "ON CONFLICT (sl_no) DO NOTHING"
        )
    pg_count = conn.execute("SELECT COUNT(*) FROM vidarbha_groundwater_6hourly").fetchone()[0]
    return {"file": p.name, "csv_rows": total_csv, "pg_rows": pg_count, "table": "vidarbha_groundwater_6hourly"}


def main() -> None:
    if not config.DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    with psycopg.connect(config.DATABASE_URL, autocommit=False) as conn:
        for fn in (import_atal, import_vidarbha_stations, import_vidarbha_6hourly):
            res = fn(conn)
            print(res, flush=True)


if __name__ == "__main__":
    main()
