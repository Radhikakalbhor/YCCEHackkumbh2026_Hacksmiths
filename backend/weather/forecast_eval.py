"""Weather-augmented vs groundwater-only forecasts on the SAME blind temporal holdout (real QC-validated data).

    python -m backend.weather.forecast_eval

6-hourly/daily pipeline (existing FeatureBuilder + models): weather enters as rainfall_mm / temp_c / et_mm columns,
which the FeatureBuilder uses only through trailing windows ending at the origin, plus rainfall climatology fit on
train for the future window. Groundwater-only = the same panel without weather columns. Same split, same embargo.
Seasonal pipeline: season-window means of QC-valid readings; weather = origin-period interval weather + target
normal. Results -> eval/weather_forecast_report.json and weather_gw_analytics (all/ALL/forecast_skill).
"""
from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd

from backend import config, db
from backend.forecast import metrics as M
from backend.forecast import seasonal as sfc
from backend.forecast.data import HORIZONS, assert_no_future, temporal_split
from backend.forecast.features import FeatureBuilder, feature_columns
from backend.forecast.models import RF, XGB, Persistence, SeasonalMean
from backend.weather import analytics as WA
from backend.weather import store

EVAL_H = {"7d": 7, "1m": 30}          # 6m is not evaluable on ~3 years of data with a 182-day embargo


def daily_panel(L: dict, with_weather: bool) -> pd.DataFrame:
    rows = []
    wx = L["weather"]
    for sid, s in L["daily"].items():
        idx = pd.date_range(s.index.min(), s.index.max(), freq="D")
        g = pd.DataFrame({"date": idx, "depth": s.reindex(idx).to_numpy(), "station_id": sid})
        if with_weather:
            cid = L["map"].at[sid, "cell_id"]
            for var, col in (("rain_mm", "rainfall_mm"), ("tmax_c", "temp_c"), ("et0_mm", "et_mm")):
                w = wx[(wx.cell_id == cid) & (wx.variable == var)].set_index("date")["value"]
                if len(w):
                    g[col] = w.reindex(idx).to_numpy()
        rows.append(g)
    p = pd.concat(rows, ignore_index=True)
    p["date"] = pd.to_datetime(p["date"]).dt.tz_localize("UTC")
    return p.sort_values(["station_id", "date"]).reset_index(drop=True)


def eval_daily(L: dict) -> dict:
    base = daily_panel(L, False)
    split = temporal_split(base.date, max(EVAL_H.values()))
    out = {"split": {k: str(v) for k, v in split.__dict__.items()}, "stations": base.station_id.nunique(), "horizons": {}}
    preds = {}
    for variant in ("groundwater_only", "weather"):
        p = daily_panel(L, variant == "weather")
        fb = FeatureBuilder(HORIZONS).fit(p, split.train_end)          # climatology/SPI fit on train only
        X, Y = fb.transform(p)
        assert_no_future(X["feature_max_ts"], X["date"])
        feats = feature_columns(X)
        wcols = [c for c in feats if c.startswith(("rain_", "spi", "temp_c", "et_mm"))]
        tr = np.zeros(len(X), bool)
        Ytr = Y.copy()
        for name, h in HORIZONS.items():
            mk = split.masks(X["date"], h)
            Ytr.loc[~mk["train"], name] = np.nan
            tr |= mk["train"]
        te = split.masks(X["date"], 0)["test"]
        models = {"persistence": Persistence(HORIZONS), "seasonal_mean": SeasonalMean(HORIZONS),
                  "xgboost": XGB(HORIZONS, feats, 0), "random_forest": RF(HORIZONS, feats, 0)}
        for name, m in models.items():
            m.fit(X[tr], Ytr[tr])
            pr = m.predict(X[te])
            for hn in EVAL_H:
                preds[(variant, name, hn)] = (X.loc[te, ["station_id", "date"]].reset_index(drop=True),
                                              X.loc[te, "depth_now"].to_numpy(), Y.loc[te, hn].to_numpy(), pr[hn].to_numpy())
        out[f"features_{variant}"] = {"n": len(feats), "weather_derived": wcols if variant == "weather" else []}
    for hn in EVAL_H:
        rows = {}
        # common rows: identical origins in both variants with a known target
        k0 = preds[("groundwater_only", "persistence", hn)]
        ok = np.isfinite(k0[2])
        dnow = k0[1]
        yt = dnow + k0[2]
        pers = dnow
        for (variant, name, h2), (_, dn, yd, pd_) in preds.items():
            if h2 != hn:
                continue
            yp = dn + pd_
            m = ok & np.isfinite(yp)
            rows[f"{name}|{variant}"] = {"rmse": M.rmse(yt[m], yp[m]), "mae": M.mae(yt[m], yp[m]),
                                         "skill_vs_persistence": M.skill(yt[m], yp[m], pers[m]), "n": int(m.sum())}
        out["horizons"][hn] = rows
    return out


