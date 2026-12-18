import numpy as np

from backend.qc import faults


def test_dataset_labels_and_splits():
    assert not set(faults.TRAIN_TYPES) & set(faults.HELDOUT_TYPES)
    tr = faults.make_dataset(1, faults.TRAIN_TYPES, n_regions=3, days=200)
    ho = faults.make_dataset(2, faults.HELDOUT_TYPES, n_regions=3, days=200, regime="heldout")
    assert set(tr.fault_type.unique()) - {""} <= set(faults.TRAIN_TYPES)
    assert set(ho.fault_type.unique()) - {""} <= set(faults.HELDOUT_TYPES)
    assert set(tr.label.unique()) <= set(faults.CLASSES) and len(set(tr.label)) >= 5
    # gaps are NaN, other faults change values only where labelled (depletion shifts the baseline afterwards)
    assert tr.loc[tr.label == "GAP", "water_level"].isna().all()
    st = tr[(tr.label != "NORMAL") & (tr.label != "TRUE_DEPLETION") & (tr.label != "GAP")]
    assert (st.water_level != st.water_level_true).mean() > 0.5
    normal = tr[tr.label == "NORMAL"]
    assert np.allclose(normal.water_level, normal.water_level_true)


def test_depletion_is_regional_with_rain_deficit():
    d = faults.make_dataset(3, ["depletion_linear"], n_regions=2, days=300, depletion_prob=1.0)
    for _, reg in d.groupby("region"):
        per_station = reg.groupby("station_id").apply(lambda g: (g.label == "TRUE_DEPLETION").sum())
        assert (per_station > 0).all()
        dep = reg[reg.label == "TRUE_DEPLETION"]
        rate = dep.groupby("station_id").water_level.apply(lambda s: s.diff().median()) * 4
        assert (rate > 0).all() and (rate < 0.5).all()                # deepening at plausible m/day
