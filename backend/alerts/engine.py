"""Alert engine (§3.5): Watch / Warning / Critical on QC-VALIDATED data only.

Triggers (each evaluated once per data-day, in data time, so replays behave like live streams):
  depth      current depth vs the station's own season-specific historical percentiles (P85/P95/P99)
  decline    30-day Theil-Sen slope (m/day deepening): 0.01 / 0.03 / 0.06 — doubled during monsoon
  forecast   forecast depth (1m/6m) crossing the station's P85/P95/P99 within the horizon
  stage      stage-of-extraction PROXY category: Semi-critical / Critical / Over-exploited
  depletion  QC discriminator escalation (k confirmed TRUE_DEPLETION readings)
False-alarm control: persistence (N consecutive days at level before raising/escalating), hysteresis (clear only
below threshold - band), cooldown (no re-raise of the same trigger within `cooldown_days` unless severity rises),
dedup (one OPEN alert per station×trigger; escalation updates it in place), monsoon-aware thresholds, and surge-day
suppression (days with a large single-day rise or fall during monsoon don't advance decline/depth persistence).
State is persisted (alert_state table) so behaviour is identical across restarts.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from backend import db

LEVELS = ["NONE", "Watch", "Warning", "Critical"]
VALID_LABELS = {"NORMAL", "TRUE_DEPLETION"}


@dataclass
class AlertConfig:
    persistence_days: int = 3
    cooldown_days: int = 7
    depth_pcts: tuple = (85, 95, 99)
    depth_band_frac: float = 0.25          # hysteresis band as a fraction of (P95 - P85)
    depth_min_excess_m: tuple = (0.25, 0.5, 1.0)   # thresholds never closer than this to the seasonal median
    decline_m_per_day: tuple = (0.01, 0.03, 0.06)
    decline_band_frac: float = 0.5
    monsoon_months: tuple = (6, 7, 8, 9, 10)
    monsoon_decline_mult: float = 2.0
    surge_m_per_day: float = 0.3           # |daily change| above this during monsoon = surge day
    min_history_days: int = 365            # depth percentiles need a full seasonal cycle
    seasonal_history_days: int = 365       # decline becomes seasonal-anomaly based after one year
    stage_map: dict = field(default_factory=lambda: {"Semi-critical": 1, "Critical": 2, "Over-exploited": 3})


STATE_DDL = """CREATE TABLE IF NOT EXISTS alert_state (
  station_id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL)"""


def season_of(month: int, monsoon=(6, 7, 8, 9, 10)) -> str:
    if month in monsoon:
        return "monsoon"
    return "post-monsoon" if month in (11, 12, 1) else "pre-monsoon"


def validated_daily(clean: pd.DataFrame, level_kind: str = "depth") -> pd.DataFrame:
    """readings_clean rows → daily series of CONFIRMED, QC-valid readings (sensor faults/gaps/provisional dropped).
    Output `depth` is oriented so larger = deeper water table (elevation series are negated)."""
    c = clean.copy()
    if level_kind == "elevation":
        c["value_raw_m"] = -c["value_raw_m"]
    c["ts"] = pd.to_datetime(c["ts"], utc=True, format="ISO8601")
    ok = c["label"].isin(VALID_LABELS) & ~c["provisional"].astype(bool) & c["value_raw_m"].notna()
    v = c[ok]
    if v.empty:
        return pd.DataFrame(columns=["depth", "depletion"])
    d = v.set_index("ts").resample("1D").agg({"value_raw_m": "mean"}).rename(columns={"value_raw_m": "depth"})
    lab = v.set_index("ts")["label"]
    d["depletion"] = lab.eq("TRUE_DEPLETION").resample("1D").sum().reindex(d.index).fillna(0)
    d["n_valid"] = lab.resample("1D").size().reindex(d.index).fillna(0)
    return d.dropna(subset=["depth"])


def _theil_sen_30(depth: pd.Series) -> pd.Series:
    from backend.analytics.recharge import theil_sen_rolling

    full = depth.asfreq("1D")
    return theil_sen_rolling(full, 30, min_frac=0.5).reindex(depth.index)


class AlertEngine:
    def __init__(self, conn, cfg: AlertConfig | None = None):
        self.conn, self.cfg = conn, cfg or AlertConfig()
        conn.execute(STATE_DDL)

    # ------------------------------------------------------------------ state persistence
    def _load(self, sid: str) -> dict:
        r = self.conn.execute("SELECT state FROM alert_state WHERE station_id=?", (sid,)).fetchone()
        return json.loads(r[0]) if r else {"last_day": None, "triggers": {}}

    def _save(self, sid: str, st: dict) -> None:
        self.conn.execute("INSERT INTO alert_state(station_id, state, updated_at) VALUES (?,?,?) ON CONFLICT(station_id)"
                          " DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
                          (sid, json.dumps(st), db.now_iso()))

    # ------------------------------------------------------------------ thresholds
    def _depth_thresholds(self, hist: pd.Series, day: pd.Timestamp) -> tuple | None:
        """Monsoon-aware: percentiles of the station's own history within ±30 days of this day-of-year."""
        if len(hist) < 30 or (day - hist.index.min()).days < self.cfg.min_history_days:
            return None
        dd = np.abs(hist.index.dayofyear.to_numpy() - day.dayofyear)
        h = hist[np.minimum(dd, 365 - dd) <= 30]
        if len(h) < 30:
            h = hist
        med = float(np.median(h))
        return tuple(max(float(np.percentile(h, p)), med + e)
                     for p, e in zip(self.cfg.depth_pcts, self.cfg.depth_min_excess_m))

    @staticmethod
    def _level(value: float, thr: tuple, active: int, band: float) -> int:
        """Hysteresis: raise when value >= thr[L]; keep current level until value < thr[L] - band."""
        if value is None or not np.isfinite(value):
            return active
        lvl = sum(value >= t for t in thr)
        if lvl < active and value >= thr[active - 1] - band:
            return active
        return int(lvl)

    # ------------------------------------------------------------------ main
    def process(self, sid: str, daily: pd.DataFrame, context: dict | None = None) -> list[dict]:
        """Advance this station's alert state over new validated days; returns raise/escalate/clear events."""
        context = context or {}
        cfg = self.cfg
        st = self._load(sid)
        if daily.empty:
            return []
        slope = _theil_sen_30(daily["depth"])
        dchg = daily["depth"].diff()
        start = pd.Timestamp(st["last_day"]) if st["last_day"] else None
        days = daily.index if start is None else daily.index[daily.index > start]
        events: list[dict] = []
        for i, day in enumerate(days):
            monsoon = day.month in cfg.monsoon_months
            surge = monsoon and abs(float(dchg.get(day, 0) or 0)) > cfg.surge_m_per_day
            hist = daily["depth"][daily.index < day - pd.Timedelta(days=30)]
            thr = self._depth_thresholds(hist, day)
            mult = cfg.monsoon_decline_mult if monsoon else 1.0
            dec_thr = tuple(t * mult for t in cfg.decline_m_per_day)
            # seasonal-anomaly decline: with >= 1 year of history, a decline only counts beyond what this station
            # normally does at this time of year (P90 of its own same-season 30-day slopes)
            hs = slope[(slope.index < day - pd.Timedelta(days=30))].dropna()
            if len(hs) and (day - hs.index.min()).days >= cfg.seasonal_history_days:
                dd = np.abs(hs.index.dayofyear.to_numpy() - day.dayofyear)
                same = hs[np.minimum(dd, 365 - dd) <= 30]
                if len(same) >= 20:
                    base = max(0.0, float(np.percentile(same, 90)))
                    dec_thr = tuple(base + t for t in dec_thr)
            levels = {}
            if thr is not None:
                band = cfg.depth_band_frac * max(thr[1] - thr[0], 0.05)
                levels["depth"] = (self._level(daily.at[day, "depth"], thr, self._active(st, "depth"), band),
                                   {"depth_m": round(float(daily.at[day, "depth"]), 2),
                                    "thresholds_m": [round(t, 2) for t in thr]})
            s = slope.get(day)
            if s is not None and np.isfinite(s):
                levels["decline"] = (self._level(float(s), dec_thr, self._active(st, "decline"),
                                                 cfg.decline_band_frac * dec_thr[0]),
                                     {"slope_cm_per_day": round(float(s) * 100, 2), "monsoon": monsoon})
            dep = int(daily.at[day, "depletion"]) if "depletion" in daily else 0
            nv = int(daily.at[day, "n_valid"]) if "n_valid" in daily else max(dep, 1)
            # depletion alert needs the discriminator AND the validated water level to agree: most of the day's
            # readings confirmed TRUE_DEPLETION and the 30-day slope actually deepening
            deepening = s is not None and np.isfinite(s) and s > cfg.decline_m_per_day[0]
            if dep and dep >= 0.5 * nv and deepening:
                sev = 3 if (s is not None and np.isfinite(s) and s >= dec_thr[2]) else 2
                levels["depletion"] = (sev, {"confirmed_depletion_readings": dep})
            elif self._active(st, "depletion"):
                levels["depletion"] = (0, {})
            last = i == len(days) - 1
            if last and context.get("stage_category"):
                levels["stage"] = (cfg.stage_map.get(context["stage_category"], 0),
                                   {"stage_category_proxy": context["stage_category"],
                                    "stage_pct_proxy": context.get("stage_pct")})
            if last and context.get("forecast") and thr is not None:
                fmax = max(v["yhat_depth_m"] for v in context["forecast"].values())
                levels["forecast"] = (int(sum(fmax >= t for t in thr)),
                                      {"forecast_max_depth_m": round(fmax, 2), "thresholds_m": [round(t, 2) for t in thr]})
            for trig, (lvl, info) in levels.items():
                ev = self._step(sid, st, trig, int(lvl), info, day,
                                hold=surge and trig in ("depth", "decline"),
                                instant=trig in ("stage", "forecast"))
                if ev:
                    events.append(ev)
            st["last_day"] = day.isoformat()
        self._save(sid, st)
        return events

    @staticmethod
    def _active(st: dict, trig: str) -> int:
        return st["triggers"].get(trig, {}).get("active", 0)

    def _step(self, sid, st, trig, lvl, info, day, hold=False, instant=False):
        cfg = self.cfg
        t = st["triggers"].setdefault(trig, {"active": 0, "pending": 0, "count": 0, "alert_id": None,
                                             "cooldown_until": None, "last_cleared_level": 0})
        if hold:                                   # surge day: neither advance nor reset persistence
            return None
        need = 1 if instant else cfg.persistence_days
        if lvl > t["active"]:
            t["count"] = t["count"] + 1 if t["pending"] == lvl else 1
            t["pending"] = lvl
            if t["count"] < need:
                return None
            cooling = t["cooldown_until"] and day < pd.Timestamp(t["cooldown_until"]) and lvl <= t["last_cleared_level"]
            if cooling:
                return None
            prev = t["active"]
            t["active"], t["count"], t["pending"] = lvl, 0, 0
            return self._write(sid, t, trig, "escalated" if prev else "raised", LEVELS[lvl], info, day)
        t["count"], t["pending"] = 0, 0
        if lvl < t["active"]:
            prev = t["active"]
            t["active"] = lvl
            if lvl == 0:
                t["cooldown_until"] = (day + pd.Timedelta(days=cfg.cooldown_days)).isoformat()
                t["last_cleared_level"] = prev
                return self._write(sid, t, trig, "cleared", LEVELS[prev], info, day)
            return self._write(sid, t, trig, "deescalated", LEVELS[lvl], info, day)
        return None

    def _write(self, sid, t, trig, action, severity, info, day) -> dict:
        msg = json.dumps({"template": f"alert.{trig}", "params": {"station_id": sid, "severity": severity, **info}})
        ts = day.isoformat()
        if action == "raised" or t["alert_id"] is None:
            t["alert_id"] = int(self.conn.execute(
                "INSERT INTO alerts(station_id, ts, alert_type, severity, message, status, created_at)"
                " VALUES (%s,%s,%s,%s,%s, 'OPEN', %s) RETURNING id",
                (sid, ts, trig, severity, msg, db.now_iso())).fetchone()[0])
        elif action == "cleared":
            self.conn.execute("UPDATE alerts SET status='CLEARED', message=? WHERE id=?", (msg, t["alert_id"]))
        else:                                       # dedup: escalation/de-escalation updates the open alert
            self.conn.execute("UPDATE alerts SET severity=?, message=?, ts=? WHERE id=?", (severity, msg, ts, t["alert_id"]))
        aid = t["alert_id"]
        if action == "cleared":
            t["alert_id"] = None
        db.audit(self.conn, f"alert_{action}", actor="alert_engine", entity="alerts", entity_id=str(aid),
                 details={"trigger": trig, "severity": severity, **info})
        return {"type": "alert", "action": action, "alert_id": aid, "station_id": sid, "trigger": trig,
                "severity": severity, "data_day": ts, "info": info}


def false_alarms_per_station_month(events: list[dict], n_station_months: float) -> float:
    raised = sum(1 for e in events if e["action"] == "raised")
    return raised / max(n_station_months, 1e-9)
