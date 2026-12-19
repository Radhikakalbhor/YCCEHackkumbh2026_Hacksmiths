import numpy as np
import pandas as pd

from backend.forecast.infer import ALL_MODELS, Forecaster


def _panel(days: int = 120) -> pd.DataFrame:
    dates = pd.date_range("2024-01-01", periods=days, freq="D", tz="UTC")
    depth = 10.0 + 0.02 * np.arange(days) + 0.3 * np.sin(np.arange(days) / 7.0)
    return pd.DataFrame({"station_id": "S_TEST", "date": dates, "depth": depth, "rainfall_mm": np.nan})


def test_forecaster_all_models_stage_and_benchmark():
    fc = Forecaster()
    panel = _panel(120)

    gwl = fc.predict_all(panel, "S_TEST")
    assert set(gwl["models"]) == set(ALL_MODELS)
    for m in ALL_MODELS:
        assert set(gwl["models"][m]["horizons"]) == {"7d", "1m", "6m"}
        for h in ("7d", "1m", "6m"):
            x = gwl["models"][m]["horizons"][h]
            assert x["lo"] <= x["yhat_depth_m"] <= x["hi"]

    st_unavail = fc.predict_stage(panel, "S_TEST", None)
    assert st_unavail["available"] is False

    st_ok = fc.predict_stage(panel, "S_TEST", 65.0)
    assert st_ok["available"] is True
    assert st_ok["models"]["xgboost"]["trained"] is True
    assert st_ok["models"]["random_forest"]["trained"] is False

    bm = fc.benchmark_station(panel, "S_TEST", max_origins=8)
    assert bm["available"] is True
    assert set(bm["models"]) == set(ALL_MODELS)
    assert bm["models"]["xgboost"]["7d"]["n_eval"] > 0
    assert bm["models"]["random_forest"]["7d"]["rmse"] is not None
