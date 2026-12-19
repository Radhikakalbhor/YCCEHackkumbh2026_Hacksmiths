"""Task 1: Judge-scenario end-to-end test using data/demo/judge_scenario.csv."""
import json
import time

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend import config
from backend.rag.engine import NO_ANSWER
from backend.rag.index import INDEX_DIR

CSV_PATH = config.ROOT / "data" / "demo" / "judge_scenario.csv"
TRUTH_PATH = config.ROOT / "data" / "demo" / "judge_scenario_truth.json"


@pytest.fixture(scope="module")
def judge_client(tmp_path_factory):
    import os
    import uuid
    import backend.api.main as m

    p = tmp_path_factory.mktemp("judge") / "judge.db"
    old, old_schema = config.DB_PATH, os.environ.get("NEERSETU_PG_SCHEMA")
    config.DB_PATH = p
    schema = f"test_{uuid.uuid4().hex[:12]}"
    if config.DATABASE_URL:
        os.environ["NEERSETU_PG_SCHEMA"] = schema
    m.STATE.update({"conn": None, "orch": None, "last_run": None})
    m.preload(with_rag=(INDEX_DIR / "index_meta.json").exists(), with_forecast=True)
    try:
        with TestClient(m.app) as client:
            yield m, client
    finally:
        config.DB_PATH = old
        if m.STATE.get("conn") is not None:
            m.STATE["conn"].close()
        m.STATE.update({"conn": None, "orch": None, "last_run": None})
        if old_schema is None:
            os.environ.pop("NEERSETU_PG_SCHEMA", None)
        else:
            os.environ["NEERSETU_PG_SCHEMA"] = old_schema
        if config.DATABASE_URL:
            import psycopg
            with psycopg.connect(config.DATABASE_URL, autocommit=True) as cn:
                cn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def test_judge_scenario_end_to_end(judge_client):
    assert CSV_PATH.exists(), "Run scripts/make_judge_scenario.py to generate fixture"
    truth = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
    m, client = judge_client
    payload = CSV_PATH.read_bytes()

    t0 = time.perf_counter()
    r = client.post(
        "/upload",
        files={"file": ("judge_scenario.csv", payload, "text/csv")},
        data={"lang": "mr"},
    )
    wall = time.perf_counter() - t0
    assert r.status_code == 200, r.text
    res = r.json()

    # Mapper auto-detected non-default columns, cm -> m conversion, and DMY timestamp format
    assert res["mapping"]["unit"] == "cm"
    assert res["stations"] == [truth["station_id"]]
    assert wall < 60.0 and res["total_s"] < 60.0, f"Latency exceeded 60s: wall={wall:.2f}s"

    sid = truth["station_id"]
    c = m.conn()
    clean = pd.read_sql_query("SELECT ts, label, provisional FROM readings_clean WHERE station_id=?", c, params=(sid,))
    clean["ts_iso"] = pd.to_datetime(clean["ts"], utc=True, format="ISO8601").dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    by_ts = clean.set_index("ts_iso")

    # (a, b, c) Spike, drift, and gap are NEVER labelled TRUE_DEPLETION and raise NO alert during fault windows
    for kind in ("spike", "drift", "gap"):
        ts_list = [pd.Timestamp(t).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%S+00:00") for t in truth["fault_timestamps"][kind]]
        labs = by_ts.reindex(ts_list)["label"].dropna().tolist()
        assert labs, f"Missing QC labels for {kind}"
        assert "TRUE_DEPLETION" not in labs, f"{kind} mislabelled as TRUE_DEPLETION: {set(labs)}"

    fault_days = {
        pd.Timestamp(t).tz_convert("UTC").strftime("%Y-%m-%d")
        for kind in ("spike", "drift", "gap")
        for t in truth["fault_timestamps"][kind]
    }
    for al in res["alerts"]:
        if al["action"] in ("raised", "escalated"):
            assert al["data_day"][:10] not in fault_days, f"Alert fired on fault day: {al}"

    # (d) Real rapid depletion breach yields confirmed TRUE_DEPLETION and alert(s)
    dep_ts = [pd.Timestamp(t).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%S+00:00") for t in truth["fault_timestamps"]["depletion"]]
    dep_rows = by_ts.reindex(dep_ts).dropna()
    confirmed_dep = dep_rows[(dep_rows["label"] == "TRUE_DEPLETION") & (~dep_rows["provisional"].astype(bool))]
    assert len(confirmed_dep) >= 4, f"Breach missed: {dep_rows['label'].value_counts().to_dict()}"

    dep_days = {t[:10] for t in dep_ts}
    breach_alerts = [
        al for al in res["alerts"]
        if al["action"] in ("raised", "escalated") and al["data_day"][:10] in dep_days
    ]
    assert breach_alerts, f"Expected alert during depletion breach, got: {res['alerts']}"

    # Forecasts for 7d, 1m, 6m
    fc = res["forecasts"][sid]["horizons"]
    assert set(fc) == {"7d", "1m", "6m"}
    assert all(v["lo"] <= v["yhat_depth_m"] <= v["hi"] for v in fc.values())

    # RAG recommendations carry valid [doc, page] citations or explicit refusal
    if res["rag"]:
        for ans in res["rag"].values():
            if ans["status"] == "no_grounded_recommendation":
                assert ans["recommendations"][0]["text"] == NO_ANSWER
            else:
                assert all(rec.get("citations") for rec in ans["recommendations"])

    # Ticket exists with station coordinates
    row = c.execute(
        "SELECT t.id, s.lat, s.lon FROM tickets t JOIN alerts a ON a.id=t.alert_id "
        "JOIN stations s ON s.station_id=a.station_id WHERE a.station_id=? LIMIT 1",
        (sid,),
    ).fetchone()
    assert row is not None, "Expected auto-created governance ticket"
    assert abs(row[1] - truth["lat"]) < 1e-4 and abs(row[2] - truth["lon"]) < 1e-4

    # Task 7: Export CSV & PDF check on judge scenario
    import pymupdf
    from backend.governance import auth

    auth.create_user(c, "judge_mgr", "WATER_MANAGER", "judge-pass-123")
    c.commit()
    tok = client.post("/auth/login", json={"username": "judge_mgr", "password": "judge-pass-123"}).json()["token"]
    hdr = {"Authorization": f"Bearer {tok}"}

    tlist = client.get("/tickets", headers=hdr).json()
    assert tlist and tlist[0]["location_status"] == "available" and abs(tlist[0]["lat"] - truth["lat"]) < 1e-4

    csv_r = client.get(f"/export/{sid}.csv", headers=hdr)
    assert csv_r.status_code == 200 and b"qc_label" in csv_r.content and b"TRUE_DEPLETION" in csv_r.content

    pdf_r = client.get(f"/export/{sid}.pdf", headers=hdr)
    assert pdf_r.status_code == 200 and pdf_r.content[:5] == b"%PDF-"
    pdf_doc = pymupdf.open(stream=pdf_r.content, filetype="pdf")
    pdf_text = "\n".join(page.get_text() for page in pdf_doc)
    pdf_doc.close()
    assert sid in pdf_text
    assert "UNVERIFIED placeholders" in pdf_text and "PROXY" in pdf_text
    assert "Annual CGWB Block Assessment: not loaded" in pdf_text
    assert "QC summary:" in pdf_text and "TRUE_DEPLETION" in pdf_text
    assert "Alerts" in pdf_text
    for h in ("7d:", "1m:", "6m:"):
        assert h in pdf_text, f"Missing forecast horizon {h} in PDF"
    if res["rag"]:
        ans = next(iter(res["rag"].values()))
        if ans["status"] != "no_grounded_recommendation":
            assert "[" in pdf_text and "p." in pdf_text, "Missing [doc, page] citations in PDF"
