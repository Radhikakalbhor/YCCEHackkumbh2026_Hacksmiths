import os
import uuid

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
try:
    import faiss  # noqa: F401 - load OpenMP/BLAS before pytest fd capture on Windows
except Exception:
    pass

import psycopg
import pytest

from backend import config


@pytest.fixture(autouse=True)
def _isolated_pg_schema(monkeypatch, request, tmp_path):
    """Isolate DB-using tests in a temporary PostgreSQL schema (or temp SQLite DB) so production data is untouched."""
    db_tests = {
        "test_db.py", "test_alerts.py", "test_governance.py", "test_ingest.py",
        "test_seasonal.py", "test_translation.py", "test_weather.py", "test_crisis_dss.py",
        "test_rainwater_api.py", "test_rainwater_gis.py", "test_rainwater_analytics.py", "test_rainwater_governance.py",
    }   # test_e2e_pipeline.py isolates its own schema in its module-scoped fixture
    if request.path.name not in db_tests:
        yield
        return
    if not config.DATABASE_URL:
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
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
