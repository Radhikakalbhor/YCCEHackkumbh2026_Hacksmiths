"""Seasonal (year + season + depth) path: mapping, no fabricated dates/coordinates, resolution-aware QC,
leakage-free seasonal forecasting, and the API returning stations with true coordinates."""
import io

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend import config, db
from backend.forecast import seasonal as sfc
from backend.ingest import mapper, service
from backend.qc import seasonal as sqc


def _seasonal_frame(n_wells=6, years=range(2012, 2023), seed=0, coords=False, key="source_row"):
    rng = np.random.default_rng(seed)
    rows = []
    for w in range(1, n_wells + 1):
        base, trend = rng.uniform(5, 40), rng.uniform(-0.2, 0.8)
        for i, y in enumerate(years):
            for s, off in (("pre", 3.0), ("post", 0.0)):
                d = base + trend * i + off + rng.normal(0, 0.3)
                rows.append({key: w, "year": y, "season": s, "depth_m": round(d, 2), "status": "measured",
                             **({"lat": 20 + w * 0.1, "lon": 78 + w * 0.1} if coords else {})})
    df = pd.DataFrame(rows)
    df.loc[3, ["depth_m", "status"]] = [np.nan, "dry"]
    df.loc[5, ["depth_m", "status"]] = [np.nan, "missing"]
    df.loc[7, "depth_m"] = np.nan                         # "measured" but no number â†’ MISSING
    df.loc[9, "status"] = "some new code"                 # unknown status: kept and flagged
    return df


def test_mapper_accepts_seasonal_schema_without_fabrication():
    df = _seasonal_frame()
    norm, rep = mapper.normalize(df, default_station="atal")
    assert rep.resolution == "seasonal" and rep.columns["key"] == "source_row" and rep.level_kind == "depth"
    assert len(norm) == len(df) and "timestamp" not in norm.columns           # no rows added, no timestamps
    assert not rep.has_coordinates and "lat" not in norm.columns              # no invented coordinates
    s = config.SEASONS["pre"]
    r = norm[(norm.year == 2015) & (norm.season == "pre")].iloc[0]
    assert r.period_start == f"2015-{s['start']}" and r.period_end == f"2015-{s['end']}"   # nominal period only
    assert norm.station_id.str.startswith("atal-r").all() and norm.station_id.nunique() == 6
    flags = norm.quality_flag.tolist()
    assert flags[3] == "DRY" and flags[5] == "MISSING" and flags[7] == "MISSING" and flags[9] == "UNKNOWN_STATUS"
    assert rep.flag_counts["OK"] == len(df) - 4
    assert norm.water_level_m.equals(norm.value_original)                     # depth_m kept as given (m)


def test_mapper_still_accepts_timestamp_schemas():
    ts = pd.date_range("2024-01-01", periods=50, freq="6h")
    a = pd.DataFrame({"timestamp": ts.astype(str), "water_level_m": np.linspace(10, 11, 50), "station_id": "S1"})
    b = pd.DataFrame({"when": ts.strftime("%d/%m/%Y %H:%M"), "lvl_ft": np.linspace(30, 31, 50)})
    for df in (a, b):
        norm, rep = mapper.normalize(df)
        assert rep.resolution == "timestamp" and norm.timestamp.notna().all() and len(norm) == 50


def test_unknown_season_label_is_rejected_not_dropped():
    df = _seasonal_frame(n_wells=1)
    df.loc[0, "season"] = "winterish"
    with pytest.raises(ValueError, match="unrecognised season"):
        mapper.normalize(df)


def test_seasonal_qc_skips_cadence_rules_and_flags_outliers():
    df = _seasonal_frame(n_wells=2)
    df = df[~((df.source_row == 1) & df.year.isin([2014, 2015, 2016]))]      # 3-year hole: NOT a gap fault
    df.loc[(df.source_row == 2) & (df.season == "post"), "depth_m"] = 12.0  # identical values: NOT a flatline
    df.loc[(df.source_row == 2) & (df.year == 2021) & (df.season == "pre"), "depth_m"] = 250.0   # outlier
    norm, rep = mapper.normalize(df, default_station="t")
    raw = norm.rename(columns={"water_level_m": "value_m"}).assign(id=np.arange(len(norm)))
    out = sqc.classify(raw)
    labels = set(out.label)
    assert not labels & {"GAP", "SENSOR_FLATLINE", "SENSOR_SPIKE", "SENSOR_DRIFT"}
    o = out[(out.station_id == "t-r2") & (out.year == 2021) & (out.season == "pre")].iloc[0]
    assert o.label in ("OUTLIER", "SEASONAL_JUMP", "RANGE") and not o.usable
    assert out[(out.station_id == "t-r2") & (out.season == "post")].usable.sum() >= 9     # flat but valid
    assert (out.label == "STATUS_DRY").sum() == 1 and not out[out.label.str.startswith("STATUS_")].usable.any()
    assert "discriminator NOT applied" in sqc.METHOD


