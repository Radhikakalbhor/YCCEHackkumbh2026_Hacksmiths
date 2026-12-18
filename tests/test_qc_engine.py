import numpy as np
import pandas as pd
import pytest

from backend.qc import engine
from backend.qc.synth import generate


@pytest.fixture(scope="module")
def station():
    g = generate(n_regions=1, stations_per_region=1, days=120, seed=21)
    return g.rename(columns={"water_level": "water_level_m"})[["timestamp", "water_level_m", "rainfall_mm"]]


def test_layers_flag_injected_patterns(station):
    df = station.copy().reset_index(drop=True)
    n = len(df)
    sp, fl0, gp0 = n // 2, n // 2 + 40, n // 2 + 100
    df.loc[sp, "water_level_m"] += 4.0                                  # spike
    df.loc[fl0:fl0 + 12, "water_level_m"] = df.loc[fl0, "water_level_m"]  # flatline
    df = df.drop(index=range(gp0, gp0 + 6))                             # gap
    df = pd.concat([df, df.iloc[[10]]])                                 # duplicate, out of order
    res = engine.run_layers(df)
    f = res.frame()
    assert res.cadence_s == 6 * 3600 and len(f) == n
    assert f.loc[sp, "l1_rate"] and f.loc[sp, "hampel_flag"] and f.loc[sp, "l3_flag"]
    assert f.loc[fl0 + 12, "l1_flatline"] and f.loc[fl0 + 12, "var_collapse"]
    assert f.loc[gp0:gp0 + 5, "l1_gap"].all() and f.loc[gp0 + 5, "gap_run"] == 6
    assert f["l1_duplicate"].sum() == 1 and f["l1_out_of_order"].sum() == 1
    # clean region is mostly unflagged
    clean = f.iloc[200:sp - 10]
    assert clean["l1_any"].mean() < 0.02 and clean["l3_flag"].mean() < 0.15


def test_drift_raises_cusum(station):
    df = station.copy().reset_index(drop=True)
    i0 = len(df) // 2
    df.loc[i0:, "water_level_m"] += np.arange(len(df) - i0) * 0.05     # 20 cm/day sensor drift
    f = engine.run_layers(df).frame()
    assert f.loc[i0:i0 + 120, ["cusum_pos", "ph_up"]].max().max() > 1


def test_causal_no_future_dependence(station):
    df = station.copy().reset_index(drop=True)
    cut = len(df) * 2 // 3
    a = engine.run_layers(df.iloc[:cut]).frame()
    b = engine.run_layers(df).frame().iloc[:cut]
    cols = ["l1_rate", "hampel_z", "dz", "stl_z", "cusum_pos", "var_ratio", "iforest_score"]
    pd.testing.assert_frame_equal(a[cols], b[cols])
