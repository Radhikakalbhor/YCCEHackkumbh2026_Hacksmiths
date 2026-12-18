"""One-time / idempotent data migration from SQLite (neersetu.db) to Supabase PostgreSQL."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg

from backend import config

# Dependency order respecting all foreign keys
TABLE_ORDER = [
    "stations",
    "users",
    "readings_raw",
    "readings_clean",
    "readings_seasonal_raw",
    "readings_seasonal_clean",
    "qc_events",
    "forecasts",
    "alerts",
    "alert_state",
    "station_analytics",
    "tickets",
    "officer_reports",
    "audit_log",
    "translation_cache",
]

SERIAL_TABLES = {
    "users",
    "readings_raw",
    "readings_seasonal_raw",
    "qc_events",
    "forecasts",
    "alerts",
    "tickets",
    "officer_reports",
    "audit_log",
}

BOOL_COLS = {"provisional", "repaired", "usable"}


def migrate(sqlite_path: Path | None = None) -> None:
    src_path = sqlite_path or config.DB_PATH
    if not src_path.exists():
        raise FileNotFoundError(f"SQLite backup not found: {src_path}")
    dsn = config.DATABASE_URL
    if not dsn:
        raise RuntimeError("DATABASE_URL is not set")

    sconn = sqlite3.connect(str(src_path))
    pconn = psycopg.connect(dsn, autocommit=False)
    try:
        for table in TABLE_ORDER:
            src_count = sconn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            dst_count = pconn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if src_count == 0:
                print(f"{table}: 0 rows (skipped)")
                continue
            if dst_count == src_count:
                print(f"{table}: already has {dst_count} rows (skipped)")
                continue
            if dst_count > 0:
                raise RuntimeError(f"{table}: destination has {dst_count} rows != source {src_count}; aborting")

            cur = sconn.execute(f"SELECT * FROM {table}")
            cols = [d[0] for d in cur.description]
            bool_idx = [i for i, c in enumerate(cols) if c in BOOL_COLS]

            col_list = ", ".join(cols)
            with pconn.cursor().copy(f"COPY {table} ({col_list}) FROM STDIN") as copy:
                while True:
                    batch = cur.fetchmany(10_000)
                    if not batch:
                        break
                    for row in batch:
                        if bool_idx:
                            r = list(row)
                            for i in bool_idx:
                                if r[i] is not None:
                                    r[i] = bool(r[i])
                            copy.write_row(r)
                        else:
                            copy.write_row(row)

            if table in SERIAL_TABLES:
                pconn.execute(
                    f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table}), 1), "
                    f"(SELECT MAX(id) IS NOT NULL FROM {table}))"
                )
            pconn.commit()
            new_count = pconn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"{table}: migrated {new_count}/{src_count} rows")
            if new_count != src_count:
                raise RuntimeError(f"{table}: count mismatch {new_count} != {src_count}")

        print("\nVerification summary:")
        for table in TABLE_ORDER:
            sc = sconn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            dc = pconn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert sc == dc, f"Mismatch on {table}: {sc} != {dc}"
            print(f"  {table}: sqlite={sc}, postgres={dc} OK")
    finally:
        sconn.close()
        pconn.close()


if __name__ == "__main__":
    migrate()