def test_seasonal_qc_is_causal():
    df = _seasonal_frame(n_wells=3)
    norm, _ = mapper.normalize(df, default_station="c")
    raw = norm.rename(columns={"water_level_m": "value_m"}).assign(id=np.arange(len(norm)))
    full = sqc.classify(raw)
    cut = sqc.classify(raw[raw.year <= 2018])
    m = full.merge(cut, on=["station_id", "year", "season"], suffixes=("", "_c"))
    assert (m.label == m.label_c).all()                   # later years never change earlier labels


def _clean_from(df, sid="f"):
    norm, _ = mapper.normalize(df, default_station=sid)
    raw = norm.rename(columns={"water_level_m": "value_m"}).assign(id=np.arange(len(norm)))
    return sqc.classify(raw)


def test_seasonal_forecast_has_no_leakage():
    clean = _clean_from(_seasonal_frame(n_wells=40, seed=3))
    pn = sfc.panel(clean)
    A, P = pn["A"], pn["P"]
    for h in (1, P):
        t = A.shape[1] - 1
        f0 = sfc.features_at(A, t, h, P)
        B = A.copy()
        B[:, t - h + 1:] = 999.0                          # corrupt everything after the forecast origin
        assert np.allclose(f0, sfc.features_at(B, t, h, P), equal_nan=True)
        sp = sfc.split(pn["t_last"], P, h)
        assert max(sp["train"]) <= min(sp["test"]) - h   # embargo
        assert max(sp["fit_for_cal"]) <= min(sp["cal"]) - h
    fc, rep = sfc.forecast_all(clean)
    any_fc = next(v for v in fc.values() if v["next_season"]["available"])
    ns, ny = any_fc["next_season"], any_fc["next_year"]
    assert (ns["target_year"], ns["target_season"]) == (2023, "pre") and (ny["target_year"], ny["target_season"]) == (2023, "post")
    assert ns["lo"] <= ns["yhat_depth_m"] <= ns["hi"] and rep["horizons"]["next_season"]["n_test"] > 0


def test_low_confidence_when_history_short():
    clean = _clean_from(_seasonal_frame(n_wells=30, years=range(2019, 2023), seed=5))
    fc, _ = sfc.forecast_all(clean)
    assert all(v["next_season"]["low_confidence"] for v in fc.values() if v["next_season"]["available"])


def test_api_returns_stations_with_true_coordinates(tmp_path):
    import backend.api.main as m
    from backend.governance import auth

    old = config.DB_PATH
    config.DB_PATH = tmp_path / "s.db"
    m.STATE.update({"conn": None, "orch": None, "last_run": None})
    m.preload(with_rag=False, with_forecast=False)
    try:
        with TestClient(m.app) as client:
            df = _seasonal_frame(n_wells=5, coords=True)
            buf = io.BytesIO(df.to_csv(index=False).encode())
            r = client.post("/upload", files={"file": ("wells.csv", buf, "text/csv")})
            assert r.status_code == 200, r.text
            assert r.json()["resolution"] == "seasonal"
            auth.create_user(m.STATE["conn"], "pm1", "POLICYMAKER", "password-123")
            m.STATE["conn"].commit()
            tok = client.post("/auth/login", json={"username": "pm1", "password": "password-123"}).json()["token"]
            h = {"Authorization": f"Bearer {tok}"}
            mp = client.get("/map", headers=h).json()
            ok = [s for s in mp if s["has_coords"]]
            assert len(ok) == 5 and len({(s["lat"], s["lon"]) for s in ok}) == 5
            exp = {f"wells-r{w}": (20 + w * 0.1, 78 + w * 0.1) for w in range(1, 6)}
            assert all(abs(s["lat"] - exp[s["station_id"]][0]) < 1e-9 for s in ok)
            assert all(s["risk_source"] == "analytics" for s in mp)
            sid = ok[0]["station_id"]
            ser = client.get(f"/stations/{sid}/series", headers=h).json()
            assert ser["resolution"] == "seasonal" and len(ser["seasonal"]) == 22 and len(ser["forecast"]) == 2
            an = client.get(f"/stations/{sid}/analytics", headers=h).json()["analytics"]
            assert an["recharge"] and an["slopes"]["pre"]["slope_m_per_yr"] is not None
            summ = client.get("/summary", headers=h).json()
            assert summ["stations_with_coords"] == 5 and summ["readings_seasonal"] == len(df)
            assert len(client.get("/pipeline/last").json()["steps"]) == 9
    finally:
        config.DB_PATH = old
        m.STATE.update({"conn": None, "orch": None})


def test_no_coordinates_never_generated(tmp_path):
    c = db.connect(tmp_path / "n.db")
    db.init_db(c)
    service.ingest_frame(c, _seasonal_frame(n_wells=3), "test", default_station="nocoord")
    st = pd.read_sql_query("SELECT lat, lon, resolution FROM stations", c)
    assert len(st) == 3 and st.lat.isna().all() and st.lon.isna().all() and (st.resolution == "seasonal").all()
    assert c.execute("SELECT COUNT(*) FROM readings_seasonal_clean").fetchone()[0] == 66
    with pytest.raises(Exception):
        c.execute("UPDATE readings_seasonal_raw SET value_m=0")                 # raw rows immutable
