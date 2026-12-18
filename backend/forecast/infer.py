"""Live inference (§3.4): weights loaded once at startup; each new reading → features for the latest origin only
→ prediction per horizon with conformal interval. GRU runs through ONNX Runtime when available."""
from __future__ import annotations

import json
import time

import joblib
import numpy as np
import pandas as pd

from backend import config
from backend.forecast.data import HORIZONS
from backend.forecast.features import SEQ_LEN

DIR = config.MODELS_DIR / "forecast"


class Forecaster:
    def __init__(self, model_dir=DIR):
        self.meta = json.loads((model_dir / "meta.json").read_text())
        self.fb = joblib.load(model_dir / "feature_builder.joblib")
        self.models = {n: joblib.load(model_dir / f"{n}.joblib")
                       for n in ("persistence", "seasonal_mean", "xgboost", "random_forest", "gru", "hybrid_xgb_gru")}
        self.q = self.meta["conformal_halfwidth_90"]
        self.ort = None
        try:
            import onnxruntime as ort
            p = model_dir / "gru.onnx"
            if p.exists():
                self.ort = ort.InferenceSession(str(p), providers=["CPUExecutionProvider"])
        except Exception:  # noqa: BLE001
            self.ort = None

    def _latest(self, panel: pd.DataFrame, station_id: str):
        """Features for the latest observed origin of one station, using only its history (+ neighbors)."""
        hist = panel[panel.date >= panel.date.max() - pd.Timedelta(days=400)]     # enough for all lags/rolls
        f = self.fb.station_frame(hist, station_id)
        f = f.join(self.fb.neighbor_frame(hist, station_id, f.index))
        f = f[f["observed"] > 0].iloc[[-1]]
        X = f.reset_index().rename(columns={"index": "date"})
        for c in self.meta["features"]:
            if c not in X:
                X[c] = np.nan
        seq = self.fb.sequences(hist, X, SEQ_LEN)
        return X, seq

    def predict(self, panel: pd.DataFrame, station_id: str, model: str = "xgboost") -> dict:
        t0 = time.perf_counter()
        X, seq = self._latest(panel, station_id)
        m = self.models[model]
        if model == "gru" and self.ort is not None:
            xs, xt = m.tensors(X, seq)
            out = self.ort.run(None, {"seq": xs.numpy(), "static": xt.numpy()})[0] * m.y_sd + m.y_mu
            delta = pd.DataFrame(out, columns=list(HORIZONS))
        else:
            delta = m.predict(X, seq=seq)
        base = float(X["depth_now"].iloc[0])
        origin = pd.Timestamp(X["date"].iloc[0])
        res = {"station_id": station_id, "origin": origin.isoformat(), "model": model, "horizons": {}}
        for hn, h in HORIZONS.items():
            yhat = base + float(delta[hn].iloc[0])
            q = float(self.q[model][hn])
            res["horizons"][hn] = {"target_date": (origin + pd.Timedelta(days=h)).date().isoformat(),
                                   "yhat_depth_m": yhat, "lo": yhat - q, "hi": yhat + q, "interval": "conformal 90%"}
        res["latency_ms"] = (time.perf_counter() - t0) * 1000
        return res
