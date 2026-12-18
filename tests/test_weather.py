"""Weather intelligence. Runs in a TEMPORARY PostgreSQL schema (conftest); never touches production. Weather and
station values below are clearly-marked TEST FIXTURES inside that temp schema; no network is used."""
import json

import numpy as np
import pandas as pd
import pytest

from backend import config, db
from backend.weather import cells as C
from backend.weather import indicators as I
from backend.weather import store

FIX = "TEST FIXTURE"


@pytest.fixture(autouse=True)
def _local_weather_dir(tmp_path, monkeypatch):
    """Local weather history goes to a temp dir in tests (never data/weather_local)."""
    monkeypatch.setenv("NEERSETU_WEATHER_LOCAL", str(tmp_path / "weather_local"))


def _conn():
    c = db.connect()
    db.init_db(c)
    return c


def _stations(c):
    now = db.now_iso()
    rows = [("V1", 21.10, 79.05, "Nagpur", "timestamp"), ("V2", 21.12, 79.07, "Nagpur", "timestamp"),
            ("V3", 20.40, 78.10, "Yavatmal", "timestamp"), ("atal-r1", None, None, None, "seasonal"),
            ("R31337_0_S0", 21.0, 79.0, "Nagpur", "timestamp"), ("R4242_1_S2", 21.0, 79.0, None, "timestamp")]
    for sid, la, lo, d, res in rows:
        c.execute("INSERT INTO stations(station_id, lat, lon, district, created_at, resolution) VALUES (?,?,?,?,?,?)",
                  (sid, la, lo, d, now, res))
    c.commit()


def _daily(cell, start, end, var, fn, category="observed"):
    d = pd.date_range(start, end, freq="D")
    v = np.array([fn(x) for x in d], float)
    return pd.DataFrame({"cell_id": cell, "date": d, "variable": var, "value": v, "category": category,
                         "source": FIX, "resolution": "daily/0.25deg",
                         "quality": np.where(np.isnan(v), "MISSING", "OK")})


def test_cells_use_only_real_coordinates_and_exclude_test_stations():
    c = _conn()
    _stations(c)
    m = C.assign(c).set_index("station_id")
    assert "R31337_0_S0" not in m.index and "R4242_1_S2" not in m.index          # test stations excluded
    assert m.at["V1", "cell_id"] == "21.00_79.00" and m.at["V1", "cell_id"] == m.at["V2", "cell_id"]
    assert m.at["atal-r1", "location_kind"] == "no_location" and pd.isna(m.at["atal-r1", "cell_id"])
    assert pd.isna(m.at["atal-r1", "station_lat"])                              # never generated
    cov = {(r["dataset"], r["location_kind"]): r["n"] for r in C.coverage(c)}
    assert cov == {("atal_seasonal", "no_location"): 1, ("vidarbha_6hourly", "station_coords"): 3}
    st = pd.read_sql_query("SELECT lat FROM stations WHERE station_id='atal-r1'", c)
    assert st.lat.isna().all()                                                  # stations table untouched


def test_season_aggregation_no_fabrication_and_windows_from_config():
    rain = _daily("X", "2022-12-01", "2023-11-30", "rain_mm", lambda d: 10.0 if d.month in (7, 8) else 0.0)
    rain.loc[rain.date == "2023-07-15", ["value", "quality"]] = [np.nan, "MISSING"]   # one missing day
    agg = I.season_aggregates(rain, [2023], "t")
    post = agg[(agg.season == "post") & (agg.stat == "interval_sum")].iloc[0]
    assert (str(post.window_start), str(post.window_end)) == ("2023-06-01", "2023-11-30")
    assert post.quality == "PARTIAL" and post.n_days == post.n_expected - 1 and post.value == 10.0 * (62 - 1)
    pre = agg[(agg.season == "pre") & (agg.stat == "interval_sum")].iloc[0]
    assert (str(pre.window_start), str(pre.window_end)) == ("2022-12-01", "2023-05-31") and pre.value == 0.0
    w = agg[(agg.season == "pre") & (agg.stat == "window_sum")].iloc[0]
    s = config.SEASONS["pre"]
    assert (str(w.window_start), str(w.window_end)) == (f"2023-{s['start']}", f"2023-{s['end']}")
    # a period with < 90% coverage has NO value (not a partial sum)
    holey = rain[~rain.date.between("2023-07-01", "2023-08-31")]
    p2 = I.season_aggregates(holey, [2023], "t")
    p2 = p2[(p2.season == "post") & (p2.stat == "interval_sum")].iloc[0]
    assert p2.quality == "MISSING" and pd.isna(p2.value)
    assert set(agg.season) <= set(config.SEASONS)


