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
STAGE_DIR = DIR / "stage"
ALL_MODELS = ("persistence", "seasonal_mean", "xgboost", "random_forest", "gru", "hybrid_xgb_gru")


class Forecaster:
    def __init__(self, model_dir=DIR, stage_dir=STAGE_DIR):
        self.meta = json.loads((model_dir / "meta.json").read_text())
        self.fb = joblib.load(model_dir / "feature_builder.joblib")
        self.models = {
            n: joblib.load(model_dir / f"{n}.joblib")
            for n in ALL_MODELS
            if (model_dir / f"{n}.joblib").exists()
        }
        self.q = self.meta["conformal_halfwidth_90"]
        self.ort = None
        try:
            import onnxruntime as ort
            p = model_dir / "gru.onnx"
            if p.exists():
                self.ort = ort.InferenceSession(str(p), providers=["CPUExecutionProvider"])
        except Exception:  # noqa: BLE001
            self.ort = None

        self.stage_meta = None
        self.stage_fb = None
        self.stage_models: dict = {}
        if (stage_dir / "meta.json").exists():
            self.stage_meta = json.loads((stage_dir / "meta.json").read_text())
            self.stage_fb = joblib.load(stage_dir / "feature_builder.joblib")
            self.stage_models = {
                n: joblib.load(stage_dir / f"{n}.joblib")
                for n in ALL_MODELS
                if (stage_dir / f"{n}.joblib").exists()
            }

    def _features_for_station(self, panel: pd.DataFrame, station_id: str, fb, feat_names: list[str]):
        hist = panel[panel.date >= panel.date.max() - pd.Timedelta(days=400)]
        f = fb.station_frame(hist, station_id)
        f = f.join(fb.neighbor_frame(hist, station_id, f.index))
        f = f[f["observed"] > 0]
        X = f.reset_index().rename(columns={"index": "date"})
        for c in feat_names:
            if c not in X:
                X[c] = np.nan
        return hist, X

    def _latest(self, panel: pd.DataFrame, station_id: str):
        """Features for the latest observed origin of one station, using only its history (+ neighbors)."""
        hist, X = self._features_for_station(panel, station_id, self.fb, self.meta["features"])
        X = X.iloc[[-1]].reset_index(drop=True)
        seq = self.fb.sequences(hist, X, SEQ_LEN)
        return X, seq

    def _predict_row(self, model: str, X: pd.DataFrame, seq) -> pd.DataFrame:
        m = self.models[model]
        if model == "gru" and self.ort is not None:
            xs, xt = m.tensors(X, seq)
            out = self.ort.run(None, {"seq": xs.numpy(), "static": xt.numpy()})[0] * m.y_sd + m.y_mu
            return pd.DataFrame(out, columns=list(HORIZONS))
        return m.predict(X, seq=seq)

    def predict(self, panel: pd.DataFrame, station_id: str, model: str = "xgboost") -> dict:
        t0 = time.perf_counter()
        X, seq = self._latest(panel, station_id)
        delta = self._predict_row(model, X, seq)
        base = float(X["depth_now"].iloc[0])
        origin = pd.Timestamp(X["date"].iloc[0])
        res = {"station_id": station_id, "origin": origin.isoformat(), "model": model, "horizons": {}}
        for hn, h in HORIZONS.items():
            yhat = base + float(delta[hn].iloc[0])
            q = float(self.q[model][hn])
            res["horizons"][hn] = {
                "target_date": (origin + pd.Timedelta(days=h)).date().isoformat(),
                "yhat_depth_m": yhat, "lo": yhat - q, "hi": yhat + q, "interval": "conformal 90%",
            }
        res["latency_ms"] = (time.perf_counter() - t0) * 1000
        return res

    def predict_all(self, panel: pd.DataFrame, station_id: str) -> dict:
        """Run all 6 trained GWL models for the latest origin of `station_id`."""
        X, seq = self._latest(panel, station_id)
        base = float(X["depth_now"].iloc[0])
        origin = pd.Timestamp(X["date"].iloc[0])
        out = {}
        for name in self.models:
            t0 = time.perf_counter()
            delta = self._predict_row(name, X, seq)
            horizons = {}
            for hn, h in HORIZONS.items():
                yhat = base + float(delta[hn].iloc[0])
                q = float(self.q[name][hn])
                horizons[hn] = {
                    "target_date": (origin + pd.Timedelta(days=h)).date().isoformat(),
                    "yhat_depth_m": round(yhat, 3),
                    "lo": round(yhat - q, 3),
                    "hi": round(yhat + q, 3),
                    "interval": "conformal 90%",
                }
            out[name] = {"trained": True, "horizons": horizons, "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
        return {"origin": origin.isoformat(), "depth_now_m": round(base, 3), "models": out}

    def predict_stage(self, panel: pd.DataFrame, station_id: str, stage_now: float | None) -> dict:
        """Run the trained stage-of-extraction proxy models (persistence, seasonal_mean, xgboost)."""
        if stage_now is None or not np.isfinite(stage_now):
            return {
                "available": False,
                "is_proxy": True,
                "reason": "Stage-of-extraction proxy requires rainfall data and >= 1 year of validated history.",
                "trained_models": list(self.stage_models),
                "untrained_models": [m for m in ALL_MODELS if m not in self.stage_models],
            }
        if not self.stage_models or self.stage_fb is None or self.stage_meta is None:
            return {"available": False, "is_proxy": True, "reason": "Stage models not loaded."}
        _, X = self._features_for_station(panel, station_id, self.stage_fb, self.stage_meta["features"])
        X = X.iloc[[-1]]
        origin = pd.Timestamp(X["date"].iloc[0])
        models_out = {}
        for name, m in self.stage_models.items():
            delta = m.predict(X)
            horizons = {}
            for hn, h in HORIZONS.items():
                yhat = float(np.clip(stage_now + float(delta[hn].iloc[0]), 0.0, 300.0))
                q = float(self.stage_meta["conformal_halfwidth_90"][name][hn])
                horizons[hn] = {
                    "target_date": (origin + pd.Timedelta(days=h)).date().isoformat(),
                    "yhat_stage_pct": round(yhat, 1),
                    "lo": round(max(0.0, yhat - q), 1),
                    "hi": round(yhat + q, 1),
                }
            models_out[name] = {"trained": True, "horizons": horizons}
        for m in ALL_MODELS:
            if m not in models_out:
                models_out[m] = {"trained": False, "reason": "Not trained for stage-of-extraction proxy target"}
        return {"available": True, "is_proxy": True, "stage_now_pct": round(float(stage_now), 1), "models": models_out}

    def benchmark_station(self, panel: pd.DataFrame, station_id: str, max_origins: int = 16) -> dict:
        """Backtest all 6 trained GWL models on the station's own real validated history (no synthetic data)."""
        s = panel[panel.station_id == station_id].sort_values("date").copy()
        if len(s) < 40:
            return {"available": False, "reason": "Needs >= 40 validated daily readings for historical backtest."}
        f = self.fb.station_frame(s, station_id)
        f = f.join(self.fb.neighbor_frame(s, station_id, f.index))
        f = f[f["observed"] > 0]
        if len(f) < 10:
            return {"available": False, "reason": "Insufficient observed origins."}
        X_all = f.reset_index().rename(columns={"index": "date"})
        for c in self.meta["features"]:
            if c not in X_all:
                X_all[c] = np.nan

        # Sample up to `max_origins` evenly spaced origins that have at least 7d future ground truth
        idx = np.linspace(0, max(0, len(X_all) - 8), min(max_origins, max(1, len(X_all) - 7)), dtype=int)
        X_eval = X_all.iloc[np.unique(idx)].reset_index(drop=True)
        seq_eval = self.fb.sequences(s, X_eval, SEQ_LEN)

        obs_map = s.dropna(subset=["depth"]).set_index("date")["depth"]
        base = X_eval["depth_now"].to_numpy(dtype=float)
        dates = pd.to_datetime(X_eval["date"])

        results = {}
        for name in self.models:
            delta = self._predict_row(name, X_eval, seq_eval)
            per_h = {}
            for hn, h in HORIZONS.items():
                targets = dates + pd.Timedelta(days=h)
                y_true = np.array([obs_map.get(t, np.nan) for t in targets], dtype=float)
                y_pred = base + delta[hn].to_numpy(dtype=float)
                m = np.isfinite(y_true) & np.isfinite(y_pred)
                if m.sum() == 0:
                    per_h[hn] = {"n_eval": 0, "rmse": None, "mae": None}
                else:
                    err = y_pred[m] - y_true[m]
                    per_h[hn] = {
                        "n_eval": int(m.sum()),
                        "rmse": round(float(np.sqrt(np.mean(err ** 2))), 3),
                        "mae": round(float(np.mean(np.abs(err))), 3),
                    }
            results[name] = per_h
        return {
            "available": True,
            "data_source": "real_station_history",
            "note": "Evaluated on this station's own QC-validated daily observations; models were pre-trained on synthetic DWLR series.",
            "models": results,
        }
