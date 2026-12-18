"""Weather-groundwater analytics (precomputed; endpoints read the stored results).

    python -m backend.weather.analytics          (run.ps1 weather-analytics)

Groundwater input is QC-VALIDATED only (readings_clean labels NORMAL/TRUE_DEPLETION, not provisional), never
upsampled. Seasonal analyses use season-window means of the real 6-hourly readings (>= MIN_WINDOW_DAYS valid days
inside the nominal config.SEASONS window); the Atal seasonal file has no locations, so nothing is joined to it.
Statistics: Spearman rank correlation with n, p-value and a Fisher-z 90% interval; n < min_n_corr -> insufficient.
Correlation is association, not causation. Rainfall is not recharge. Stress indicators are proxies.
"""
from __future__ import annotations

import json
import math
import time

import numpy as np
import pandas as pd

from backend import config, db
from backend.alerts.engine import validated_daily
from backend.weather import indicators as I
from backend.weather import store

W = config.WEATHER
MIN_WINDOW_DAYS = 10
CAUSATION = "Rank correlation describes association, not causation."


def spearman(x, y) -> dict:
    x, y = np.asarray(x, float), np.asarray(y, float)
    ok = np.isfinite(x) & np.isfinite(y)
    n = int(ok.sum())
    out = {"n": n, "method": "spearman", "note": CAUSATION}
    if n < W["min_n_corr"]:
        return {**out, "rho": None, "p": None, "ci90": None, "status": "insufficient (n < %d)" % W["min_n_corr"]}
    from scipy.stats import spearmanr
    r, p = spearmanr(x[ok], y[ok])
    if not np.isfinite(r):
        return {**out, "rho": None, "p": None, "ci90": None, "status": "undefined (constant input)"}
    z, se = math.atanh(max(min(r, 0.999999), -0.999999)), 1.06 / math.sqrt(max(n - 3, 1))
    lo, hi = math.tanh(z - 1.645 * se), math.tanh(z + 1.645 * se)
    conf = "high" if n >= 30 and p < 0.01 else ("moderate" if n >= 10 and p < 0.05 else "low")
    return {**out, "rho": round(float(r), 3), "p": float(p), "ci90": [round(lo, 3), round(hi, 3)], "confidence": conf,
            "status": "ok"}


def theil_sen(x: np.ndarray, y: np.ndarray) -> float | None:
    ok = np.isfinite(y)
    x, y = x[ok], y[ok]
    if len(x) < 10:
        return None
    i, j = np.triu_indices(len(x), 1)
    dx = x[j] - x[i]
    m = dx != 0
    return float(np.median((y[j] - y[i])[m] / dx[m])) if m.any() else None


