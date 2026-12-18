"""L3 ML layer (§3.2): global, station-agnostic Isolation Forest on causal window features.

Fitted on station-normalized features of reference series (never on the series being scored), so scoring an
unseen station uses no future data from it.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend import config

FEATURES = ["dz", "hampel_z", "stl_z", "log_var_ratio", "cusum_pos", "cusum_neg", "dz_absmax", "flat_frac"]
_MODEL = None


def window_features(l1: pd.DataFrame, l2: pd.DataFrame, cadence_s: int) -> pd.DataFrame:
    per_day = max(1, int(round(86400 / cadence_s)))
    w = max(4, per_day)
    f = pd.DataFrame(index=l2.index)
    f["dz"] = l2["dz"].clip(-50, 50)
    f["hampel_z"] = l2["hampel_z"].clip(-50, 50)
    f["stl_z"] = l2["stl_z"].clip(-50, 50)
    f["log_var_ratio"] = np.log10(l2["var_ratio"].clip(lower=1e-4))
    f["cusum_pos"] = l2["cusum_pos"]
    f["cusum_neg"] = l2["cusum_neg"]
    f["dz_absmax"] = l2["dz"].abs().clip(upper=50).rolling(w, min_periods=1).max()
    f["flat_frac"] = (l1["flat_run"] > 0).astype(float).rolling(w, min_periods=1).mean()
    return f.fillna(0.0)


def fit(frames: list[pd.DataFrame], seed: int = 0):
    from sklearn.ensemble import IsolationForest

    X = pd.concat(frames, ignore_index=True)[FEATURES].to_numpy()
    if len(X) > 200_000:
        X = X[np.random.default_rng(seed).choice(len(X), 200_000, replace=False)]
    return IsolationForest(n_estimators=200, contamination="auto", random_state=seed).fit(X)


def _reference_model():
    """Fit on freshly generated synthetic reference series (independent of any scored station)."""
    from backend.qc import engine
    from backend.qc.synth import generate

    ref = generate(n_regions=4, stations_per_region=3, days=240, seed=12345)
    frames = []
    for _, g in ref.groupby("station_id"):
        res = engine.run_layers(g.rename(columns={"water_level": "water_level_m"}), with_l3=False)
        frames.append(window_features(res.l1, res.l2, res.cadence_s))
    return fit(frames)


def get_model():
    global _MODEL
    if _MODEL is None:
        import joblib

        path = config.MODELS_DIR / "iforest.joblib"
        if path.exists():
            _MODEL = joblib.load(path)
        else:
            _MODEL = _reference_model()
            path.parent.mkdir(parents=True, exist_ok=True)
            joblib.dump(_MODEL, path)
    return _MODEL


def set_model(m) -> None:
    global _MODEL
    _MODEL = m


def score(feats: pd.DataFrame) -> np.ndarray:
    """Higher = more anomalous; > 0 is beyond the Isolation Forest inlier boundary."""
    return -get_model().decision_function(feats[FEATURES].to_numpy())
