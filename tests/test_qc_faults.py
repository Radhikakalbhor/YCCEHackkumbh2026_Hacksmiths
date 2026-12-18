"""Discriminator: classes, why-dict, gates, confirmation window, single-station fallback, held-out generalization."""
import numpy as np
import pandas as pd
import pytest

from backend.qc import faults
from backend.qc.faults import CLASSES
from backend.qc.pipeline import analyze_frame
from backend.qc.train import train


@pytest.fixture(scope="module")
def disc():
    return train(quick=True, save=False)


def _score(disc, ds, solo=False):
    df = ds.rename(columns={"water_level": "water_level_m"})
    if solo:
        df = df.drop(columns=["lat", "lon"])                             # no coordinates -> no neighbors
    out = analyze_frame(df, disc=disc)
    rows = []
    for sid, a in out.items():
        s = ds[ds.station_id == sid].set_index("timestamp")
        lab = s[["label", "fault_type"]].reindex(a["ts"])
        inj = (s["water_level"] - s["water_level_true"]).abs().reindex(a["ts"])
        rows.append(pd.DataFrame({"true": lab["label"].fillna("GAP").to_numpy(), "ft": lab["fault_type"].fillna("").to_numpy(),
                                  "pred": a["label"].to_numpy(), "prov": a["provisional"].to_numpy(),
                                  "inj_m": inj.to_numpy()}))
    r = pd.concat(rows, ignore_index=True)
    return r[~r.prov], out


def _macro_f1(r):
    from sklearn.metrics import f1_score
    return f1_score(r.true, r.pred, labels=CLASSES, average="macro", zero_division=0)


def test_outputs_and_why(disc):
    ds = faults.make_dataset(777, faults.TRAIN_TYPES, n_regions=2, days=200)
    r, out = _score(disc, ds)
    a = next(iter(out.values()))
    assert set(a["label"]) <= set(CLASSES)
    assert a["provisional"].iloc[-disc.k:].all() and not a["provisional"].iloc[:-disc.k].any()
    flagged = a[a.label != "NORMAL"]
    assert len(flagged) and all(isinstance(w, dict) and w for w in flagged["why"])
    # gaps are gated deterministically and repaired causally
    assert (r[r.true == "GAP"].pred == "GAP").all()
    assert a.loc[a.label == "GAP", "value_clean_m"].notna().mean() > 0.9
    assert _macro_f1(r) > 0.6


def test_heldout_fault_types_generalize(disc):
    ds = faults.make_dataset(778, faults.HELDOUT_TYPES, n_regions=3, days=300, regime="heldout")
    r, _ = _score(disc, ds)
    # held-out types should mostly be recognised as some anomaly, and normal data mostly stays normal.
    # Sensor-fault points whose injected offset is still below noise (e.g. exp-drift onset) are undetectable
    # by any method and are excluded; depletion points are all kept.
    detectable = (r.true == "TRUE_DEPLETION") | (r.inj_m.fillna(np.inf) >= 0.1)
    anom = r[(r.true != "NORMAL") & detectable]
    assert (anom.pred != "NORMAL").mean() > 0.6
    assert (r[r.true == "NORMAL"].pred == "NORMAL").mean() > 0.85


def test_single_station_fallback(disc):
    ds = faults.make_dataset(779, faults.TRAIN_TYPES, n_regions=2, days=200)
    r, _ = _score(disc, ds, solo=True)
    assert _macro_f1(r) > 0.5