def test_normals_low_confidence_and_baseline_recorded():
    frames = [_daily("X", f"{y - 1}-12-01", f"{y}-11-30", "rain_mm", lambda d: 5.0) for y in range(2016, 2021)]
    d = pd.concat(frames).drop_duplicates(["cell_id", "date", "variable"])
    agg = I.season_aggregates(d, list(range(2016, 2021)), "t")
    nm = I.normals(agg, (1991, 2020), "t")
    r = nm[(nm.season == "post") & (nm.stat == "interval_sum")].iloc[0]
    assert r.n_years == 5 and bool(r.low_confidence) and (r.baseline_start, r.baseline_end) == (2016, 2020)


def test_local_history_is_append_only_and_supabase_holds_no_daily_history():
    c = _conn()
    d = _daily("X", "2024-01-01", "2024-01-03", "rain_mm", lambda x: 1.0)
    d["fetched_at"] = "t1"
    assert store.local_append("weather_daily", d, ["cell_id", "date", "variable"]) == 3
    d2 = d.copy()
    d2["value"], d2["fetched_at"] = 99.0, "t2"
    assert store.local_append("weather_daily", pd.concat([d2, d2]), ["cell_id", "date", "variable"]) == 0  # never overwritten
    v = store.local_daily(["X"])
    assert (v.value == 1.0).all() and len(v) == 3 and str(store.local_dir()).endswith("weather_local")
    assert c.execute("SELECT to_regclass('weather_daily')").fetchone()[0] is None        # no daily history in Supabase
    dup = pd.concat([d, d])
    assert I.season_aggregates(dup.assign(date=pd.to_datetime(dup.date)), [2024], "t").n_days.max() <= 31


def test_dry_run_and_indicators_definitions():
    r = pd.Series([5.0, 0, 0, 1.0, 0], index=pd.date_range("2024-06-01", periods=5))
    assert I.dry_run_ending(r, pd.Timestamp("2024-06-05")) == 4
    assert I.dry_run_ending(r, pd.Timestamp("2024-06-09")) is None             # no value that day -> unknown
    assert all(k in I.DEFINITIONS for k in ("rain_7d_mm", "consecutive_dry_days", "season_rain_deficit_pct"))


# ------------------------------------------------------------------ phase 2-4: analytics, forecasting, alerts
def test_spearman_insufficient_and_stress_rules_are_proxies():
    from backend.weather import analytics as WA
    r = WA.spearman([1, 2, 3, 4], [2, 1, 4, 3])
    assert r["status"].startswith("insufficient") and r["rho"] is None and r["n"] == 4 and "causation" in r["note"]
    ok = WA.spearman(range(12), [x * 2 + (x % 3) for x in range(12)])
    assert ok["status"] == "ok" and ok["rho"] > 0.9 and ok["ci90"][0] <= ok["rho"] <= ok["ci90"][1]
    m = WA.stress_modifier({"rain_post_anom_pct": -35.0, "heat_days_pre": 40.0, "heat_days_normal": 30.0,
                            "summer_deepening_m": 0.8, "monsoon_rise_m": -0.2, "year": 2024})
    assert m["modifier"] == "elevated" and m["rules_fired"] == ["R1_low_rain_high_heat_declining"]
    assert "PROXY" in m["label"] and len(m["evidence"]) == 4
    g = WA.stress_modifier({"rain_post_anom_pct": 12.0, "heat_days_pre": 10.0, "heat_days_normal": 30.0,
                            "summer_deepening_m": -0.1, "monsoon_rise_m": 1.5})
    assert g["modifier"] == "improving"