# ------------------------------------------------------------------ loading (QC-validated, test stations excluded)
def load(conn) -> dict:
    m = store.read(conn, "SELECT station_id, dataset, location_kind, cell_id, district FROM weather_station_cell")
    m = m[~m.station_id.map(store.is_test_station)]
    sids = m[(m.dataset == "vidarbha_6hourly") & m.cell_id.notna()].station_id.tolist()
    clean = store.read(conn, f"SELECT station_id, ts, value_raw_m, label, provisional FROM readings_clean WHERE {store.EXCLUDE_SQL}")
    clean = clean[clean.station_id.isin(sids) & ~clean.station_id.map(store.is_test_station)]
    dup = int(clean.duplicated(["station_id", "ts"]).sum())
    clean = clean.drop_duplicates(["station_id", "ts"])
    daily = {}
    for sid, g in clean.groupby("station_id"):
        d = validated_daily(g)
        if len(d):
            d.index = d.index.tz_convert("Asia/Kolkata").tz_localize(None).normalize()
            daily[sid] = d["depth"].groupby(level=0).mean()
    cells_used = sorted(m[m.station_id.isin(daily)].cell_id.unique())
    wd = store.read(conn, "SELECT cell_id, date, variable, value, quality FROM weather_daily WHERE cell_id = ANY(%s) "
                          "AND date >= '2022-01-01'", (cells_used,)) if cells_used else pd.DataFrame(
        columns=["cell_id", "date", "variable", "value", "quality"])
    wd["date"] = pd.to_datetime(wd["date"])
    wdup = int(wd.duplicated(["cell_id", "date", "variable"]).sum())
    wd = wd.drop_duplicates(["cell_id", "date", "variable"])
    sa = store.read(conn, "SELECT cell_id, year, season, variable, stat, value, quality FROM weather_season_agg "
                          "WHERE cell_id = ANY(%s)", (cells_used,)) if cells_used else pd.DataFrame()
    nm = store.read(conn, "SELECT cell_id, season, variable, stat, value, n_years, low_confidence FROM climatology_normals "
                          "WHERE cell_id = ANY(%s)", (cells_used,)) if cells_used else pd.DataFrame()
    n_atal = int(((m.dataset == "atal_seasonal")).sum())
    n_atal_loc = int(((m.dataset == "atal_seasonal") & m.cell_id.notna()).sum())
    return {"map": m.set_index("station_id"), "daily": daily, "weather": wd, "season_agg": sa, "normals": nm,
            "duplicates": {"readings_clean": dup, "weather_daily": wdup},
            "coverage": {"vidarbha_mapped": len(sids), "vidarbha_qc_validated": len(daily),
                         "atal_total": n_atal, "atal_with_location": n_atal_loc}}


def season_levels(daily: dict) -> pd.DataFrame:
    """Season-window mean depth per station/year from QC-validated daily values (aggregation only)."""
    rows = []
    for sid, s in daily.items():
        for y in sorted(set(s.index.year)):
            for sea in W["cycle"]:
                a, b = I.window(y, sea)
                v = s[(s.index >= a) & (s.index <= b)]
                if len(v) >= MIN_WINDOW_DAYS:
                    rows.append((sid, y, sea, float(v.mean()), len(v)))
    return pd.DataFrame(rows, columns=["station_id", "year", "season", "depth_m", "n_days"])


def _sa(sa: pd.DataFrame, cid, y, sea, var, stat):
    r = sa[(sa.cell_id == cid) & (sa.year == y) & (sa.season == sea) & (sa.variable == var) & (sa.stat == stat)]
    return float(r.value.iloc[0]) if len(r) and pd.notna(r.value.iloc[0]) else np.nan


def _nm(nm: pd.DataFrame, cid, sea, var, stat):
    r = nm[(nm.cell_id == cid) & (nm.season == sea) & (nm.variable == var) & (nm.stat == stat)]
    return (float(r.value.iloc[0]), int(r.n_years.iloc[0]), bool(r.low_confidence.iloc[0])) if len(r) else (np.nan, 0, True)


def seasonal_table(L: dict) -> pd.DataFrame:
    """One row per station-year with groundwater season changes and the interval weather that preceded them."""
    lv = season_levels(L["daily"])
    sa, nm, mp = L["season_agg"], L["normals"], L["map"]
    piv = lv.pivot_table(index=["station_id", "year"], columns="season", values="depth_m")
    rows = []
    for (sid, y), r in piv.iterrows():
        cid, dist = mp.at[sid, "cell_id"], mp.at[sid, "district"]
        pre, post = r.get("pre", np.nan), r.get("post", np.nan)
        prev_post = piv["post"].get((sid, y - 1), np.nan) if "post" in piv else np.nan
        next_pre = piv["pre"].get((sid, y + 1), np.nan) if "pre" in piv else np.nan
        rain_post = _sa(sa, cid, y, "post", "rain_mm", "interval_sum")
        rain_norm, ny, low = _nm(nm, cid, "post", "rain_mm", "interval_sum")
        rows.append({
            "station_id": sid, "district": dist, "cell_id": cid, "year": int(y),
            "monsoon_rise_m": pre - post,                         # + = level rose (depth decreased) pre -> post
            "summer_deepening_m": pre - prev_post,                # + = deepened from previous post-monsoon to pre
            "next_season_change_m": next_pre - post,              # + = deepened after this monsoon
            "rain_interval_post_mm": rain_post,
            "rain_post_anom_pct": 100 * (rain_post / rain_norm - 1) if rain_norm and np.isfinite(rain_norm) else np.nan,
            "rain_normal_years": ny, "rain_normal_low_confidence": low,
            "tmax_mean_pre_c": _sa(sa, cid, y, "pre", "tmax_c", "interval_mean"),
            "heat_days_pre": _sa(sa, cid, y, "pre", "tmax_c", "interval_heat_days"),
            "et0_pre_mm": _sa(sa, cid, y, "pre", "et0_mm", "interval_sum"),
        })
    t = pd.DataFrame(rows)
    if len(t):
        # post-monsoon recovery vs the station's own history (percentile among its years)
        t["recovery_pctile_own_history"] = t.groupby("station_id")["monsoon_rise_m"].rank(pct=True) * 100
        t["own_history_years"] = t.groupby("station_id")["monsoon_rise_m"].transform("count")
    return t


