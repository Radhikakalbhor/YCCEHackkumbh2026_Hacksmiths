"""Rolling-origin backtest (expanding window, embargo = horizon, no shuffling) for the tabular + baseline models."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from backend import config
from backend.forecast import metrics as M
from backend.forecast.data import HORIZONS, rolling_origin
from backend.forecast.features import FeatureBuilder, feature_columns
from backend.forecast.models import XGB, Persistence, SeasonalMean
from backend.forecast.train import synthetic_panel


def backtest(panel: pd.DataFrame, n_folds: int = 3, seed: int = 0) -> dict:
    from backend.qc.pipeline import neighbor_map

    coords = {s: (g.lat.iloc[0], g.lon.iloc[0]) for s, g in panel.groupby("station_id")}
    nbrs = neighbor_map(coords)
    out = {}
    for hn, h in HORIZONS.items():
        folds = rolling_origin(panel.date, h, n_folds=n_folds)
        rows = []
        for k, s in enumerate(folds):
            fb = FeatureBuilder({hn: h}, nbrs).fit(panel, s.train_end)          # refit per fold on its train only
            X, Y = fb.transform(panel)
            tr = (X.date + pd.Timedelta(days=h) <= s.train_end).to_numpy()
            te = ((X.date >= s.test_start) & (X.date <= s.dev_end)).to_numpy()
            feats = feature_columns(X)
            base = X["depth_now"].to_numpy()[te]
            yt = base + Y.loc[te, hn].to_numpy()
            for name, m in (("persistence", Persistence({hn: h})), ("seasonal_mean", SeasonalMean({hn: h})),
                            ("xgboost", XGB({hn: h}, feats, seed))):
                m.fit(X[tr], Y[tr])
                yp = base + m.predict(X[te])[hn].to_numpy()
                rows.append({"fold": k, "model": name, "train_end": str(s.train_end.date()),
                             **M.all_metrics(yt, yp, base)})
        df = pd.DataFrame(rows)
        out[hn] = df.groupby("model")[["rmse", "mae", "nse", "kge", "skill_vs_persistence"]].mean().round(4) \
            .to_dict(orient="index")
        out[hn]["n_folds"] = len(folds)
    return out


def main():
    res = backtest(synthetic_panel(seed=2025, years=6, n_regions=2))
    (config.ROOT / "eval" / "forecast_backtest.json").write_text(json.dumps(res, indent=2))
    for hn, r in res.items():
        print(hn, {m: (v["rmse"], v["skill_vs_persistence"]) for m, v in r.items() if isinstance(v, dict)},
              "folds", r["n_folds"])
    return res


if __name__ == "__main__":
    main()
