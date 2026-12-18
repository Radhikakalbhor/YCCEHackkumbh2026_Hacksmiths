"""§3.5 alerts for SEASONAL series. Only usable (QC-NORMAL) readings count; every rule is causal.

Triggers (one OPEN alert per station × trigger; re-evaluating the same data raises nothing new; a trigger whose
condition no longer holds is CLEARED; severity changes escalate/de-escalate the open alert in place):
  seasonal_depth    latest reading of a season deeper than the station's PRIOR same-season P90 by ≥ 1 m (Watch),
                    or deeper than the prior maximum by ≥ 1 m (Warning). Needs SEASONAL_MIN_YEARS_CONFIDENT prior
                    usable same-season years.
  seasonal_decline  significant long-term deepening (analytics risk decline class High → Warning, Critical →
                    Critical).
  recharge_failure  no monsoon rise (post-monsoon deeper than pre-monsoon) in each of the last 2 years (Watch).
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from backend import config, db
from backend.analytics.seasonal import decline_class

LEVELS = ["NONE", "Watch", "Warning", "Critical"]
EXCESS_M = 1.0


def evaluate(g: pd.DataFrame, a: dict) -> dict[str, tuple[str, dict, str]]:
    """→ {trigger: (severity, info, period_start)} for conditions that currently hold."""
    order = {k: v["order"] for k, v in config.SEASONS.items()}
    u = g[g["usable"].astype(bool)]
    return _evaluate(u["year"].to_numpy(int), u["season"].map(order).to_numpy(int), u["season"].to_numpy(object),
                     u["value_clean_m"].to_numpy(float), u["period_start"].to_numpy(object), a)


def _evaluate(year, o, season, val, pstart, a: dict) -> dict[str, tuple[str, dict, str]]:
    out: dict[str, tuple[str, dict, str]] = {}
    if len(year) == 0:
        return out
    k = int(np.lexsort((o, year))[-1])                     # latest usable reading
    last_season, last_year, x = season[k], int(year[k]), float(val[k])
    last_ps = pstart[k]
    hist = val[(season == last_season) & (year < last_year)].astype(float)
    if len(hist) >= config.SEASONAL_MIN_YEARS_CONFIDENT:
        p90, mx = float(np.percentile(hist, 90)), float(hist.max())
        sev = "Warning" if x >= mx + EXCESS_M else "Watch" if x >= p90 + EXCESS_M else None
        if sev:
            out["seasonal_depth"] = (sev, {"depth_m": round(x, 2), "year": last_year,
                                           "season": config.SEASONS[last_season]["label"],
                                           "p90_prior_m": round(p90, 2), "max_prior_m": round(mx, 2)}, last_ps)
    ts = a.get("trend_season")
    if ts:
        t = a["slopes"][ts]
        cls = decline_class(t)
        sev = {"High": "Warning", "Critical": "Critical"}.get(cls)
        if sev:
            out["seasonal_decline"] = (sev, {"slope_m_per_yr": round(t["slope_m_per_yr"], 3),
                                             "season": config.SEASONS[ts]["label"], "mk_p": round(t["mk_p"], 4),
                                             "years": f"{t['first_year']}-{t['last_year']}"}, last_ps)
    rec = a.get("recharge") or []
    if len(rec) >= 2 and all(r["rise_m"] < 0 for r in rec[-2:]) and rec[-1]["year"] - rec[-2]["year"] == 1:
        out["recharge_failure"] = ("Watch", {"years": f"{rec[-2]['year']}, {rec[-1]['year']}",
                                             "rise_m": round(rec[-1]["rise_m"], 2)}, last_ps)
    return out


def process_all(conn, clean: pd.DataFrame, analytics: dict[str, dict]) -> list[dict]:
    """Reconcile current conditions with OPEN seasonal alerts for every station in `clean`."""
    trig_names = ("seasonal_depth", "seasonal_decline", "recharge_failure")
    open_ = pd.read_sql_query(f"SELECT id, station_id, alert_type, severity FROM alerts WHERE status='OPEN' AND "
                              f"alert_type IN ({','.join('?' * len(trig_names))})", conn, params=trig_names)
    open_map = {(r.station_id, r.alert_type): (int(r.id), r.severity) for r in open_.itertuples()}
    now = db.now_iso()
    events: list[dict] = []
    order = {k: v["order"] for k, v in config.SEASONS.items()}
    c = clean.sort_values("station_id", kind="stable")
    sids = c["station_id"].astype(str).to_numpy()
    use = c["usable"].astype(bool).to_numpy()
    cols = (c["year"].to_numpy(int), c["season"].map(order).to_numpy(int), c["season"].to_numpy(object),
            pd.to_numeric(c["value_clean_m"], errors="coerce").to_numpy(float), c["period_start"].to_numpy(object))
    starts = np.flatnonzero(np.r_[True, sids[1:] != sids[:-1]]) if len(sids) else np.array([], int)
    ends = np.r_[starts[1:], len(sids)]
    for a_, b_ in zip(starts, ends):
        sid = sids[a_]
        m = use[a_:b_]
        cur = _evaluate(*(x[a_:b_][m] for x in cols), analytics.get(sid, {}))
        for trig in trig_names:
            prev = open_map.get((sid, trig))
            if trig in cur:
                sev, info, ts = cur[trig]
                msg = json.dumps({"template": f"alert.{trig}", "params": {"station_id": sid, "severity": sev, **info}})
                if prev is None:
                    cid = int(conn.execute(
                        "INSERT INTO alerts(station_id, ts, alert_type, severity, message, status, created_at)"
                        " VALUES (%s,%s,%s,%s,%s, 'OPEN', %s) RETURNING id",
                        (sid, ts, trig, sev, msg, now)).fetchone()[0])
                    events.append(_ev(sid, trig, sev, "raised", cid, ts, info))
                elif prev[1] != sev:
                    conn.execute("UPDATE alerts SET severity=?, message=?, ts=? WHERE id=?", (sev, msg, ts, prev[0]))
                    act = "escalated" if LEVELS.index(sev) > LEVELS.index(prev[1]) else "deescalated"
                    events.append(_ev(sid, trig, sev, act, prev[0], ts, info))
            elif prev is not None:
                conn.execute("UPDATE alerts SET status='CLEARED' WHERE id=?", (prev[0],))
                events.append(_ev(sid, trig, prev[1], "cleared", prev[0], None, {}))
    return events


def _ev(sid, trig, sev, action, aid, ts, info) -> dict:
    return {"station_id": sid, "trigger": trig, "severity": sev, "action": action, "alert_id": aid,
            "data_day": ts, "info": info}