def rain_response_lag(s: pd.Series, rain: pd.Series, max_lag: int = 30) -> dict:
    """Lag (days) at which daily rainfall best correlates with the subsequent level RISE, Jun-Oct, from real
    timestamps (daily means of QC-valid readings; days without readings are skipped, not filled)."""
    d = s.asfreq("1D")
    rise = -(d.diff())                                          # + = water table rose that day
    best = None
    out = []
    for lag in range(0, max_lag + 1):
        y = rise.shift(-lag)
        df = pd.concat([rain, y], axis=1, keys=["rain", "rise"]).dropna()
        df = df[df.index.month.isin([6, 7, 8, 9, 10])]
        if len(df) < 30:
            continue
        c = spearman(df.rain, df.rise)
        out.append((lag, c["rho"], c["n"]))
        if c["rho"] is not None and (best is None or c["rho"] > best[1]["rho"]):
            best = (lag, c)
    if best is None:
        return {"status": "insufficient overlapping monsoon days", "n": 0}
    return {"lag_days": best[0], **best[1], "profile": [{"lag": a, "rho": b, "n": c} for a, b, c in out]}


def summer_slopes(L: dict) -> pd.DataFrame:
    rows = []
    for sid, s in L["daily"].items():
        cid = L["map"].at[sid, "cell_id"]
        tx = L["weather"][(L["weather"].cell_id == cid) & (L["weather"].variable == "tmax_c")].set_index("date")["value"]
        for y in sorted(set(s.index.year)):
            a, b = pd.Timestamp(y, 3, 1), pd.Timestamp(y, 5, 31)
            v = s[(s.index >= a) & (s.index <= b)]
            if len(v) < 30:
                continue
            slope = theil_sen((v.index - a).days.to_numpy(float), v.to_numpy(float))
            t = tx[(tx.index >= a) & (tx.index <= b)]
            rows.append({"station_id": sid, "district": L["map"].at[sid, "district"], "year": y,
                         "slope_cm_per_day": None if slope is None else slope * 100, "n_days": len(v),
                         "tmax_mean_c": float(t.mean()) if len(t) >= 80 else np.nan,
                         "heat_days": float((t >= W["heat_day_c"]).sum()) if len(t) >= 80 else np.nan})
    return pd.DataFrame(rows)


