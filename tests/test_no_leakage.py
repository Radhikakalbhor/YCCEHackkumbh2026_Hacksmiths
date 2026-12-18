"""No future leakage: decisions/repairs for reading i depend only on data <= i+k (labels) and <= i (clean values)."""
import numpy as np
import pandas as pd

from backend.qc import engine, faults
from backend.qc.features import evidence
from backend.qc.repair import causal_repair


def test_features_ignore_data_after_i_plus_k():
    ds = faults.make_dataset(55, faults.TRAIN_TYPES, n_regions=1, stations_per_region=3, days=150)
    ds = ds.rename(columns={"water_level": "water_level_m"})
    sids = ds.station_id.unique()
    k, cut = 4, 400

    def feats(df):
        res = {s: engine.run_layers(g) for s, g in df.groupby("station_id")}
        return evidence(res[sids[0]], [res[s] for s in sids[1:]], k)

    p_full, c_full = feats(ds)
    tampered = ds.copy()
    later = tampered.groupby("station_id").cumcount() > cut + k
    tampered.loc[later, "water_level_m"] = tampered.loc[later, "water_level_m"] * 3 + 50
    p_t, c_t = feats(tampered)
    pd.testing.assert_frame_equal(c_full.iloc[:cut + 1], c_t.iloc[:cut + 1])
    pd.testing.assert_frame_equal(p_full.iloc[:cut + k + 1], p_t.iloc[:cut + k + 1])


def test_repair_uses_past_only():
    rng = np.random.default_rng(0)
    y = np.cumsum(rng.normal(0, 0.01, 300)) + 10
    lab = np.array(["NORMAL"] * 300, dtype=object)
    lab[150:160] = "SENSOR_SPIKE"
    a, _ = causal_repair(y, lab)
    y2 = y.copy()
    y2[160:] += 100
    b, _ = causal_repair(y2, lab)
    assert np.allclose(a[:160], b[:160])
