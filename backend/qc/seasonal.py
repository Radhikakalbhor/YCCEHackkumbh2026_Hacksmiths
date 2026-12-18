"""QC for SEASONAL (manual survey) series — year + season readings with no observation timestamps.

The 6-hourly layers do not apply here: cadence, gap, flatline and rate-of-change rules assume a regular DWLR stream,
and the trained discriminator (§3.2) was fit on 6-hourly features. Seasonal readings get rule-based and robust
statistical checks only, all CAUSAL (a reading is judged only against the station's earlier readings):

  status        survey status → quality flag (missing, dry, damaged, censored...), never silently dropped
  range         depth outside [0, SEASONAL_DEPTH_MAX_M]
  outlier       robust z vs the station's PRIOR same-season values (≥3 needed) beyond SEASONAL_OUTLIER_Z
                and at least SEASONAL_OUTLIER_MIN_M from their median
  seasonal_jump year-over-year same-season change AND change from the previous usable reading both exceed
                max(SEASONAL_JUMP_MIN_M, SEASONAL_JUMP_FRAC × previous depth). A persistent level shift is
                therefore flagged once (its first reading) and accepted afterwards.

Only NORMAL readings are `usable` (analytics, forecasts and alerts read usable readings only).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend import config, db

METHOD = "seasonal_rules_v1 (status/range/robust-z/yoy-jump; 6-hourly discriminator NOT applied)"


def latest_raw(conn, station_ids: list[str] | None = None) -> pd.DataFrame:
    """Latest raw reading per (station, year, season); later batches supersede earlier ones without mutation."""
    q = ("SELECT r.* FROM readings_seasonal_raw r JOIN (SELECT station_id, year, season, MAX(id) AS mid FROM "
         "readings_seasonal_raw {w} GROUP BY station_id, year, season) m ON r.id = m.mid")
    if station_ids is None:
        return pd.read_sql_query(q.format(w=""), conn)
    out = []
    for i in range(0, len(station_ids), 900):
        part = station_ids[i:i + 900]
        out.append(pd.read_sql_query(q.format(w=f"WHERE station_id IN ({','.join('?' * len(part))})"), conn,
                                     params=part))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def classify(raw: pd.DataFrame) -> pd.DataFrame:
    """raw rows (station_id, year, season, value_m, quality_flag, period_start...) → labels. Pure function."""
    df = raw.copy()
    order = {k: v["order"] for k, v in config.SEASONS.items()}
    df["_o"] = df["season"].map(order)
    df = df.sort_values(["station_id", "year", "_o"]).reset_index(drop=True)
    v = df["value_m"].astype(float)
    label = np.where(df["quality_flag"].ne("OK"), "STATUS_" + df["quality_flag"].astype(str), "NORMAL").astype(object)
    reason = np.where(df["quality_flag"].ne("OK"),
                      "survey status: " + df["status_original"].fillna("(none)").astype(str), "").astype(object)
    rng = df["quality_flag"].eq("OK") & ~v.between(0.0, config.SEASONAL_DEPTH_MAX_M)
    label[rng.to_numpy()] = "RANGE"
    reason[rng.to_numpy()] = f"depth outside [0, {config.SEASONAL_DEPTH_MAX_M:g}] m"

    vals, sids, seas = v.to_numpy(), df["station_id"].to_numpy(), df["season"].to_numpy()
    starts = np.flatnonzero(np.r_[True, sids[1:] != sids[:-1]])
    ends = np.r_[starts[1:], len(df)]
    for a, b in zip(starts, ends):
        prev_any = None                                   # last usable value (any season)
        prev_same: dict[str, list[float]] = {}           # usable values per season, in time order
        for i in range(a, b):
            if label[i] != "NORMAL":
                continue
            x, s = vals[i], seas[i]
            hist = prev_same.get(s, [])
            if len(hist) >= 3:
                med = float(np.median(hist))
                mad = max(1.4826 * float(np.median(np.abs(np.asarray(hist) - med))), config.SEASONAL_MAD_FLOOR_M)
                z = abs(x - med) / mad
                if z > config.SEASONAL_OUTLIER_Z and abs(x - med) > config.SEASONAL_OUTLIER_MIN_M:
                    label[i], reason[i] = "OUTLIER", f"robust z {z:.1f} vs prior {s} median {med:.2f} m"
                    continue
            if hist and prev_any is not None:
                d_yoy, d_prev = x - hist[-1], x - prev_any
                thr = max(config.SEASONAL_JUMP_MIN_M, config.SEASONAL_JUMP_FRAC * max(hist[-1], 0.0))
                if abs(d_yoy) > thr and abs(d_prev) > thr and np.sign(d_yoy) == np.sign(d_prev):
                    label[i], reason[i] = "SEASONAL_JUMP", (f"{d_yoy:+.2f} m vs previous {s} and {d_prev:+.2f} m vs "
                                                            f"previous reading (threshold {thr:.1f} m)")
                    prev_same.setdefault(s, []).append(x)    # accept the new level next time (not usable now)
                    prev_any = x
                    continue
            prev_same.setdefault(s, []).append(x)
            prev_any = x
    df["label"], df["reason"] = label, reason
    df["usable"] = df["label"].eq("NORMAL")
    df["value_clean_m"] = v.where(df["usable"])
    return df.drop(columns="_o")


def run(conn, station_ids: list[str] | None = None) -> list[dict]:
    """Classify the latest raw readings of the given stations, upsert readings_seasonal_clean, log qc_events for
    every non-NORMAL reading. Returns the event list (for the pipeline summary)."""
    raw = latest_raw(conn, station_ids)
    if raw.empty:
        return []
    return persist(conn, classify(raw), station_ids)


def persist(conn, df: pd.DataFrame, station_ids: list[str] | None = None) -> list[dict]:
    if df.empty:
        return []
    t = db.now_iso()
    conn.executemany(
        "INSERT INTO readings_seasonal_clean(station_id, year, season, period_start, period_end, value_raw_m,"
        " value_clean_m, quality_flag, label, usable, reason, method, raw_id, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(station_id, year, season) DO UPDATE SET"
        " period_start=excluded.period_start, period_end=excluded.period_end, value_raw_m=excluded.value_raw_m,"
        " value_clean_m=excluded.value_clean_m, quality_flag=excluded.quality_flag, label=excluded.label,"
        " usable=excluded.usable, reason=excluded.reason, method=excluded.method, raw_id=excluded.raw_id,"
        " updated_at=excluded.updated_at",
        [(r.station_id, int(r.year), r.season, r.period_start, r.period_end, _f(r.value_m), _f(r.value_clean_m),
          r.quality_flag, r.label, bool(r.usable), r.reason or None, METHOD, int(r.id), t)
         for r in df.itertuples(index=False)])
    ev = df[~df.usable]
    if station_ids is not None:                      # replace this batch's earlier seasonal events
        for i in range(0, len(station_ids), 900):
            part = station_ids[i:i + 900]
            conn.execute(f"DELETE FROM qc_events WHERE layer='seasonal' AND station_id IN ({','.join('?' * len(part))})",
                         part)
    events = [{"station_id": r.station_id, "ts": r.period_start, "layer": "seasonal", "label": r.label,
               "provisional": False, "confidence": None,
               "why": {"method": METHOD, "reason": r.reason, "year": int(r.year), "season": r.season,
                       "status": r.status_original, "nominal_period": [r.period_start, r.period_end]}}
              for r in ev.itertuples(index=False)]
    db.insert_qc_events(conn, events)
    return events


def _f(v):
    return None if v is None or pd.isna(v) else float(v)


def load_clean(conn, station_ids: list[str] | None = None) -> pd.DataFrame:
    q = "SELECT * FROM readings_seasonal_clean"
    if station_ids is None:
        return pd.read_sql_query(q, conn)
    out = []
    for i in range(0, len(station_ids), 900):
        part = station_ids[i:i + 900]
        out.append(pd.read_sql_query(q + f" WHERE station_id IN ({','.join('?' * len(part))})", conn, params=part))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def summary(events: list[dict], n_readings: int | None = None) -> dict:
    by: dict[str, int] = {}
    for e in events:
        by[e["label"]] = by.get(e["label"], 0) + 1
    return {"events": len(events), "by_label": by, "method": METHOD,
            **({"readings": n_readings} if n_readings is not None else {})}