def stress_modifier(row: dict) -> dict:
    """Named, transparent weather-stress rules (proxy indicator, not an official drought assessment)."""
    ev, rules = [], []
    def_pct = row.get("rain_post_anom_pct")
    hot = row.get("heat_days_pre") is not None and np.isfinite(row.get("heat_days_pre", np.nan)) and \
        row["heat_days_pre"] >= row.get("heat_days_normal", np.inf)
    declining = np.isfinite(row.get("summer_deepening_m", np.nan)) and row["summer_deepening_m"] > 0
    recovering = np.isfinite(row.get("monsoon_rise_m", np.nan)) and row["monsoon_rise_m"] > 0
    low_rain = def_pct is not None and np.isfinite(def_pct) and def_pct <= W["deficit_pct"]
    good_rain = def_pct is not None and np.isfinite(def_pct) and def_pct >= 0
    ev += [{"component": "rain_post_anom_pct", "value": None if def_pct is None or not np.isfinite(def_pct) else round(def_pct, 1),
            "threshold": W["deficit_pct"], "source": "IMD gridded rainfall vs 1991-2020 normal"},
           {"component": "heat_days_pre", "value": row.get("heat_days_pre"), "threshold": row.get("heat_days_normal"),
            "source": f"IMD Tmax >= {W['heat_day_c']} C, Dec-May interval vs normal"},
           {"component": "summer_deepening_m", "value": row.get("summer_deepening_m"), "threshold": 0.0,
            "source": "QC-validated season-window means"},
           {"component": "monsoon_rise_m", "value": row.get("monsoon_rise_m"), "threshold": 0.0,
            "source": "QC-validated season-window means"}]
    if low_rain and hot and declining:
        rules.append("R1_low_rain_high_heat_declining")
        level = "elevated"
    elif low_rain and declining:
        rules.append("R2_low_rain_declining")
        level = "watch"
    elif good_rain and recovering:
        rules.append("R3_rain_and_recovery")
        level = "improving"
    else:
        level = "neutral"
    known = sum(e["value"] is not None and not (isinstance(e["value"], float) and not np.isfinite(e["value"])) for e in ev)
    return {"modifier": level, "rules_fired": rules, "evidence": ev, "components_available": known,
            "label": "Weather-stress PROXY indicator (not an IMD/CGWB drought assessment)",
            "year": row.get("year")}


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (float, np.floating)):
        return None if not math.isfinite(float(o)) else round(float(o), 4)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    return o