def test_seasonal_weather_features_have_no_leakage():
    from backend.forecast import seasonal as sfc
    rng = np.random.default_rng(1)
    rows, wrows = [], []
    for s in range(30):
        for y in range(2015, 2023):
            for sea, off in (("pre", 2.0), ("post", 0.0)):
                rows.append({"station_id": f"s{s}", "year": y, "season": sea, "usable": True,
                             "value_clean_m": 10 + off + rng.normal()})
                wrows.append({"station_id": f"s{s}", "year": y, "season": sea, "rain_mm": rng.uniform(0, 900),
                              "rain_anom_pct": rng.normal(0, 20), "tmax_c": 35 + rng.normal(), "rain_normal_mm": 700.0})
    pn = sfc.panel(pd.DataFrame(rows), pd.DataFrame(wrows))
    A, P, Wd = pn["A"], pn["P"], pn["W"]
    for h in (1, P):
        t = A.shape[1] - 1
        f0 = sfc.features_at(A, t, h, P, Wd)
        assert f0.shape[1] == len(sfc.FEATURES) + len(sfc.WEATHER_FEATURES)
        W2 = {k: v.copy() for k, v in Wd.items()}
        for k in ("rain_mm", "rain_anom_pct", "tmax_c"):
            W2[k][:, t - h + 1:] = 9999.0                    # actual weather after the origin must not matter
        assert np.allclose(f0, sfc.features_at(A, t, h, P, W2), equal_nan=True)
    ev_off, ev_on = sfc.evaluate(pn, 1, use_weather=False), sfc.evaluate(pn, 1, use_weather=True)
    assert ev_off["n_test"] == ev_on["n_test"] and ev_on["weather_features"] and not ev_off["weather_features"]
    assert "forecast_features_on" in config.WEATHER and config.WEATHER["forecast_features_on"] == []   # off by default


def test_daily_weather_columns_never_use_future_values():
    from backend.forecast.data import HORIZONS, temporal_split
    from backend.forecast.features import FeatureBuilder, feature_columns
    d = pd.date_range("2022-01-01", periods=800, freq="D", tz="UTC")
    rng = np.random.default_rng(2)
    p = pd.DataFrame({"date": d, "station_id": "s1", "depth": 10 + np.sin(np.arange(800) / 58) + rng.normal(0, .05, 800),
                      "rainfall_mm": rng.gamma(0.5, 8, 800), "temp_c": 30 + rng.normal(0, 3, 800),
                      "et_mm": 4 + rng.normal(0, 1, 800)})
    split = temporal_split(p.date, 30)
    fb = FeatureBuilder(HORIZONS).fit(p, split.train_end)
    t = split.dev_start
    p2 = p.copy()
    p2.loc[p2.date > t, ["rainfall_mm", "temp_c", "et_mm"]] = 999.0
    a, _ = fb.transform(p)
    b, _ = fb.transform(p2)
    cols = feature_columns(a)
    assert any(c.startswith(("temp_c", "et_mm")) for c in cols)
    pd.testing.assert_frame_equal(a[a.date == t][cols].reset_index(drop=True), b[b.date == t][cols].reset_index(drop=True))


def _alert_inputs():
    days = pd.date_range("2024-06-01", "2024-08-31", freq="D")
    depth = pd.Series(10 + np.arange(len(days)) * 0.001, index=days)
    rain = pd.Series(np.where(days < pd.Timestamp("2024-07-01"), 20.0, 0.0), index=days)   # dry from July
    tmax = pd.Series(33.0, index=days)
    return depth, rain, tmax


def test_weather_alert_raises_with_evidence_and_separate_state():
    from backend.alerts.engine import AlertEngine
    from backend.alerts import weather as WAl
    c = _conn()
    c.execute("INSERT INTO alert_state(station_id, state, updated_at) VALUES ('V1', '{\"orig\": true}', 't')")
    depth, rain, tmax = _alert_inputs()
    ev, sup = WAl.process_station(AlertEngine(c), "V1", depth, rain, tmax, pd.DataFrame(columns=[
        "year", "season", "variable", "stat", "value"]), pd.DataFrame(columns=["season", "variable", "stat", "value",
                                                                             "low_confidence"]), "X", {"rain_mm": FIX})
    dry = [e for e in ev if e["trigger"] == "weather_dry_spell"]
    assert dry and dry[0]["action"] == "raised" and dry[0]["info"]["proxy"].startswith("proxy")
    assert max(e["info"]["dry_days"] for e in dry) >= 15 and dry[0]["data_category"].startswith("observed")
    a = pd.read_sql_query("SELECT alert_type, message, status FROM alerts", c)
    assert set(a.alert_type) == {"weather_dry_spell"} and json.loads(a.message.iloc[0])["template"] == "alert.weather_dry_spell"
    st = dict(c.execute("SELECT station_id, state FROM alert_state").fetchall())
    assert json.loads(st["V1"]) == {"orig": True} and "weather::V1" in st          # station state untouched
    from backend.i18n.translate import Translator
    msg = json.loads(a.message.iloc[0])
    assert "proxy" in Translator(c).render_alert(msg["template"], msg["params"], "en")["text"]


