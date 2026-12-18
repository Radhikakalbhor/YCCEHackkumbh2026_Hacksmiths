"""§3.2 behaviour checks with the saved discriminator: each injected pattern maps to its class, spikes never
escalate, the k-reading confirmation window holds, single-station fallback works, repair is causal."""
import numpy as np
import pandas as pd
import pytest

from backend import config
from backend.qc import faults
from backend.qc.discriminator import Discriminator
from backend.qc.pipeline import analyze_frame


@pytest.fixture(scope="module")
def disc():
    path = config.MODELS_DIR / "discriminator.joblib"
    if not path.exists():
        pytest.skip("run `make train` first")
    return Discriminator.load(path)


def _inject(kind, seed, n_regions=2, dep_prob=0.0):
    types = [kind] if kind else []
    return faults.make_dataset(seed, types, n_regions=n_regions, days=240, faults_per_station=4,
                               depletion_prob=dep_prob)


def _run(disc, ds, solo=False):
    df = ds.rename(columns={"water_level": "water_level_m"})
    if solo:
        df = df.drop(columns=["lat", "lon"])
    out = analyze_frame(df, disc=disc)
    rows = []
    for sid, a in out.items():
        s = ds[ds.station_id == sid].set_index("timestamp")
        a = a.assign(true=s["label"].reindex(a["ts"]).fillna("GAP").to_numpy())
        rows.append(a)
    r = pd.concat(rows, ignore_index=True)
    return r[~r.provisional], out


@pytest.mark.parametrize("kind,cls,min_recall", [
    ("spike", "SENSOR_SPIKE", 0.8), ("flatline", "SENSOR_FLATLINE", 0.9),
    ("linear_drift", "SENSOR_DRIFT", 0.6), ("gap", "GAP", 1.0),
])
def test_fault_maps_to_class(disc, kind, cls, min_recall):
    r, _ = _run(disc, _inject(kind, 31))
    hit = r[r.true == cls]
    assert len(hit) and (hit.label == cls).mean() >= min_recall
    if kind == "spike":
        assert not r.loc[r.label == "SENSOR_SPIKE", "escalate"].any()      # no alert path for spikes


def test_depletion_ramp(disc):
    r, _ = _run(disc, _inject("depletion_linear", 32, n_regions=3, dep_prob=1.0))
    dep = r[r.true == "TRUE_DEPLETION"]
    assert (dep.label == "TRUE_DEPLETION").mean() >= 0.5
    assert r.loc[r.label == "TRUE_DEPLETION", "escalate"].any()             # crisis path exists after k


def test_confirmation_window(disc):
    _, out = _run(disc, _inject("spike", 33))
    a = next(iter(out.values()))
    k = disc.k
    assert a.provisional.iloc[-k:].all() and not a.provisional.iloc[:-k].any()
    # escalation needs k consecutive confirmed depletion readings
    dep = ((a.label == "TRUE_DEPLETION") & ~a.provisional).to_numpy()
    for i in np.flatnonzero(a.escalate.to_numpy()):
        assert dep[i - k + 1:i + 1].all()


def test_single_station_fallback(disc):
    r, _ = _run(disc, _inject("spike", 34), solo=True)
    sp = r[r.true == "SENSOR_SPIKE"]
    assert (sp.label == "SENSOR_SPIKE").mean() >= 0.7
    assert (r[r.true == "NORMAL"].label == "NORMAL").mean() >= 0.85


def test_repair_is_causal(disc):
    ds = _inject("spike", 35, n_regions=1)
    sid = ds.station_id.iloc[0]
    one = ds[ds.station_id == sid].copy()
    _, a = _run(disc, one, solo=True)
    cut = len(one) // 2
    tampered = one.copy()
    tampered.iloc[cut + disc.k + 1:, tampered.columns.get_loc("water_level")] += 25.0
    _, b = _run(disc, tampered, solo=True)
    a, b = a[sid], b[sid]
    np.testing.assert_allclose(a.value_clean_m.iloc[:cut].to_numpy(), b.value_clean_m.iloc[:cut].to_numpy())
    assert (a.label.iloc[:cut].to_numpy() == b.label.iloc[:cut].to_numpy()).all()


def test_no_depletion_without_corroboration(disc):
    """Single station (no neighbors) and no rainfall: even a real-looking ramp must not become TRUE_DEPLETION."""
    ds = _inject("depletion_linear", 36, n_regions=1, dep_prob=1.0).assign(rainfall_mm=np.nan)
    r, out = _run(disc, ds, solo=True)
    assert not (r.label == "TRUE_DEPLETION").any()
    assert not any(a.escalate.any() for a in out.values())