def run(conn=None) -> dict:
    own = conn is None
    conn = conn or db.connect()
    t0 = time.time()
    L = load(conn)
    now = db.now_iso()
    res: list[tuple] = []

    def put(scope, key, analysis, payload, n=None):
        res.append((scope, key, analysis, n, json.dumps(_clean(payload)), now))

    T = seasonal_table(L)
    meta = {"coverage": L["coverage"], "duplicates_dropped": L["duplicates"], "qc_rule": "labels NORMAL/TRUE_DEPLETION, "
            "not provisional", "season_window_min_days": MIN_WINDOW_DAYS,
            "atal": "0 of %d Atal wells have a location; no weather is joined to the Atal seasonal series"
                    % L["coverage"]["atal_total"]}
    put("all", "ALL", "meta", meta)
    if len(T):
        put("all", "ALL", "rain_vs_monsoon_rise", {**spearman(T.rain_interval_post_mm, T.monsoon_rise_m),
            "x": "Jun-Nov interval rainfall (mm, IMD observed)", "y": "pre->post-monsoon rise (m, + = rose)",
            "points": T[["station_id", "district", "year", "rain_interval_post_mm", "monsoon_rise_m"]].to_dict("records")},
            int(T[["rain_interval_post_mm", "monsoon_rise_m"]].dropna().shape[0]))
        put("all", "ALL", "rain_anomaly_vs_rise", {**spearman(T.rain_post_anom_pct, T.monsoon_rise_m),
            "x": "Jun-Nov rainfall anomaly vs 1991-2020 normal (%)", "y": "pre->post-monsoon rise (m)"})
        put("all", "ALL", "summer_heat_vs_deepening", {**spearman(T.tmax_mean_pre_c, T.summer_deepening_m),
            "x": "Dec-May mean Tmax (C, IMD)", "y": "post(Y-1)->pre(Y) deepening (m)",
            "points": T[["station_id", "district", "year", "tmax_mean_pre_c", "summer_deepening_m"]].to_dict("records")})
        put("all", "ALL", "summer_et0_vs_deepening", {**spearman(T.et0_pre_mm, T.summer_deepening_m),
            "x": "Dec-May ET0 total (mm, ERA5/ERA5-Land reanalysis)", "y": "post(Y-1)->pre(Y) deepening (m)"})
        put("all", "ALL", "deficit_vs_next_season", {**spearman(T.rain_post_anom_pct, T.next_season_change_m),
            "x": "Jun-Nov rainfall anomaly (%)", "y": "post(Y)->pre(Y+1) change (m, + = deeper)",
            "points": T[["station_id", "district", "year", "rain_post_anom_pct", "next_season_change_m"]].to_dict("records")})
        put("all", "ALL", "post_monsoon_recovery", {
            "rows": T[["station_id", "district", "year", "monsoon_rise_m", "recovery_pctile_own_history",
                       "own_history_years", "rain_post_anom_pct"]].to_dict("records"),
            "note": f"percentile within the station's own years; own_history_years < {W['min_n_corr']} = insufficient"})
        dist = T.groupby(["district", "year"]).agg(stations=("station_id", "nunique"),
                                                   rain_anom_pct=("rain_post_anom_pct", "median"),
                                                   monsoon_rise_m=("monsoon_rise_m", "median"),
                                                   summer_deepening_m=("summer_deepening_m", "median")).reset_index()
        put("all", "ALL", "district_season_comparison", {"rows": dist.to_dict("records"),
            "note": "medians across QC-validated stations; districts with 1-2 stations are not representative"})
        for d, g in T.groupby("district"):
            put("district", d, "rain_vs_monsoon_rise", spearman(g.rain_interval_post_mm, g.monsoon_rise_m), len(g))
    S = summer_slopes(L)
    if len(S):
        put("all", "ALL", "summer_tmax_vs_decline_slope", {**spearman(S.tmax_mean_c, S.slope_cm_per_day),
            "x": "Mar-May mean Tmax (C)", "y": "Mar-May Theil-Sen slope (cm/day, + = deepening)",
            "points": S.to_dict("records")})
    lags = []
    for sid, s in L["daily"].items():
        cid = L["map"].at[sid, "cell_id"]
        rain = L["weather"][(L["weather"].cell_id == cid) & (L["weather"].variable == "rain_mm")].set_index("date")["value"]
        r = rain_response_lag(s, rain)
        put("station", sid, "rain_response_lag", r, r.get("n"))
        if r.get("lag_days") is not None:
            lags.append(r["lag_days"])
    put("all", "ALL", "rain_response_lag_summary", {"stations": len(lags), "median_lag_days": float(np.median(lags)) if lags else None,
        "iqr": [float(np.percentile(lags, 25)), float(np.percentile(lags, 75))] if lags else None,
        "method": "lag maximising Spearman(rain_t, level rise_{t+lag}), Jun-Oct, daily means of QC-valid readings"})
    # weather-stress modifier per station (latest year with data) + normals for heat days
    if len(T):
        mods = []
        for sid, g in T.sort_values("year").groupby("station_id"):
            r = g.iloc[-1].to_dict()
            hn, _, _ = _nm(L["normals"], r["cell_id"], "pre", "tmax_c", "interval_heat_days")
            r["heat_days_normal"] = hn
            m = stress_modifier(r)
            mods.append(m["modifier"])
            put("station", sid, "weather_stress", m)
            put("station", sid, "seasonal_weather_level", {"rows": g.to_dict("records")}, len(g))
        put("all", "ALL", "weather_stress_distribution", {k: mods.count(k) for k in set(mods)}, len(mods))
    df = pd.DataFrame(res, columns=["scope", "key", "analysis", "n", "payload", "computed_at"])
    store.copy_insert(conn, "weather_gw_analytics", df, list(df.columns), conflict="UPDATE", key=["scope", "key", "analysis"])
    conn.commit()
    out = {"rows": len(df), "seconds": round(time.time() - t0, 1), **meta}
    if own:
        conn.close()
    return out


if __name__ == "__main__":
    print(json.dumps(run(), indent=1, default=str))