def test_weather_alert_suppressed_when_weather_missing_or_stale():
    from backend.alerts.engine import AlertEngine
    from backend.alerts import weather as WAl
    c = _conn()
    depth, rain, tmax = _alert_inputs()
    rain = rain[rain.index < "2024-07-05"]                                   # weather stops; groundwater continues
    tmax = tmax.iloc[:0]
    ev, sup = WAl.process_station(AlertEngine(c), "V9", depth, rain, tmax, pd.DataFrame(columns=[
        "year", "season", "variable", "stat", "value"]), pd.DataFrame(columns=["season", "variable", "stat", "value",
                                                                             "low_confidence"]), "X", {})
    assert not [e for e in ev if e["action"] == "raised" and e["info"].get("dry_days", 0) > 14]
    assert sup["rain missing or stale"]["count"] > 40 and sup["temperature missing or stale"]["count"] == len(depth)
    assert c.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0


def test_analytics_exclude_test_stations_and_never_upsample():
    from backend.weather import analytics as WA
    c = _conn()
    _stations(c)
    C.assign(c)
    now = db.now_iso()
    ts = pd.date_range("2023-04-01", "2023-11-30", freq="6h", tz="UTC")
    for sid in ("V1", "R31337_0_S0"):
        for i, t in enumerate(ts[::8]):                                       # one reading per 2 days (sparse)
            c.execute("INSERT INTO readings_clean(station_id, ts, value_raw_m, value_clean_m, label, provisional, "
                      "repaired, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                      (sid, t.isoformat(), 12.0 - i * 0.01, 12.0 - i * 0.01, "NORMAL", False, False, now))
    c.commit()
    L = WA.load(c)
    assert "R31337_0_S0" not in L["daily"] and set(L["daily"]) == {"V1"}
    s = L["daily"]["V1"]
    assert len(s) == len(ts[::8])                                            # one value per real reading day, no fill
    lv = WA.season_levels(L["daily"])
    assert set(lv.season) <= {"pre", "post"} and (lv.n_days >= WA.MIN_WINDOW_DAYS).all() and len(lv) <= 2


# ------------------------------------------------------------------ phase 6: API (roles, provenance, offline cache)
def test_api_roles_provenance_and_offline_cache_fallback(monkeypatch):
    import requests
    from fastapi.testclient import TestClient
    import backend.api.main as m
    from backend.governance import auth
    from backend.weather import jobs as J
    from backend.weather import providers as P

    m.STATE.update({"conn": None, "orch": None, "last_run": None})
    m.preload(with_rag=False, with_forecast=False)
    c = m.STATE["conn"]
    _stations(c)
    C.assign(c)
    cid = "21.00_79.00"
    d = pd.concat([_daily(cid, "2022-12-01", "2024-11-30", "rain_mm", lambda x: 8.0 if x.month in (7, 8) else 0.0),
                   _daily(cid, "2022-12-01", "2024-11-30", "tmax_c", lambda x: 41.0 if x.month == 5 else 30.0)])
    assert J.store_daily(c, d, 2015) == len(d)                                   # local only
    job = J.Job(c, "test")
    J.derived(c, J.load_daily(c, 2015), job, recompute_normals=True)
    J.push_recent(c, job)
    comp = pd.read_sql_query("SELECT * FROM weather_season_agg", c)
    assert len(comp) == comp[["cell_id", "year", "season"]].drop_duplicates().shape[0] and set(comp.cell_id) == {cid}
    assert c.execute("SELECT COUNT(*) FROM weather_sources").fetchone()[0] == 2           # provenance text stored once
    rec = pd.read_sql_query("SELECT * FROM weather_recent", c)
    assert len(rec) == store.RECENT_DAYS and str(rec.date.max()) == "2024-11-30"
    fc = pd.DataFrame({"cell_id": cid, "issued_at": "2026-01-01T00:00:00+00:00", "date": pd.date_range("2026-01-01", periods=7).date,
                       "kind": "forecast", "variable": "rain_mm", "value": 0.0, "category": "forecast", "source": FIX,
                       "resolution": "daily/model grid", "fetched_at": "2026-01-01T00:00:00+00:00", "quality": "OK"})
    store.copy_insert(c, "weather_forecast", fc, list(fc.columns))
    c.commit()
    # offline: the provider fails -> nothing new cached, the last cached forecast is still served
    monkeypatch.setattr(P, "_get", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("offline")))
    assert J.forecast(c, C.cells(c), job) == 0 and any("offline" in x or "forecast" in x for x in job.details["missing"])
    J.snapshots(c, job)
    for u, role in (("pm", "POLICYMAKER"), ("fo", "FIELD_OFFICER"), ("rs", "RESEARCHER")):
        auth.create_user(c, u, role, "password-123")
    c.commit()
    try:
        with TestClient(m.app) as client:
            tok = {u: client.post("/auth/login", json={"username": u, "password": "password-123"}).json()["token"]
                   for u in ("pm", "fo", "rs")}
            h = lambda u: {"Authorization": f"Bearer {tok[u]}"}  # noqa: E731
            assert client.get("/weather/summary").status_code == 401
            assert client.get("/weather/summary", headers=h("fo")).status_code == 403          # no map access
            assert client.get("/weather/skill", headers=h("pm")).status_code == 403           # metrics only
            assert client.get("/weather/skill", headers=h("rs")).status_code == 200
            f = client.get(f"/weather/forecast?cell_id={cid}", headers=h("pm")).json()
            assert f["available"] and f["cached_as_of"].startswith("2026-01-01") and f["stale"] is True
            prov = ("category", "source", "resolution", "fetched_at", "quality")
            assert f["rows"] and all(all(r[k] for k in prov) for r in f["rows"])
            s = client.get("/weather/series?station_id=V1&variable=rain_mm", headers=h("pm")).json()
            assert len(s["rows"]) == store.RECENT_DAYS and s["origin"].startswith("supabase weather_recent")
            assert all(all(r[k] for k in prov) for r in s["rows"])
            s = client.get("/weather/series?station_id=V1&variable=rain_mm&start=2023-01-01&limit=100", headers=h("pm")).json()
            assert len(s["rows"]) == 100 and s["next_offset"] == 100 and s["origin"].startswith("local history")
            assert all(all(r[k] for k in prov) for r in s["rows"])
            a = client.get("/weather/season-agg?station_id=V1&variable=rain_mm&stat=interval_sum", headers=h("pm")).json()
            assert a["rows"] and all(all(r[k] for k in prov) for r in a["rows"])
            assert all(r["normal_low_confidence"] for r in a["rows"])                     # 2 years < 10 -> low confidence
            assert client.get("/weather/series?station_id=atal-r1&variable=rain_mm", headers=h("pm")).status_code == 409
            assert client.get("/weather/series?station_id=R31337_0_S0&variable=rain_mm", headers=h("pm")).status_code == 404
            sm = client.get("/weather/summary", headers=h("pm")).json()
            assert sm["available"] and sm["forecast_stale"] and sm["observed_indicators"]
            for v in sm["observed_indicators"].values():
                assert all(v[k] for k in prov)
            pv = client.get("/weather/provenance", headers=h("pm")).json()
            assert pv["sources"] and all(all(r[k] for k in ("category", "source", "resolution", "fetched_at")) for r in pv["sources"])
            assert {(r["dataset"], r["location_kind"]) for r in pv["coverage"]} == {("atal_seasonal", "no_location"),
                                                                                      ("vidarbha_6hourly", "station_coords")}
    finally:
        m.STATE.update({"conn": None, "orch": None})
