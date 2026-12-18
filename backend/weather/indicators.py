"""Season aggregation, normals and derived indicators (pure functions over a long daily frame).

Daily frame columns: cell_id, date (datetime64), variable, value, category, source, resolution, quality.
Seasons come from config.SEASONS (nominal CGWB survey windows):
  window_*   statistics over the survey window itself (e.g. pre-monsoon Apr-May)
  interval_* statistics over the inter-survey interval of the cycle config.WEATHER["cycle"] (pre/post): from the
             day after the previous cycle season's window to the end of this window (pre: Dec-May, post: Jun-Nov).
             This is the weather between two groundwater surveys, i.e. what drives the level change.
Rainfall statistics are NOT recharge; deficits are proxy indicators, not IMD/CGWB drought assessments.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend import config

W = config.WEATHER
DEFINITIONS = {
    "rain_7d_mm": "rainfall total over the 7 days ending on as_of",
    "rain_30d_mm": "rainfall total over the 30 days ending on as_of",
    "consecutive_dry_days": f"consecutive days ending on as_of with rain < {W['dry_day_mm']} mm",
    "tmax_7d_mean_c": "mean daily maximum temperature over the 7 days ending on as_of",
    "heat_days_30d": f"days in the last 30 with Tmax >= {W['heat_day_c']} C",
    "et0_30d_mm": "FAO-56 reference evapotranspiration total over the last 30 days (reanalysis)",
    "soil_moisture_7d_mean": "mean volumetric soil moisture 0-7 cm over the last 7 days (reanalysis, m3/m3)",
    "season_rain_deficit_pct": "latest complete inter-survey interval rainfall vs the 1991-2020 normal, % (proxy)",
}
STATS = {  # variable -> [(stat, how)]
    "rain_mm": [("sum", "sum"), ("dry_days", "dry"), ("max_dry_spell", "cdd")],
    "tmax_c": [("mean", "mean"), ("max", "max"), ("heat_days", "heat")],
    "tmin_c": [("mean", "mean")],
    "et0_mm": [("sum", "sum")],
    "soil_moisture_0_7cm": [("mean", "mean")],
}


def _md(s: str) -> tuple[int, int]:
    m, d = s.split("-")
    return int(m), int(d)


def window(year: int, season: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    s = config.SEASONS[season]
    y = year + int(s.get("year_offset", 0))
    (m0, d0), (m1, d1) = _md(s["start"]), _md(s["end"])
    return pd.Timestamp(y, m0, d0), pd.Timestamp(y, m1, d1)


def interval(year: int, season: str) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    cyc = W["cycle"]
    if season not in cyc:
        return None
    i = cyc.index(season)
    prev = cyc[i - 1]
    py = year if i > 0 else year - 1
    return window(py, prev)[1] + pd.Timedelta(days=1), window(year, season)[1]


def max_run(dry: np.ndarray) -> int:
    best = cur = 0
    for v in dry:
        cur = cur + 1 if v else 0
        best = max(best, cur)
    return best


def _stat(v: np.ndarray, how: str) -> float:
    if how == "sum":
        return float(np.sum(v))
    if how == "mean":
        return float(np.mean(v))
    if how == "max":
        return float(np.max(v))
    if how == "dry":
        return float(np.sum(v < W["dry_day_mm"]))
    if how == "heat":
        return float(np.sum(v >= W["heat_day_c"]))
    if how == "cdd":
        return float(max_run(v < W["dry_day_mm"]))
    raise ValueError(how)


def season_aggregates(daily: pd.DataFrame, years: list[int], fetched_at: str) -> pd.DataFrame:
    """Season-window and inter-survey-interval statistics per cell/variable/year. Coverage rules: value reported
    only when >= 90% of the days in the period have a value (quality OK at 100%, PARTIAL at 90-99%); otherwise
    value NULL with quality MISSING. Nothing is filled in."""
    out = []
    d = daily.dropna(subset=["value"])
    for (cid, var), g in d.groupby(["cell_id", "variable"], sort=False):
        if var not in STATS:
            continue
        s = g.set_index("date")["value"].sort_index()
        s = s[~s.index.duplicated(keep="first")]               # defensive de-duplication
        meta = g.iloc[0]
        idx, vals = s.index.to_numpy(), s.to_numpy(float)
        for y in years:
            periods = [(sea, "window", *window(y, sea)) for sea in config.SEASONS]
            for sea in W["cycle"]:
                iv = interval(y, sea)
                if iv:
                    periods.append((sea, "interval", *iv))
            for sea, kind, a, b in periods:
                v = vals[np.searchsorted(idx, a.to_datetime64(), "left"):np.searchsorted(idx, b.to_datetime64(), "right")]
                n_exp = (b - a).days + 1
                cov = len(v) / n_exp
                q = "OK" if len(v) == n_exp else ("PARTIAL" if cov >= 0.9 else "MISSING")
                for st, how in STATS[var]:
                    val = _stat(v, how) if q != "MISSING" and len(v) else None
                    out.append((cid, y, sea, var, f"{kind}_{st}", val, a.date(), b.date(), int(len(v)), int(n_exp),
                                meta.category, meta.source, meta.resolution, fetched_at, q))
    return pd.DataFrame(out, columns=["cell_id", "year", "season", "variable", "stat", "value", "window_start",
                                      "window_end", "n_days", "n_expected", "category", "source", "resolution",
                                      "fetched_at", "quality"])


def normals(agg: pd.DataFrame, baseline: tuple[int, int], fetched_at: str) -> pd.DataFrame:
    """Mean and SD per cell/season/variable/stat over the baseline years that have a value. A variable whose data
    does not cover the baseline uses the years it has and is marked low_confidence (< normals_min_years)."""
    a = agg[agg.value.notna()]
    out = []
    for (cid, sea, var, st), g in a.groupby(["cell_id", "season", "variable", "stat"], sort=False):
        b = g[(g.year >= baseline[0]) & (g.year <= baseline[1])]
        use = b if len(b) else g
        yrs = sorted(use.year.unique())
        meta = use.iloc[0]
        out.append((cid, sea, var, st, float(use.value.mean()), float(use.value.std(ddof=1)) if len(use) > 1 else None,
                    int(yrs[0]), int(yrs[-1]), len(yrs), len(yrs) < W["normals_min_years"], meta.category,
                    meta.source, meta.resolution, fetched_at, "OK" if len(b) else "OUTSIDE_BASELINE"))
    return pd.DataFrame(out, columns=["cell_id", "season", "variable", "stat", "value", "sd", "baseline_start",
                                      "baseline_end", "n_years", "low_confidence", "category", "source", "resolution",
                                      "fetched_at", "quality"])


def current_indicators(daily: pd.DataFrame, normals_df: pd.DataFrame, agg: pd.DataFrame, fetched_at: str) -> pd.DataFrame:
    """Per cell, indicators as of the latest date with an observed/reanalysis value for that variable."""
    out = []
    d = daily.dropna(subset=["value"])
    for cid, g in d.groupby("cell_id", sort=False):
        byv = {v: x.set_index("date")["value"].sort_index() for v, x in g.groupby("variable")}
        meta = {v: x.iloc[0] for v, x in g.groupby("variable")}

        def add(ind, var, val, as_of, qual="OK"):
            m = meta[var]
            out.append((cid, as_of.date(), ind, None if val is None else float(val), DEFINITIONS[ind], m.category,
                        m.source, m.resolution, fetched_at, qual))
        if "rain_mm" in byv:
            r = byv["rain_mm"]
            t = r.index.max()
            full7, full30 = r[r.index > t - pd.Timedelta(days=7)], r[r.index > t - pd.Timedelta(days=30)]
            add("rain_7d_mm", "rain_mm", full7.sum() if len(full7) == 7 else None, t, "OK" if len(full7) == 7 else "MISSING")
            add("rain_30d_mm", "rain_mm", full30.sum() if len(full30) == 30 else None, t, "OK" if len(full30) == 30 else "MISSING")
            dry = (r.to_numpy() < W["dry_day_mm"])[::-1]
            add("consecutive_dry_days", "rain_mm", int(np.argmin(dry)) if not dry.all() else len(dry), t)
            last = agg[(agg.cell_id == cid) & (agg.variable == "rain_mm") & (agg.stat == "interval_sum") & agg.value.notna()]
            if len(last):
                lr = last.sort_values(["year", "season"], key=lambda c: c if c.name == "year" else
                                      c.map({s: i for i, s in enumerate(W["cycle"])})).iloc[-1]
                nm = normals_df[(normals_df.cell_id == cid) & (normals_df.season == lr.season) &
                                (normals_df.variable == "rain_mm") & (normals_df.stat == "interval_sum")]
                if len(nm) and nm.iloc[0].value:
                    add("season_rain_deficit_pct", "rain_mm", 100 * (lr.value / nm.iloc[0].value - 1),
                        pd.Timestamp(lr.window_end), "LOW_CONFIDENCE" if nm.iloc[0].low_confidence else "OK")
        if "tmax_c" in byv:
            x = byv["tmax_c"]
            t = x.index.max()
            w7, w30 = x[x.index > t - pd.Timedelta(days=7)], x[x.index > t - pd.Timedelta(days=30)]
            add("tmax_7d_mean_c", "tmax_c", w7.mean() if len(w7) else None, t)
            add("heat_days_30d", "tmax_c", float((w30 >= W["heat_day_c"]).sum()) if len(w30) == 30 else None, t,
                "OK" if len(w30) == 30 else "MISSING")
        if "et0_mm" in byv:
            x = byv["et0_mm"]
            t = x.index.max()
            w = x[x.index > t - pd.Timedelta(days=30)]
            add("et0_30d_mm", "et0_mm", w.sum() if len(w) == 30 else None, t, "OK" if len(w) == 30 else "MISSING")
        if "soil_moisture_0_7cm" in byv:
            x = byv["soil_moisture_0_7cm"]
            t = x.index.max()
            w = x[x.index > t - pd.Timedelta(days=7)]
            add("soil_moisture_7d_mean", "soil_moisture_0_7cm", w.mean() if len(w) else None, t)
    return pd.DataFrame(out, columns=["cell_id", "as_of", "indicator", "value", "definition", "category", "source",
                                      "resolution", "fetched_at", "quality"])


def dry_run_ending(rain: pd.Series, day: pd.Timestamp) -> int | None:
    """Consecutive dry days ending on `day` (None if `day` has no rainfall value)."""
    r = rain[rain.index <= day]
    if not len(r) or r.index.max() != day:
        return None
    dry = (r.to_numpy() < W["dry_day_mm"])[::-1]
    return int(np.argmin(dry)) if not dry.all() else len(dry)
