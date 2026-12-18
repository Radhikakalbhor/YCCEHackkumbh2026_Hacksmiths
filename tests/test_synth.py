import numpy as np

from backend.qc.synth import generate


def test_generate_shapes_and_physics():
    df = generate(n_regions=2, stations_per_region=3, days=60, seed=7)
    assert df.station_id.nunique() == 6
    assert len(df) == 6 * 60 * 4
    assert (df.water_level > 0).all() and (df.water_level < 150).all()
    # 6-hourly changes are physically plausible
    d = df.groupby("station_id").water_level.diff().abs().dropna()
    assert d.max() < 2.0
    # different seeds give different data
    assert not np.allclose(generate(days=10, seed=1).water_level[:40], generate(days=10, seed=2).water_level[:40])
