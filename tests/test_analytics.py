import numpy as np
import pandas as pd

from backend.analytics import recharge as A
from backend.qc.synth import generate


def _station(days=3 * 365, seed=5):
    g = generate(n_regions=1, stations_per_region=1, days=days, seed=seed)
    return g.rename(columns={"water_level": "depth"})[["timestamp", "depth", "rainfall_mm"]]


def test_theil_sen_recovers_slope_and_is_robust():
    idx = pd.date_range("2020-01-01", periods=200, freq="D", tz="UTC")
    y = pd.Series(0.02 * np.arange(200) + np.random.default_rng(0).normal(0, 0.005, 200), index=idx)
    y.iloc[100] += 5  # outlier
    s = A.theil_sen_rolling(y, 30)
    assert abs(s.iloc[-1] - 0.02) < 0.002 and abs(s.iloc[110] - 0.02) < 0.003
    # causal: changing the future does not change the past
    y2 = y.copy(); y2.iloc[150:] += 3
    assert np.allclose(s.iloc[:150], A.theil_sen_rolling(y2, 30).iloc[:150], equal_nan=True)


def test_wtf_and_stage_and_risk():
    daily = A.to_daily(_station())
    w = A.wtf_recharge(daily, "deccan_basalt_weathered")
    assert len(w) >= 2 and (w.delta_h_m >= 0).all() and (w.recharge_wtf_mm >= 0).all()
    assert np.allclose(w.recharge_wtf_mm, w.sy * w.delta_h_m * 1000)
    assert not w.norms_verified.any()                                     # flagged until GEC-2015 check
    st = A.stage_of_extraction_proxy(daily)
    assert st.is_proxy.all() and st.stage_of_extraction_pct_proxy.dropna().ge(0).all()
    rc = A.rainfall_correlation(daily)
    assert rc["best_lag_days"] is not None and rc["best_corr"] > 0      # rain → rise
    assert A.stage_category(65) == "Safe" and A.stage_category(95) == "Critical" and A.stage_category(120) == "Over-exploited"
    r = A.classify_risk(120, 0.8, 97, 0.08)
    assert r.level == "Critical" and len(r.reasons) == 4
    assert A.classify_risk(40, -0.2, 30, -0.01).level == "Low"
    out = A.analyze_station(_station())
    assert out["risk"].level in {"Low", "Moderate", "High", "Critical"}
    assert "proxy" in " ".join(r.reasons).lower()


def test_cgwb_assessment_optional_loader(tmp_path):
    assert A.load_cgwb_assessment() is None
    assert A.match_cgwb_assessment("Nagpur") is None
    p = tmp_path / "cgwb_block_assessment.csv"
    p.write_text("district,block,stage_pct,category\nNagpur,Saoner,92.5,Critical\n", encoding="utf-8")
    m = A.match_cgwb_assessment("Nagpur", "Saoner", data_dir=tmp_path)
    assert m is not None and m["category"] == "Critical" and m["source"] == "cgwb_annual_assessment"
