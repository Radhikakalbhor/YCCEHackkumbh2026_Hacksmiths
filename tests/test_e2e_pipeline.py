"""End-to-end: an unseen file (new schema, held-out faults, regional depletion) is REPLAYED through the API; every
pipeline step reports over WebSocket with elapsed seconds; alerts only on validated data; tickets; exports; < 60 s."""
import json
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import config, db
from backend.governance import auth
from backend.qc import faults
from backend.rag.index import INDEX_DIR


@pytest.fixture(scope="module")
def app_client(tmp_path_factory):
    import backend.api.main as m

    import os
    import uuid

    p = tmp_path_factory.mktemp("e2e") / "e2e.db"
    old, old_schema = config.DB_PATH, os.environ.get("NEERSETU_PG_SCHEMA")
    config.DB_PATH = p
    schema = f"test_{uuid.uuid4().hex[:12]}"       # module-scoped: must isolate itself (conftest is per-test)
    if config.DATABASE_URL:
        os.environ["NEERSETU_PG_SCHEMA"] = schema
    m.STATE.update({"conn": None, "orch": None})
    m.preload(with_rag=(INDEX_DIR / "index_meta.json").exists(), with_forecast=True)
    try:
        with TestClient(m.app) as client:
            yield m, client
    finally:
        config.DB_PATH = old
        if m.STATE.get("conn") is not None:
            m.STATE["conn"].close()
        m.STATE.update({"conn": None, "orch": None})
        if old_schema is None:
            os.environ.pop("NEERSETU_PG_SCHEMA", None)
        else:
            os.environ["NEERSETU_PG_SCHEMA"] = old_schema
        if config.DATABASE_URL:
            import psycopg
            with psycopg.connect(config.DATABASE_URL, autocommit=True) as cn:
                cn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def _unseen_file(seed=31337):
    ds = faults.make_dataset(seed, ["spike", "step", "noise_burst", "gap", "depletion_linear"], n_regions=2,
                             stations_per_region=3, days=420, depletion_prob=1.0, regime="heldout")
    out = ds.assign(when=ds.timestamp.dt.strftime("%d/%m/%Y %H:%M"), lvl_ft=ds.water_level / 0.3048)
    out = out.rename(columns={"station_id": "Well No", "lat": "LAT", "lon": "LONG", "rainfall_mm": "Rain (mm)"})
    return ds, out[["Well No", "when", "lvl_ft", "LAT", "LONG", "Rain (mm)"]].to_csv(index=False).encode()


def test_e2e_upload_pipeline_steps_alerts_tickets_exports(app_client):
    m, client = app_client
    ds, csv = _unseen_file()
    steps = []
    with client.websocket_connect("/ws/events") as ws:
        t0 = time.perf_counter()
        r = client.post("/upload", files={"file": ("judges_file.csv", csv, "text/csv")}, data={"lang": "mr"})
        wall = time.perf_counter() - t0
        assert r.status_code == 200, r.text
        res = r.json()
        while True:
            ev = ws.receive_json()
            if ev["type"] == "pipeline_step" and ev["status"] != "start":
                steps.append(ev)
            if ev["type"] == "pipeline_done":
                break
    assert res["mapping"]["unit"] == "ft" and res["rows"] == len(ds) and len(res["stations"]) == 6
    assert [s["step"] for s in sorted(steps, key=lambda s: s["step"])] == list(range(1, 10))
    assert all(s["status"] == "done" for s in steps), [s for s in steps if s["status"] != "done"]
    assert all("elapsed_s" in s and s["elapsed_s"] >= 0 for s in steps)
    assert wall < 60 and res["total_s"] < 60, res["timings_s"]
    # forecasts for 3 horizons with intervals; analytics marked as proxy / unverified norms
    f = next(iter(res["forecasts"].values()))
    assert set(f["horizons"]) == {"7d", "1m", "6m"} and all(v["lo"] <= v["yhat_depth_m"] <= v["hi"]
                                                            for v in f["horizons"].values())
    a = next(iter(res["analytics"].values()))
    assert a["stage_is_proxy"] and a["norms_verified"] is False
    # alerts only from validated data: every alert's station has QC-valid confirmed readings on that day
    c = m.conn()
    for al in res["alerts"]:
        n = c.execute("SELECT COUNT(*) FROM readings_clean WHERE station_id=? AND substr(ts,1,10)=? AND "
                      "label IN ('NORMAL','TRUE_DEPLETION') AND provisional=0",
                      (al["station_id"], al["data_day"][:10])).fetchone()[0]
        assert n > 0
    if res["rag"]:
        for ans in res["rag"].values():
            assert ans["status"] in ("grounded", "extractive", "no_grounded_recommendation")
            assert all(r["citations"] for r in ans["recommendations"] if ans["status"] != "no_grounded_recommendation")
    # role-gated exports
    uid = auth.create_user(c, "res1", "RESEARCHER", "password-123")
    c.commit()
    tok = client.post("/auth/login", json={"username": "res1", "password": "password-123"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    sid = res["stations"][0]
    assert client.get(f"/export/{sid}.csv", headers=h).status_code == 200
    pdf = client.get(f"/export/{sid}.pdf", headers=h)
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"
    assert client.post(f"/tickets/1/assign", headers=h, json={"officer_id": uid}).status_code in (403, 409)


def test_e2e_replay_unseen_file(app_client):
    m, client = app_client
    ds, csv = _unseen_file(seed=4242)
    r = client.post("/replay", files={"file": ("replay_me.csv", csv, "text/csv")}, data={"speed": str(420 * 86400 / 3)})
    assert r.status_code == 200
    rid = r.json()["replay_id"]
    with client.websocket_connect("/ws/events") as ws:
        while True:
            ev = ws.receive_json()
            if ev.get("type") == "replay_done" and ev["replay_id"] == rid:
                break
    c = m.conn()
    n_raw = c.execute("SELECT COUNT(*) FROM readings_raw WHERE source LIKE ?", (f"replay-{rid}",)).fetchone()[0]
    assert n_raw == len(ds)
