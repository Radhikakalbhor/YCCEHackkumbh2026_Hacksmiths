import sqlite3

import pytest

from backend import db

TABLES = {"stations", "readings_raw", "readings_clean", "qc_events", "forecasts", "alerts", "tickets",
          "officer_reports", "audit_log", "users"}


def test_schema_and_immutability(tmp_path):
    with db.session(tmp_path / "t.db") as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert TABLES <= names
        db.upsert_station(c, "S1", lat=10.0, lon=77.0)
        db.insert_raw(c, [{"batch_id": "b", "source": "test", "station_id": "S1", "ts": "2024-01-01T00:00:00+00:00",
                           "value_m": 5.0}])
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("UPDATE readings_raw SET value_m=1")
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("DELETE FROM readings_raw")
        assert len(db.read_raw(c, "S1")) == 1


def test_postgres_ddl_renders():
    s = db.ddl("postgres")
    assert "BIGSERIAL" in s and "TIMESTAMPTZ" in s and "{" not in s
