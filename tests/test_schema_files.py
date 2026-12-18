"""Schema mapper on 3 differently formatted FILES (written to disk, read back like an upload)."""
import json

import numpy as np
import pandas as pd

from backend.ingest import mapper
from backend.qc.synth import generate


def _truth():
    g = generate(n_regions=1, stations_per_region=2, days=30, seed=11)
    return g.sort_values(["station_id", "timestamp"]).reset_index(drop=True)


def _check(norm, truth, sid_map=None):
    norm = norm.sort_values(["station_id", "timestamp"]).reset_index(drop=True)
    assert len(norm) == len(truth)
    assert np.allclose(norm.water_level_m.to_numpy(), truth.water_level.to_numpy(), atol=1e-4)
    assert (norm.timestamp.values == truth.timestamp.values).all()


def test_semicolon_csv_dayfirst_centimetres(tmp_path):
    t = _truth()
    p = tmp_path / "dwlr_export.csv"
    pd.DataFrame({"Site Code": t.station_id, "Observation Time": t.timestamp.dt.strftime("%d.%m.%Y %H:%M"),
                  "Depth to Water (cm)": (t.water_level * 100).map(lambda v: f"{v:.4f}".replace(".", ","))}) \
        .to_csv(p, sep=";", index=False)
    norm, rep = mapper.normalize(mapper.read_any(p))
    assert rep.unit == "cm" and rep.columns["station_id"] == "Site Code"
    _check(norm, t)


def test_nested_json_epoch_ms_negative_depths(tmp_path):
    t = _truth()
    stations = []
    for sid, g in t.groupby("station_id"):
        stations.append({"well_id": sid, "latitude": float(g.lat.iloc[0]), "longitude": float(g.lon.iloc[0]),
                         "readings": [{"epoch": int(ts.value // 10**6), "reading": -float(v)}
                                      for ts, v in zip(g.timestamp, g.water_level)]})
    p = tmp_path / "telemetry.json"
    p.write_text(json.dumps({"source": "vendor-x", "stations": stations}))
    norm, rep = mapper.normalize(mapper.read_any(p))
    assert rep.timestamp_format == "epoch_ms" and rep.sign_flipped and "lat" in norm
    _check(norm, t)


def test_tsv_separate_date_time_feet_unknown_names(tmp_path):
    t = _truth()
    p = tmp_path / "field_log.txt"
    pd.DataFrame({"Well No": t.station_id, "date": t.timestamp.dt.strftime("%m/%d/%Y"),
                  "time": t.timestamp.dt.strftime("%H:%M"), "lvl_ft": t.water_level / 0.3048}) \
        .to_csv(p, sep="\t", index=False)
    norm, rep = mapper.normalize(mapper.read_any(p))
    assert rep.unit == "ft" and rep.columns.get("time_part") == "time"
    _check(norm, t)
