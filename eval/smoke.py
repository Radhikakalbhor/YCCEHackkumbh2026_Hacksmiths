"""One-line end-to-end smoke: synthetic file with unseen schema + held-out faults → upload → QC → discriminator."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="neersetu_smoke_"))
    os.environ["NEERSETU_DB"] = str(tmp / "smoke.db")
    from backend import config
    config.DB_PATH = tmp / "smoke.db"
    checks: dict[str, bool] = {}
    try:
        from fastapi.testclient import TestClient

        import backend.api.main as m
        from backend import db
        from backend.qc import faults

        ds = faults.make_dataset(4242, faults.HELDOUT_TYPES + ["spike", "gap"], n_regions=2, stations_per_region=3,
                                 days=120, regime="heldout")
        # unseen schema: renamed columns, centimetres, day-first timestamps
        csv = ds.assign(ts=ds.timestamp.dt.strftime("%d-%m-%Y %H:%M"), wl_cm=ds.water_level * 100).rename(
            columns={"station_id": "Well ID", "lat": "Latitude", "lon": "Longitude", "rainfall_mm": "Rain"})[
            ["Well ID", "ts", "wl_cm", "Latitude", "Longitude", "Rain"]].to_csv(index=False).encode()
        m.STATE.update({"conn": None, "orch": None})
        m.preload(with_rag=False, with_forecast=False)
        client = TestClient(m.app)
        r = client.post("/upload", files={"file": ("judge_file.csv", csv, "text/csv")})
        checks["upload"] = r.status_code == 200 and r.json()["rows"] == len(ds)
        c = db.connect(config.DB_PATH)
        n_clean = c.execute("SELECT COUNT(*) FROM readings_clean").fetchone()[0]
        checks["clean_rows"] = n_clean == len(ds)
        labels = {row[0] for row in c.execute("SELECT DISTINCT label FROM qc_events")}
        checks["detects_faults"] = {"GAP"} < labels and len(labels) >= 3
        got = dict(c.execute("SELECT station_id || '|' || ts, label FROM readings_clean WHERE provisional=0"))
        truth = {f"{s}|{t.isoformat()}": l for s, t, l in zip(ds.station_id, ds.timestamp, ds.label)}
        common = [k for k in got if k in truth]
        anom = [k for k in common if truth[k] != "NORMAL"]
        norm = [k for k in common if truth[k] == "NORMAL"]
        checks["anomaly_recall>0.6"] = sum(got[k] != "NORMAL" for k in anom) / max(1, len(anom)) > 0.6
        checks["normal_specificity>0.85"] = sum(got[k] == "NORMAL" for k in norm) / max(1, len(norm)) > 0.85
        with client.websocket_connect("/ws/stream") as ws:
            ws.send_text('{"station":"LIVE1","time":"2031-01-01T00:00:00Z","level":7.5}')
            checks["ws_stream"] = ws.receive_json()["ok"]
        checks["raw_immutable"] = _immutable(c)
    except Exception as e:  # noqa: BLE001
        checks[f"error:{type(e).__name__}:{e}"] = False
    ok = all(checks.values())
    print(("SMOKE PASS " if ok else "SMOKE FAIL ") + " ".join(f"{k}={'ok' if v else 'FAIL'}" for k, v in checks.items()))
    return 0 if ok else 1


def _immutable(c) -> bool:
    try:
        c.execute("DELETE FROM readings_raw")
        return False
    except Exception:  # noqa: BLE001
        return True


if __name__ == "__main__":
    sys.exit(main())
