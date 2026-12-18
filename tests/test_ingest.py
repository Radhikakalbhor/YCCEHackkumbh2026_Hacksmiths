import asyncio
import json

import numpy as np
import pandas as pd
import pytest

from backend.ingest import mapper
from backend.ingest.replay import ReplaySimulator
from backend.qc.synth import generate


@pytest.fixture
def synth():
    return generate(n_regions=1, stations_per_region=2, days=20, seed=3)


def test_variant_schemas_map_to_same_values(synth):
    truth = synth.sort_values(["station_id", "timestamp"]).reset_index(drop=True)
    # variant 1: odd names, cm units, day-first strings
    v1 = pd.DataFrame({"Site Code": truth.station_id, "Date Time": truth.timestamp.dt.strftime("%d/%m/%Y %H:%M"),
                       "Depth to Water (cm)": truth.water_level * 100, "Latitude": truth.lat, "Longitude": truth.lon})
    n1, r1 = mapper.normalize(v1)
    assert r1.unit == "cm" and r1.columns["station_id"] == "Site Code"
    assert np.allclose(n1.water_level_m, truth.water_level, atol=1e-6)
    assert (n1.timestamp.values == truth.timestamp.values).all()
    # variant 2: epoch ms, negative depths, separate generic names, no station column
    one = truth[truth.station_id == truth.station_id.iloc[0]]
    v2 = pd.DataFrame({"epoch": ((one.timestamp - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(milliseconds=1)).values, "reading": -one.water_level.values})
    n2, r2 = mapper.normalize(v2, default_station="X")
    assert r2.timestamp_format == "epoch_ms" and r2.sign_flipped
    assert np.allclose(n2.water_level_m, one.water_level, atol=1e-6) and (n2.station_id == "X").all()
    # variant 3: separate date + time columns, month-first, mm magnitude without unit hint
    v3 = pd.DataFrame({"date": one.timestamp.dt.strftime("%m/%d/%Y"), "time": one.timestamp.dt.strftime("%H:%M"),
                       "gwl": one.water_level.values * 1000 + 5000})
    n3, r3 = mapper.normalize(v3)
    assert r3.unit == "mm" and (n3.timestamp.values == one.timestamp.values).all()


def test_json_shapes(synth):
    one = synth[synth.station_id == synth.station_id.iloc[0]].head(10)
    recs = [{"ts": t.isoformat(), "level_m": v} for t, v in zip(one.timestamp, one.water_level)]
    nested = {"stations": [{"id": "A", "lat": 12.0, "lon": 77.0, "readings": recs}]}
    for payload in (recs, {"data": recs}, nested):
        df = mapper.records_to_frame(json.loads(json.dumps(payload)))
        n, _ = mapper.normalize(df)
        assert len(n) == 10 and np.allclose(n.water_level_m, one.water_level)
    n, _ = mapper.normalize(mapper.records_to_frame(nested))
    assert (n.station_id == "A").all() and n.lat.iloc[0] == 12.0


def test_service_and_api(tmp_path, monkeypatch, synth):
    monkeypatch.setenv("NEERSETU_DB", str(tmp_path / "api.db"))
    from backend import config, db
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "api.db")
    from fastapi.testclient import TestClient
    import backend.api.main as m
    m.preload(with_rag=False, with_forecast=False)            # ingestion-only check; e2e test covers the rest
    client = TestClient(m.app)
    csv = synth.rename(columns={"water_level": "WL (m bgl)"}).to_csv(index=False).encode()
    r = client.post("/upload", files={"file": ("obs.csv", csv, "text/csv")})
    assert r.status_code == 200 and r.json()["rows"] == len(synth)
    r = client.post("/ingest", json=[{"timestamp": "2030-01-01T00:00:00Z", "water_level": 5.5, "station": "NEW"}])
    assert r.status_code == 200 and r.json()["stations"] == ["NEW"]
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_text(json.dumps({"timestamp": "2030-01-01T06:00:00Z", "water_level": 5.6, "station": "NEW"}))
        assert ws.receive_json()["ok"]
    assert client.get("/stations").status_code == 401                        # read APIs need a JWT
    c = db.connect(tmp_path / "api.db")
    assert c.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 3
    assert c.execute("SELECT COUNT(*) FROM readings_raw").fetchone()[0] == len(synth) + 2


def test_replay_speed_any_file(synth):
    n, _ = mapper.normalize(synth)
    span = (n.timestamp.max() - n.timestamp.min()).total_seconds()
    sim = ReplaySimulator(n, speed=span / 0.5)              # whole file in ~0.5 s wall time

    async def run():
        got = []
        async for b in sim.batches():
            got.append(b)
        return got

    batches = asyncio.run(run())
    out = pd.concat(batches)
    assert len(out) == len(n) and out.timestamp.is_monotonic_increasing and len(batches) > 1
