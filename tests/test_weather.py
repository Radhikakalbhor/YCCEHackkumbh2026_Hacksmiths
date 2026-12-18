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


def test_weather_daily_is_append_only_and_duplicates_guarded():
    c = _conn()
    d = _daily("X", "2024-01-01", "2024-01-03", "rain_mm", lambda x: 1.0)
    d["fetched_at"] = "t1"
    cols = ["cell_id", "date", "variable", "value", "category", "source", "resolution", "fetched_at", "quality"]
    assert store.copy_insert(c, "weather_daily", d, cols) == 3
    d2 = d.copy()
    d2["value"], d2["fetched_at"] = 99.0, "t2"
    assert store.copy_insert(c, "weather_daily", pd.concat([d2, d2]), cols) == 0   # never overwritten
    c.commit()
    v = pd.read_sql_query("SELECT value FROM weather_daily", c)
    assert (v.value == 1.0).all() and len(v) == 3
    dup = pd.concat([d, d])
    assert I.season_aggregates(dup.assign(date=pd.to_datetime(dup.date)), [2024], "t").n_days.max() <= 31


def test_dry_run_and_indicators_definitions():
    r = pd.Series([5.0, 0, 0, 1.0, 0], index=pd.date_range("2024-06-01", periods=5))
    assert I.dry_run_ending(r, pd.Timestamp("2024-06-05")) == 4
    assert I.dry_run_ending(r, pd.Timestamp("2024-06-09")) is None             # no value that day -> unknown
    assert all(k in I.DEFINITIONS for k in ("rain_7d_mm", "consecutive_dry_days", "season_rain_deficit_pct"))
