"""Seasonal / annual forecasting for year + season series (§3.4 adapted to coarse resolution).

Periods are indexed t = year·P + rank(season) (P = seasons present in the data). Horizons:
  next_season  h = 1      (e.g. post-monsoon 2022 → pre-monsoon 2023)
  next_year    h = P      (same season, one year ahead)
A forecast for target t uses ONLY values at periods ≤ t − h (the forecast origin). Models:
  persistence (last known value), seasonal_naive (latest same-season value), climatology (same-season mean so far),
  xgboost and random_forest (pooled across stations, predict the change from the last known value).
Evaluation: strict temporal holdout — test targets are the last 2 years; training targets satisfy
t ≤ min(test t) − h (embargo: every training target was observable at the earliest test origin). Intervals are
split-conformal (90%) from a calibration block before the test block, fit with the same embargo.
Stations with < SEASONAL_MIN_YEARS_CONFIDENT usable years are marked low_confidence.
"""
from __future__ import annotations

import json
import math
import warnings

import numpy as np
import pandas as pd

from backend import config

SEED = 42
FEATURES = ["last", "age", "lag0", "lag1", "lag2", "lag3", "ss1", "ss2", "ss_mean", "st_mean", "ss_slope",
            "n_hist", "season_code", "h"]
MODELS = ["persistence", "seasonal_naive", "climatology", "xgboost", "random_forest"]
# Optional weather features (only values observable at the forecast origin; the target period enters only through
# its climatological normal, never its actual weather). Off unless config.WEATHER["forecast_features_on"] lists the
# horizon AND weather arrays are supplied.
WEATHER_FEATURES = ["w_rain_origin", "w_rain_anom_origin", "w_tmax_origin", "w_clim_rain_target"]


# ---------------------------------------------------------------- panel
def panel(clean: pd.DataFrame, weather: pd.DataFrame | None = None) -> dict:
    """usable readings → dense array A[station, t] (NaN where missing/flagged) + index metadata.
    weather (optional): station_id, year, season, rain_mm, rain_anom_pct, tmax_c, rain_normal_mm — interval weather
    preceding each survey period; becomes arrays W[name][station, t] and the per-season rain normal."""
    u = clean[clean["usable"].astype(bool)].copy()
    present = [s for s in sorted(config.SEASONS, key=lambda k: config.SEASONS[k]["order"])
               if s in set(clean["season"])]
    P = max(len(present), 1)
    rank = {s: i for i, s in enumerate(present)}
    y0 = int(clean["year"].min())
    T = (int(clean["year"].max()) - y0 + 1) * P
    sids = sorted(clean["station_id"].astype(str).unique())
    pos = {s: i for i, s in enumerate(sids)}
    A = np.full((len(sids), T), np.nan)
    if len(u):
        ti = (u["year"].astype(int) - y0) * P + u["season"].map(rank)
        A[u["station_id"].astype(str).map(pos).to_numpy(), ti.to_numpy()] = u["value_clean_m"].astype(float).to_numpy()
    # the last period that has any reading at all (usable or not) is the data's "now"
    ti_all = (clean["year"].astype(int) - y0) * P + clean["season"].map(rank)
    out = {"A": A, "sids": sids, "seasons": present, "P": P, "year0": y0, "t_last": int(ti_all.max())}
    if weather is not None and len(weather):
        w = weather[weather["station_id"].astype(str).isin(pos) & weather["season"].isin(rank)]
        w = w.drop_duplicates(["station_id", "year", "season"])
        Tw = T + 2 * P                                         # room for forecast targets beyond the data
        si = w["station_id"].astype(str).map(pos).to_numpy()
        ti = ((w["year"].astype(int) - y0) * P + w["season"].map(rank)).to_numpy()
        keep = (ti >= 0) & (ti < Tw)
        Wd = {}
        for name in ("rain_mm", "rain_anom_pct", "tmax_c", "rain_normal_mm"):
            arr = np.full((len(sids), Tw), np.nan)
            if name in w:
                arr[si[keep], ti[keep]] = pd.to_numeric(w[name], errors="coerce").to_numpy(float)[keep]
            Wd[name] = arr
        out["W"] = Wd
    return out


