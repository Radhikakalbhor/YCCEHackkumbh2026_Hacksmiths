"""Weather-groundwater alerts on top of the existing AlertEngine (§3.5): same persistence, hysteresis, cooldown,
dedup (one OPEN alert per station x trigger, escalation in place), audit trail and translation templates.

Evaluated only on days with a QC-VALIDATED groundwater reading. Triggers (thresholds in config.WEATHER):
  weather_dry_spell       monsoon months: consecutive dry days (< dry_day_mm) >= dry_spell_days (Watch/Warning/Critical)
  weather_rain_deficit    inter-survey interval rainfall vs 1991-2020 normal <= deficit_pct / 2x / large_deficit_pct
  weather_heat_decline    >= 3 heat days (Tmax >= heat_day_c) in the last 7 AND 30-day Theil-Sen deepening beyond
                          the engine's decline thresholds (Watch / Warning)
  weather_poor_recovery   no pre->post-monsoon rise despite rainfall within deficit_pct of normal (Warning), or with a
                          deficit (Watch)
All are PROXY indicators, not IMD/CGWB drought assessments. If the required weather is missing or older than
stale_days at the evaluation day (or the normal is low-confidence), the trigger is suppressed and the suppression is
logged (one audit row per station x reason with counts and date range).
Weather alert state is stored under alert_state key 'weather::<station_id>' (never touches the station's own state).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend import config, db
from backend.alerts.engine import AlertEngine, _theil_sen_30
from backend.weather import indicators as I

W = config.WEATHER
TRIGGERS = ("weather_dry_spell", "weather_rain_deficit", "weather_heat_decline", "weather_poor_recovery")
PROXY = "proxy indicator (not an IMD/CGWB drought assessment)"


def _state_key(sid: str) -> str:
    return f"weather::{sid}"


def process_station(eng: AlertEngine, sid: str, depth: pd.Series, rain: pd.Series, tmax: pd.Series,
                    season_agg: pd.DataFrame, normals: pd.DataFrame, cell_id: str, sources: dict) -> tuple[list, dict]:
    """depth: QC-validated daily depth (larger = deeper), indexed by local date. Returns (events, suppressions)."""
    st = eng._load(_state_key(sid))
    st.setdefault("triggers", {})
    start = pd.Timestamp(st["last_day"]) if st.get("last_day") else None
    days = depth.index if start is None else depth.index[depth.index > start]
    slope = _theil_sen_30(depth) if len(depth) else pd.Series(dtype=float)
    sup: dict[str, dict] = {}
    events = []
    last_w = {"rain": rain.dropna().index, "tmax": tmax.dropna().index}
    lv = _season_levels(depth)

    def suppress(reason, day):
        s = sup.setdefault(reason, {"count": 0, "first": str(day.date()), "last": None})
        s["count"] += 1
        s["last"] = str(day.date())

    def fresh(kind, day):
        idx = last_w[kind]
        k = idx.searchsorted(day, "right")
        return k > 0 and (day - idx[k - 1]).days <= W["stale_days"]

    for day in days:
        levels = {}
        if not fresh("rain", day):
            suppress("rain missing or stale", day)
        else:
            # dry spell (monsoon only; dry spells are the norm in the dry season)
            if day.month in (6, 7, 8, 9):
                run = I.dry_run_ending(rain.dropna(), day)
                if run is None:
                    suppress("rain missing on evaluation day", day)
                else:
                    thr = W["dry_spell_days"]
                    levels["weather_dry_spell"] = (int(sum(run >= t for t in thr)), {
                        "dry_days": run, "thresholds_days": list(thr), "dry_day_mm": W["dry_day_mm"],
                        "source": sources.get("rain_mm"), "data_date": str(day.date()), "proxy": PROXY})
            elif eng._active(st, "weather_dry_spell"):
                levels["weather_dry_spell"] = (0, {})
            # seasonal deficit / poor recovery at the first validated day after an interval ends
            for sea in W["cycle"]:
                y = day.year if sea == "pre" or day.month >= 11 else day.year - 1
                iv = I.interval(y, sea)
                if iv is None or not (iv[1] < day <= iv[1] + pd.Timedelta(days=45)):
                    continue
                key = f"{sea}{y}"
                if st.get("seen_interval", {}).get(key):
                    continue
                st.setdefault("seen_interval", {})[key] = True
                a = season_agg[(season_agg.year == y) & (season_agg.season == sea) & (season_agg.variable == "rain_mm")
                               & (season_agg.stat == "interval_sum")]
                n = normals[(normals.season == sea) & (normals.variable == "rain_mm") & (normals.stat == "interval_sum")]
                if a.empty or pd.isna(a.value.iloc[0]) or n.empty:
                    suppress("seasonal rainfall or normal missing", day)
                    continue
                if bool(n.low_confidence.iloc[0]):
                    suppress("rainfall normal low-confidence (< %d years)" % W["normals_min_years"], day)
                    continue
                anom = 100 * (float(a.value.iloc[0]) / float(n.value.iloc[0]) - 1)
                thr = (W["deficit_pct"], 2 * W["deficit_pct"], W["large_deficit_pct"])
                ev = {"season": sea, "year": y, "interval": [str(iv[0].date()), str(iv[1].date())],
                      "rain_mm": round(float(a.value.iloc[0]), 1), "normal_mm": round(float(n.value.iloc[0]), 1),
                      "anomaly_pct": round(anom, 1), "thresholds_pct": list(thr),
                      "baseline": f"{int(n.baseline_start.iloc[0])}-{int(n.baseline_end.iloc[0])} "
                                  f"({int(n.n_years.iloc[0])} yrs)", "source": sources.get("rain_mm"), "proxy": PROXY,
                      "confidence": "normal >= %d years" % W["normals_min_years"]}
                levels["weather_rain_deficit"] = (int(sum(anom <= t for t in thr)), ev)
                if sea == "post":
                    pre, post = lv.get((y, "pre")), lv.get((y, "post"))
                    if pre is None or post is None:
                        suppress("pre/post-monsoon QC-valid window levels missing", day)
                    else:
                        rise = pre - post
                        lvl = 0 if rise > 0 else (2 if anom > W["deficit_pct"] else 1)
                        levels["weather_poor_recovery"] = (lvl, {**ev, "monsoon_rise_m": round(rise, 2),
                                                                 "pre_m": round(pre, 2), "post_m": round(post, 2)})
        if not fresh("tmax", day):
            suppress("temperature missing or stale", day)
        else:
            t7 = tmax[(tmax.index > day - pd.Timedelta(days=7)) & (tmax.index <= day)].dropna()
            s = slope.get(day)
            if len(t7) >= 6 and s is not None and np.isfinite(s):
                heat = int((t7 >= W["heat_day_c"]).sum())
                dec = eng.cfg.decline_m_per_day
                lvl = 0 if heat < 3 else int(sum(s >= t for t in dec[:2]))
                levels["weather_heat_decline"] = (lvl, {"heat_days_7d": heat, "heat_day_c": W["heat_day_c"],
                                                        "slope_cm_per_day": round(float(s) * 100, 2),
                                                        "decline_thresholds_cm_per_day": [t * 100 for t in dec[:2]],
                                                        "source": sources.get("tmax_c"), "proxy": PROXY})
        for trig, (lvl, info) in levels.items():
            ev = eng._step(sid, st, trig, int(lvl), info, day, instant=trig in ("weather_rain_deficit",
                                                                              "weather_poor_recovery"))
            if ev:
                ev["data_category"] = "observed (IMD gridded)"
                events.append(ev)
        st["last_day"] = day.isoformat()
    eng._save(_state_key(sid), st)
    return events, sup


def _season_levels(depth: pd.Series) -> dict:
    out = {}
    for y in sorted(set(depth.index.year)):
        for sea in W["cycle"]:
            a, b = I.window(y, sea)
            v = depth[(depth.index >= a) & (depth.index <= b)]
            if len(v) >= 10:
                out[(y, sea)] = float(v.mean())
    return out


def run(conn, commit: bool = True) -> dict:
    """Evaluate weather alerts for every QC-validated station with a weather cell. commit=False = dry run."""
    from backend.weather import analytics as WA
    L = WA.load(conn)
    eng = AlertEngine(conn)
    src = conn.execute("SELECT variable, MIN(source) FROM weather_sources GROUP BY 1").fetchall()
    sources = {r[0]: r[1] for r in src}
    all_ev, sup_total = [], {}
    for sid, depth in L["daily"].items():
        cid = L["map"].at[sid, "cell_id"]
        wx = L["weather"][L["weather"].cell_id == cid]
        rain = wx[wx.variable == "rain_mm"].set_index("date")["value"].sort_index()
        tmax = wx[wx.variable == "tmax_c"].set_index("date")["value"].sort_index()
        sa = L["season_agg"][L["season_agg"].cell_id == cid] if len(L["season_agg"]) else pd.DataFrame()
        nm = L["normals"][L["normals"].cell_id == cid] if len(L["normals"]) else pd.DataFrame()
        nm = nm.merge(pd.read_sql_query("SELECT cell_id, season, variable, stat, baseline_start, baseline_end FROM "
                                        "climatology_normals WHERE cell_id=%s", conn, params=(cid,)),
                      on=["cell_id", "season", "variable", "stat"], how="left") if len(nm) else nm
        ev, sup = process_station(eng, sid, depth, rain, tmax, sa, nm, cid, sources)
        all_ev += ev
        for reason, s in sup.items():
            db.audit(conn, "weather_alert_suppressed", actor="weather_alerts", entity="station", entity_id=sid,
                     details={"reason": reason, **s})
            sup_total[reason] = sup_total.get(reason, 0) + s["count"]
    out = {"stations": len(L["daily"]), "events": len(all_ev),
           "raised": {t: sum(1 for e in all_ev if e["trigger"] == t and e["action"] == "raised") for t in TRIGGERS},
           "suppressed_days": sup_total, "committed": commit}
    if commit:
        conn.commit()
    else:
        conn.rollback()
    out["sample"] = all_ev[:5]
    return out
