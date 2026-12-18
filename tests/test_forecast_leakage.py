"""§3.4 leakage rules as automated CI tests."""
import numpy as np
import pandas as pd
import pytest

from backend.forecast.data import (HORIZONS, LeakageError, Split, assert_no_future, check_split, rolling_origin,
                                   temporal_split)
from backend.forecast.features import FeatureBuilder, feature_columns
from backend.forecast.train import synthetic_panel


@pytest.fixture(scope="module")
def panel():
    return synthetic_panel(seed=77, years=3, n_regions=1, per_region=3)


def test_no_feature_uses_data_after_origin(panel):
    """Features at origin t are identical whether or not data after t exists (truncation test)."""
    split = temporal_split(panel.date, 182)
    fb = FeatureBuilder(HORIZONS).fit(panel, split.train_end)
    X_full, _ = fb.transform(panel)
    assert_no_future(X_full["feature_max_ts"], X_full["date"])
    cols = feature_columns(X_full)
    for t in panel.date.drop_duplicates().quantile([0.4, 0.75], interpolation="nearest"):
        X_cut, _ = fb.transform(panel[panel.date <= t])
        a = X_full[X_full.date == t].set_index("station_id")[cols].sort_index()
        b = X_cut[X_cut.date == t].set_index("station_id")[cols].sort_index()
        assert len(a) and len(b)
        pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-9)


def test_scalers_and_climatology_fit_on_train_only(panel):
    split = temporal_split(panel.date, 182)
    fb1 = FeatureBuilder(HORIZONS).fit(panel, split.train_end)
    tampered = panel.copy()
    tampered.loc[tampered.date > split.train_end, ["depth", "rainfall_mm"]] *= 3
    fb2 = FeatureBuilder(HORIZONS).fit(tampered, split.train_end)
    for sid in fb1.depth_clim:
        assert np.allclose(fb1.depth_clim[sid], fb2.depth_clim[sid])
        assert fb1.depth_mean[sid] == fb2.depth_mean[sid]


def test_embargo_and_order_enforced(panel):
    for h in HORIZONS.values():
        s = temporal_split(panel.date, h)
        assert (s.dev_start - s.train_end).days >= h and (s.test_start - s.dev_end).days >= h
        for f in rolling_origin(panel.date, h, n_folds=3):
            assert (f.test_start - f.train_end).days >= h
    bad = Split(pd.Timestamp("2020-01-01", tz="UTC"), pd.Timestamp("2020-01-10", tz="UTC"),
                pd.Timestamp("2020-06-01", tz="UTC"), pd.Timestamp("2020-09-01", tz="UTC"), 9)
    with pytest.raises(LeakageError):
        check_split(bad, 30)
    with pytest.raises(LeakageError):
        assert_no_future(pd.Series(pd.to_datetime(["2020-01-02"])), pd.Series(pd.to_datetime(["2020-01-01"])))


def test_no_future_weather_inputs(panel):
    """Changing rainfall after the origin must not change any feature (only climatology is allowed)."""
    split = temporal_split(panel.date, 182)
    fb = FeatureBuilder(HORIZONS).fit(panel, split.train_end)
    t = split.dev_start
    p2 = panel.copy()
    p2.loc[p2.date > t, "rainfall_mm"] = 500.0
    a, _ = fb.transform(panel)
    b, _ = fb.transform(p2)
    cols = feature_columns(a)
    pd.testing.assert_frame_equal(a[a.date == t][cols].reset_index(drop=True), b[b.date == t][cols].reset_index(drop=True))
