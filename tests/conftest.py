import uuid

import psycopg
import pytest

from backend import config


@pytest.fixture(autouse=True)
def _isolated_pg_schema(monkeypatch, request):
    """Isolate DB-using tests in a temporary PostgreSQL schema so production `public` data is untouched."""
    if not config.DATABASE_URL:
        yield
        return
    db_tests = {
        "test_db.py", "test_alerts.py", "test_governance.py", "test_ingest.py",
        "test_seasonal.py", "test_translation.py", "test_weather.py", "test_crisis_dss.py",
    }   # test_e2e_pipeline.py isolates its own schema in its module-scoped fixture
    if request.path.name not in db_tests:
        yield
        return

    schema = f"test_{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv("NEERSETU_PG_SCHEMA", schema)
    yield
    try:
        import backend.api.main as m
        cn = m.STATE.get("conn")
        if cn is not None:
            try:
                cn.close()
            except Exception:
                pass
            m.STATE["conn"] = None
    except Exception:
        pass
    try:
        with psycopg.connect(config.DATABASE_URL, autocommit=True) as conn:
            conn.execute("SET lock_timeout = '3s'")
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    except Exception:
        pass
