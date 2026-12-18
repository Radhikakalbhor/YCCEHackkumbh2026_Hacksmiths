"""§3.5 alert engine: QC-validated only, persistence, hysteresis, dedup, cooldown, monsoon/surge, restart."""
import numpy as np
import pandas as pd
import pytest

from backend import db
from backend.alerts.engine import AlertConfig, AlertEngine, validated_daily


def _clean(depth: np.ndarray, start="2022-01-01", labels=None, provisional=None):
    ts = pd.date_range(start, periods=len(depth), freq="D", tz="UTC")
    return pd.DataFrame({"ts": [t.isoformat() for t in ts], "value_raw_m": depth,
                         "label": labels if labels is not None else ["NORMAL"] * len(depth),
                         "provisional": provisional if provisional is not None else [False] * len(depth)})


def _base(n=400, seed=0):
    rng = np.random.default_rng(seed)
    return 10 + 0.5 * np.sin(np.arange(n) * 2 * np.pi / 365) + rng.normal(0, 0.01, n)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "a.db")
    db.init_db(c)
    return c


def _alerts(conn):
    return pd.read_sql_query("SELECT * FROM alerts", conn)


def test_sensor_faults_and_provisional_never_alert(conn):
    d = _base()
    d[300:] += np.linspace(0, 8, 100)                  # huge decline, but all flagged as sensor drift
    labels = ["NORMAL"] * 300 + ["SENSOR_DRIFT"] * 100
    ev = AlertEngine(conn).process("S", validated_daily(_clean(d, labels=labels)))
    assert ev == [] and _alerts(conn).empty
    prov = [False] * 300 + [True] * 100                  # unconfirmed readings also don't count
    ev = AlertEngine(conn).process("S2", validated_daily(_clean(d, provisional=prov)))
    assert ev == []


def test_persistence_dedup_escalation_hysteresis_cooldown(conn):
    d = _base(560)
    d[400:460] += 0.0006 * np.arange(60) ** 2            # accelerating real decline (0 → ~7 cm/day)
    d[460:490] = d[459]                                  # hold deep
    d[490:] = _base(560)[490:]                           # recover
    eng = AlertEngine(conn, AlertConfig(persistence_days=3, cooldown_days=10))
    ev = eng.process("S", validated_daily(_clean(d)))
    al = _alerts(conn)
    for trig in al.alert_type.unique():                  # dedup: one alert row per trigger episode
        assert (al.alert_type == trig).sum() == sum(1 for e in ev if e["trigger"] == trig and e["action"] == "raised")
    raised = [e for e in ev if e["action"] == "raised"]
    first = min(pd.Timestamp(e["data_day"]) for e in raised)
    assert first >= pd.Timestamp("2022-01-01", tz="UTC") + pd.Timedelta(days=400 + 2)   # persistence: >= 3 days
    assert any(e["action"] == "escalated" for e in ev)                                   # escalates in place
    assert any(e["action"] == "cleared" for e in ev) and set(al.status) <= {"OPEN", "CLEARED"}
    # hysteresis: no raise/clear flapping — each trigger raises at most once in this single episode
    for trig in {e["trigger"] for e in raised}:
        assert sum(1 for e in raised if e["trigger"] == trig) == 1


def test_monsoon_surge_days_do_not_alert(conn):
    n = 500
    d = _base(n)
    ts = pd.date_range("2022-01-01", periods=n, freq="D", tz="UTC")
    rng = np.random.default_rng(3)
    for i in np.flatnonzero(ts.month.isin([7, 8])):      # rapid monsoon rises/falls (normal surge behaviour)
        d[i] += rng.choice([-1, 1]) * rng.uniform(0.3, 0.8)
    ev = AlertEngine(conn).process("S", validated_daily(_clean(d)))
    assert not [e for e in ev if e["action"] == "raised" and e["trigger"] == "decline"]


def test_state_survives_restart(tmp_path):
    p = tmp_path / "r.db"
    d = _base(500)
    d[400:] += np.linspace(0, 6, 100)
    daily = validated_daily(_clean(d))
    with db.session(p) as c:
        ev1 = AlertEngine(c).process("S", daily.iloc[:450])
    with db.session(p) as c:                              # new process, same DB
        ev2 = AlertEngine(c).process("S", daily)          # replays only the unseen days
        n_rows = c.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    with db.session(p) as c:
        ev_all = AlertEngine(c).process("S", daily)       # nothing new → no events
    assert ev_all == []
    raised = [e for e in ev1 + ev2 if e["action"] == "raised"]
    assert n_rows == len(raised)
    assert all(pd.Timestamp(e["data_day"]) > daily.index[449] for e in ev2)