def eval_seasonal(L: dict) -> dict:
    lv = WA.season_levels(L["daily"])
    if lv.empty:
        return {"note": "no season-window levels"}
    clean = lv.rename(columns={"depth_m": "value_clean_m"}).assign(usable=True)
    T = WA.seasonal_table(L)
    sa, nm, mp = L["season_agg"], L["normals"], L["map"]
    wrows = []
    for sid in lv.station_id.unique():
        cid = mp.at[sid, "cell_id"]
        for y in range(int(lv.year.min()) - 1, int(lv.year.max()) + 2):
            for sea in config.WEATHER["cycle"]:
                rain = WA._sa(sa, cid, y, sea, "rain_mm", "interval_sum")
                norm = WA._nm(nm, cid, sea, "rain_mm", "interval_sum")[0]
                wrows.append({"station_id": sid, "year": y, "season": sea, "rain_mm": rain,
                              "rain_anom_pct": 100 * (rain / norm - 1) if np.isfinite(rain) and norm else np.nan,
                              "tmax_c": WA._sa(sa, cid, y, sea, "tmax_c", "interval_mean"), "rain_normal_mm": norm})
    wdf = pd.DataFrame(wrows)
    pn = sfc.panel(clean, wdf)
    out = {"periods": [sfc.period_of(pn, t) for t in range(pn["t_last"] + 1)], "stations": len(pn["sids"]),
           "test_years": 1, "horizons": {}, "rows_used": len(T)}
    for hname, h in {"next_season": 1, "next_year": pn["P"]}.items():
        res = {}
        for variant, use in (("groundwater_only", False), ("weather", True)):
            ev = sfc.evaluate(pn, h, use_weather=use, test_years=1)
            res[variant] = {k: ev.get(k) for k in ("n_train", "n_test", "note", "split")}
            res[variant]["models"] = ev.get("models", {})
        out["horizons"][hname] = res
    return out


def decide(daily: dict, seas: dict) -> dict:
    """Weather features stay OFF for a horizon unless the best weather model beats the best groundwater-only model."""
    dec = {}
    for hn, rows in daily.get("horizons", {}).items():
        gw = min((v["rmse"], k) for k, v in rows.items() if k.endswith("groundwater_only") and v["n"])
        wx = min((v["rmse"], k) for k, v in rows.items() if k.endswith("|weather") and v["n"])
        dec[f"daily_{hn}"] = {"best_groundwater_only": gw[1], "rmse_gw": gw[0], "best_weather": wx[1], "rmse_weather": wx[0],
                              "delta_rmse": wx[0] - gw[0], "weather_on": bool(wx[0] < gw[0])}
    for hn, r in seas.get("horizons", {}).items():
        g, w = r["groundwater_only"]["models"], r["weather"]["models"]
        if g and w:
            bg, bw = min(g, key=lambda k: g[k]["rmse"]), min(w, key=lambda k: w[k]["rmse"])
            dec[f"seasonal_{hn}"] = {"best_groundwater_only": bg, "rmse_gw": g[bg]["rmse"], "best_weather": bw,
                                     "rmse_weather": w[bw]["rmse"], "delta_rmse": w[bw]["rmse"] - g[bg]["rmse"],
                                     "weather_on": bool(w[bw]["rmse"] < g[bg]["rmse"] and bw not in sfc.MODELS[:3])}
        else:
            dec[f"seasonal_{hn}"] = {"weather_on": False, "why": r["groundwater_only"].get("note") or "not evaluable"}
    return dec


def _safe(o):
    if isinstance(o, dict):
        return {str(k): _safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_safe(v) for v in o]
    if isinstance(o, (float, np.floating)):
        return None if not math.isfinite(float(o)) else round(float(o), 4)
    if isinstance(o, np.integer):
        return int(o)
    return o


def run() -> dict:
    conn = db.connect()
    L = WA.load(conn)
    rep = {"data": L["coverage"], "daily": eval_daily(L), "seasonal": eval_seasonal(L)}
    rep["decision"] = decide(rep["daily"], rep["seasonal"])
    rep["notes"] = ["Same blind holdout for both variants; embargo >= horizon; climatology fit on train only.",
                    "Future weather never used: target periods enter only via climatological normals.",
                    "GRU/hybrid models not re-trained for this comparison (tabular + baselines only).",
                    "6m horizon not evaluable: ~3 years of QC-validated data with a 182-day embargo."]
    rep = _safe(rep)
    (config.ROOT / "eval" / "weather_forecast_report.json").write_text(json.dumps(rep, indent=1))
    df = pd.DataFrame([("all", "ALL", "forecast_skill", None, json.dumps(rep), db.now_iso())],
                      columns=["scope", "key", "analysis", "n", "payload", "computed_at"])
    store.copy_insert(conn, "weather_gw_analytics", df, list(df.columns), conflict="UPDATE", key=["scope", "key", "analysis"])
    conn.commit()
    conn.close()
    return rep


if __name__ == "__main__":
    r = run()
    print(json.dumps(r["decision"], indent=1))