def period_of(pn: dict, t: int) -> tuple[int, str]:
    return pn["year0"] + t // pn["P"], pn["seasons"][t % pn["P"]]


def features_at(A: np.ndarray, t: int, h: int, P: int, W: dict | None = None) -> np.ndarray:
    """Feature matrix (stations × FEATURES [+ WEATHER_FEATURES]) for target period t using only columns ≤ t − h.
    Weather: observed interval weather at the ORIGIN period o and the climatological normal of the target period."""
    f = _features_gw(A, t, h, P)
    if W is None:
        return f
    o = t - h
    wf = np.full((A.shape[0], len(WEATHER_FEATURES)), np.nan)
    if o >= 0:
        wf[:, 0] = W["rain_mm"][:, o]
        wf[:, 1] = W["rain_anom_pct"][:, o]
        wf[:, 2] = W["tmax_c"][:, o]
    if t < W["rain_normal_mm"].shape[1]:
        wf[:, 3] = W["rain_normal_mm"][:, t]                  # normal (1991-2020 climatology), not actual weather
    return np.c_[f, wf]


def _features_gw(A: np.ndarray, t: int, h: int, P: int) -> np.ndarray:
    o = t - h
    H = A[:, :o + 1] if o >= 0 else A[:, :0]
    n, m = A.shape[0], H.shape[1]
    f = np.full((n, len(FEATURES)), np.nan)
    if m == 0:
        return f
    known = np.isfinite(H)
    idx_last = np.where(known.any(1), m - 1 - np.argmax(known[:, ::-1], axis=1), -1)
    has = idx_last >= 0
    f[has, 0] = H[has, idx_last[has]]
    f[has, 1] = o - idx_last[has]
    for k in range(4):
        if o - k >= 0:
            f[:, 2 + k] = H[:, o - k]
    ss_idx = [t - j * P for j in range(1, 20) if 0 <= t - j * P <= o]
    if ss_idx:
        f[:, 6] = H[:, ss_idx[0]]
        if len(ss_idx) > 1:
            f[:, 7] = H[:, ss_idx[1]]
        S = H[:, sorted(ss_idx)]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            f[:, 8] = np.nanmean(S, axis=1)
            if S.shape[1] >= 3:
                x = np.arange(S.shape[1], dtype=float)
                ok = np.isfinite(S)
                cnt = ok.sum(1)
                xm = np.where(ok, x, 0).sum(1) / np.maximum(cnt, 1)
                ym = np.where(ok, S, 0).sum(1) / np.maximum(cnt, 1)
                num = np.where(ok, (x - xm[:, None]) * (S - ym[:, None]), 0).sum(1)
                den = np.where(ok, (x - xm[:, None]) ** 2, 0).sum(1)
                f[:, 10] = np.where((cnt >= 3) & (den > 0), num / np.where(den > 0, den, 1), np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        f[:, 9] = np.nanmean(H, axis=1)
    f[:, 11] = known.sum(1)
    f[:, 12] = t % P
    f[:, 13] = h
    return f


def dataset(A: np.ndarray, targets: list[int], h: int, P: int, W: dict | None = None
            ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    X, y, rows = [], [], []
    for t in targets:
        if t - h < 0 or t >= A.shape[1]:
            continue
        f = features_at(A, t, h, P, W)
        ok = np.isfinite(A[:, t]) & np.isfinite(f[:, 0])
        X.append(f[ok]), y.append(A[ok, t]), rows.append(np.c_[np.flatnonzero(ok), np.full(ok.sum(), t)])
    if not X:
        return np.empty((0, len(FEATURES) + (len(WEATHER_FEATURES) if W is not None else 0))), np.empty(0), np.empty((0, 2), int)
    return np.vstack(X), np.concatenate(y), np.vstack(rows).astype(int)


# ---------------------------------------------------------------- models
def _baseline(name: str, X: np.ndarray) -> np.ndarray:
    last = X[:, 0]
    col = {"persistence": 0, "seasonal_naive": 6, "climatology": 8}[name]
    v = X[:, col]
    return np.where(np.isfinite(v), v, last)


def fit(name: str, X: np.ndarray, y: np.ndarray):
    if name in ("persistence", "seasonal_naive", "climatology"):
        return name
    d = y - X[:, 0]                                       # learn the change from the last known value
    if name == "xgboost":
        import xgboost as xgb
        m = xgb.XGBRegressor(n_estimators=300, max_depth=4, learning_rate=0.05, subsample=0.8, colsample_bytree=0.8,
                             min_child_weight=5, random_state=SEED, n_jobs=0, tree_method="hist")
        m.fit(X, d)
        return m
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import make_pipeline
    m = make_pipeline(SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
                      RandomForestRegressor(n_estimators=150, max_depth=12, min_samples_leaf=5, random_state=SEED,
                                            n_jobs=-1))
    m.fit(X, d)
    return m


def predict(model, X: np.ndarray) -> np.ndarray:
    if isinstance(model, str):
        return _baseline(model, X)
    return X[:, 0] + model.predict(X)


def _rmse(a, b) -> float:
    return float(np.sqrt(np.mean((a - b) ** 2))) if len(a) else float("nan")


# ---------------------------------------------------------------- evaluation + production forecast
def split(t_last: int, P: int, h: int, test_years: int = 2) -> dict:
    test = list(range(t_last - test_years * P + 1, t_last + 1))
    train_max = test[0] - h                               # embargo
    cal = list(range(train_max - P + 1, train_max + 1))   # last year of the training window
    return {"test": test, "train": list(range(0, train_max + 1)), "cal": cal,
            "fit_for_cal": list(range(0, cal[0] - h + 1))}


def evaluate(pn: dict, h: int, use_weather: bool = False, test_years: int = 2) -> dict:
    A, P = pn["A"], pn["P"]
    Wd = pn.get("W") if use_weather else None
    sp = split(pn["t_last"], P, h, test_years)
    Xtr, ytr, _ = dataset(A, sp["train"], h, P, Wd)
    Xte, yte, rte = dataset(A, sp["test"], h, P, Wd)
    Xfc, yfc, _ = dataset(A, sp["fit_for_cal"], h, P, Wd)
    Xc, yc, _ = dataset(A, sp["cal"], h, P, Wd)
    out = {"split": {"train_targets_t<=": sp["train"][-1] if sp["train"] else None,
                     "test_targets_t": [sp["test"][0], sp["test"][-1]], "embargo_periods": h,
                     "test_periods": [period_of(pn, t) for t in sp["test"]]},
           "n_train": int(len(ytr)), "n_test": int(len(yte)), "n_cal": int(len(yc)),
           "n_stations_test": int(len(np.unique(rte[:, 0]))) if len(rte) else 0, "models": {},
           "weather_features": bool(Wd is not None)}
    if len(ytr) < 50 or len(yte) == 0:
        out["note"] = "too few samples for a holdout evaluation"
        return out
    pers = _baseline("persistence", Xte)
    for name in MODELS:
        m = fit(name, Xtr, ytr)
        p = predict(m, Xte)
        q = None
        if len(yc) and len(yfc) >= 50:
            mc = fit(name, Xfc, yfc)
            q = float(np.quantile(np.abs(yc - predict(mc, Xc)), 0.9))
        cov = float(np.mean(np.abs(yte - p) <= q)) if q is not None else None
        out["models"][name] = {"rmse": _rmse(yte, p), "mae": float(np.mean(np.abs(yte - p))),
                               "skill_vs_persistence": 1 - _rmse(yte, p) / max(_rmse(yte, pers), 1e-9),
                               "conformal_q90_m": q, "coverage90_test": cov,
                               "q90_abs_err_test_m": float(np.quantile(np.abs(yte - p), 0.9))}
    out["best"] = min(out["models"], key=lambda k: out["models"][k]["rmse"])
    return out


def forecast_all(clean: pd.DataFrame, usable_years: dict[str, int] | None = None,
                 weather: pd.DataFrame | None = None) -> tuple[dict, dict]:
    """Evaluate on a temporal holdout, then refit the best model per horizon on everything up to the last period
    and forecast the next season / next year for every station. Returns (per-station forecasts, report)."""
    pn = panel(clean, weather)
    P, t_last, A = pn["P"], pn["t_last"], pn["A"]
    on = set(config.WEATHER.get("forecast_features_on", [])) if "W" in pn else set()
    horizons = {"next_season": 1, "next_year": P}
    report = {"seed": SEED, "periods_per_year": P, "seasons": pn["seasons"], "stations": len(pn["sids"]),
              "last_period": period_of(pn, t_last), "horizons": {}}
    if usable_years is None:
        usable_years = {s: int(np.isfinite(A[i]).sum()) // max(P, 1) for i, s in enumerate(pn["sids"])}
    out: dict[str, dict] = {s: {} for s in pn["sids"]}
    for hname, h in horizons.items():
        Wd = pn["W"] if hname in on else None
        ev = evaluate(pn, h, use_weather=Wd is not None)
        report["horizons"][hname] = ev
        best = ev.get("best", "persistence")
        Xall, yall, _ = dataset(A, list(range(0, t_last + 1)), h, P, Wd)
        model = fit(best, Xall, yall) if len(yall) >= 50 else "persistence"
        bm = ev.get("models", {}).get(best, {})
        q = bm.get("conformal_q90_m") or bm.get("q90_abs_err_test_m")
        t_tgt = t_last + h
        yr, sea = period_of(pn, t_tgt)
        from backend.ingest.mapper import season_period
        p_start, p_end = season_period(yr, sea)
        Xf = features_at(np.c_[A, np.full((A.shape[0], h), np.nan)], t_tgt, h, P, Wd)
        ok = np.isfinite(Xf[:, 0])
        yhat = np.full(A.shape[0], np.nan)
        if ok.any():
            yhat[ok] = predict(model if isinstance(model, str) or len(yall) >= 50 else "persistence", Xf[ok])
        for i, s in enumerate(pn["sids"]):
            if not np.isfinite(yhat[i]):
                out[s][hname] = {"available": False, "reason": "no usable reading at or before the forecast origin"}
                continue
            uy = usable_years.get(s, 0)
            out[s][hname] = {"available": True, "target_year": yr, "target_season": sea,
                             "target_period": [p_start, p_end], "yhat_depth_m": float(yhat[i]),
                             "lo": None if q is None else float(yhat[i] - q),
                             "hi": None if q is None else float(yhat[i] + q),
                             "interval": "90% split-conformal" if q is not None else None, "model": best,
                             "origin": period_of(pn, t_last), "usable_years": uy,
                             "low_confidence": uy < config.SEASONAL_MIN_YEARS_CONFIDENT,
                             "holdout_rmse_m": bm.get("rmse"), "holdout_n_test": ev.get("n_test"),
                             "train_samples": int(len(yall))}
    return out, _json_safe(report)


def _json_safe(o):
    if isinstance(o, dict):
        return {str(k): _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    if isinstance(o, (float, np.floating)):
        return float(o) if math.isfinite(float(o)) else None
    if isinstance(o, np.integer):
        return int(o)
    return o


def save_report(report: dict) -> None:
    p = config.ROOT / "eval" / "seasonal_forecast_report.json"
    p.write_text(json.dumps(report, indent=1))
