"""Train all six forecast models with leakage-safe splits; calibrate conformal intervals on dev; score blind test.

    python -m backend.forecast.train [--quick] [--data-seed N] [--seed N]
Artifacts → models/forecast/: feature builder, xgb/rf (joblib), gru + hybrid (state dict, TorchScript, ONNX),
meta.json (seeds, split dates, conformal half-widths, metrics). Report → eval/forecast_report.json.
"""
from __future__ import annotations

import argparse
import json
import time

import joblib
import numpy as np
import pandas as pd

from backend import config
from backend.forecast import metrics as M
from backend.forecast.data import HORIZONS, LeakageError, assert_no_future, temporal_split, to_panel
from backend.forecast.features import FeatureBuilder, feature_columns
from backend.forecast.models import GRU, RF, XGB, Hybrid, Persistence, SeasonalMean

OUT = config.MODELS_DIR / "forecast"
GRU_STATIC = None  # filled at train time: subset of tabular features fed to the GRU head
STATIC_KEYS = ["clim_anom", "dep_from_station_mean", "has_clim", "doy_sin", "doy_cos", "nb_anom", "nb_chg30",
               "rain_90d_anom", "spi30_proxy", "spi90_proxy"]


def synthetic_panel(seed: int, years: int = 8, n_regions: int = 3, per_region: int = 4) -> pd.DataFrame:
    from backend.qc.synth import generate

    g = generate(n_regions=n_regions, stations_per_region=per_region, days=int(years * 365), cadence_h=24.0, seed=seed)
    return to_panel(g.rename(columns={"water_level": "depth"}))


def gru_static_feats(X: pd.DataFrame) -> list[str]:
    keys = list(STATIC_KEYS)
    for name in HORIZONS:
        keys += [f"clim_change_{name}", f"rain_clim_next_{name}", f"tdoy_sin_{name}", f"tdoy_cos_{name}"]
    return [k for k in keys if k in X.columns]


def build(panel: pd.DataFrame, split_h: int):
    from backend.qc.pipeline import neighbor_map

    coords = {s: (g.lat.iloc[0], g.lon.iloc[0]) for s, g in panel.groupby("station_id")} if "lat" in panel else {}
    split = temporal_split(panel.date, split_h)
    fb = FeatureBuilder(HORIZONS, neighbor_map(coords)).fit(panel, split.train_end)
    X, Y = fb.transform(panel)
    assert_no_future(X["feature_max_ts"], X["date"])
    return fb, split, X, Y


def masked_targets(Y: pd.DataFrame, X: pd.DataFrame, split, part: str) -> pd.DataFrame:
    """Per-horizon target masking: a row is usable for horizon h only if its target date is inside `part`."""
    Yp = Y.copy()
    for name, h in HORIZONS.items():
        Yp.loc[~split.masks(X["date"], h)[part], name] = np.nan
    return Yp


def export_torch(model: GRU, X: pd.DataFrame, seq: np.ndarray, path_stem, extra=None) -> dict:
    import torch

    xs, xt = model.tensors(X.iloc[:4], seq[:4], None if extra is None else extra[:4])
    info = {}
    # TorchScript (script → trace), else torch.export program (.pt2) on torch builds without TorchScript
    for kind in ("script", "trace"):
        fn = getattr(torch.jit, kind, None)
        if fn is None:
            continue
        try:
            ts = fn(model.net) if kind == "script" else fn(model.net, (xs, xt))
            ts.save(str(path_stem) + ".ts")
            info["torchscript"] = str(path_stem) + ".ts"
            break
        except Exception as e:  # noqa: BLE001
            info[f"torchscript_{kind}_error"] = f"{type(e).__name__}: {e}"[:200]
    if "torchscript" not in info:
        try:
            ep = torch.export.export(model.net, (xs, xt))
            torch.export.save(ep, str(path_stem) + ".pt2")
            info["torch_export"] = str(path_stem) + ".pt2"
        except Exception as e:  # noqa: BLE001
            info["torch_export_error"] = f"{type(e).__name__}: {e}"[:200]
    for dyn in (False, True):
        try:
            kw = {"dynamo": dyn}
            if not dyn:
                kw["dynamic_axes"] = {"seq": {0: "b"}, "static": {0: "b"}, "delta": {0: "b"}}
            torch.onnx.export(model.net, (xs, xt), str(path_stem) + ".onnx", input_names=["seq", "static"],
                              output_names=["delta"], **kw)
            info["onnx"] = str(path_stem) + ".onnx"
            break
        except Exception as e:  # noqa: BLE001
            info[f"onnx_error_dynamo_{dyn}"] = f"{type(e).__name__}: {e}"[:200]
    return info


def train(quick: bool = False, data_seed: int = 2024, seed: int = 0, panel: pd.DataFrame | None = None,
          save: bool = True) -> dict:
    t0 = time.time()
    np.random.seed(seed)
    panel = panel if panel is not None else synthetic_panel(data_seed, years=5 if quick else 8,
                                                            n_regions=2 if quick else 3)
    fb, split, X, Y = build(panel, max(HORIZONS.values()))
    feats = feature_columns(X)
    static_feats = gru_static_feats(X)
    Ytr, Ydv = masked_targets(Y, X, split, "train"), masked_targets(Y, X, split, "dev")
    tr = Ytr.notna().any(axis=1).to_numpy()
    tr_all = Ytr.notna().all(axis=1).to_numpy()                 # multi-horizon nets need every target in train
    dv, te = split.masks(X["date"], 0)["dev"], split.masks(X["date"], 0)["test"]
    if X.loc[tr, "date"].max() + pd.Timedelta(days=min(HORIZONS.values())) > split.train_end + pd.Timedelta(days=1):
        raise LeakageError("train origin whose shortest-horizon target is after train_end")
    seq = fb.sequences(panel, X)
    epochs = 4 if quick else 12
    models = {
        "persistence": Persistence(HORIZONS),
        "seasonal_mean": SeasonalMean(HORIZONS),
        "xgboost": XGB(HORIZONS, feats, seed),
        "random_forest": RF(HORIZONS, feats, seed),
        "gru": GRU(HORIZONS, static_feats, seed, epochs=epochs),
        "hybrid_xgb_gru": Hybrid(HORIZONS, feats, static_feats, seed, epochs=max(3, epochs - 2)),
    }
    for name, m in models.items():
        rows = tr_all if name in ("gru", "hybrid_xgb_gru") else tr
        m.fit(X[rows], Ytr[rows], seq=seq[rows])

    report, conformal = {"seeds": {"data_seed": data_seed, "model_seed": seed},
                         "split": {k: str(v) for k, v in split.__dict__.items()}, "metrics": {}}, {}
    depth_now = X["depth_now"].to_numpy()
    for name, m in models.items():
        p_dv = m.predict(X[dv], seq=seq[dv])
        p_te = m.predict(X[te], seq=seq[te])
        conformal[name], report["metrics"][name] = {}, {}
        for hn in HORIZONS:
            q = M.conformal_q(Ydv.loc[dv, hn].to_numpy() - p_dv[hn].to_numpy(), alpha=0.1)
            conformal[name][hn] = q
            yt = depth_now[te] + Y.loc[te, hn].to_numpy()
            yp = depth_now[te] + p_te[hn].to_numpy()
            met = M.all_metrics(yt, yp, depth_now[te])
            met["coverage_90"] = M.coverage(yt, yp - q, yp + q)
            met["interval_halfwidth_m"] = q
            met["n_test"] = int(np.isfinite(yt).sum())
            report["metrics"][name][hn] = {k: round(v, 4) if isinstance(v, float) else v for k, v in met.items()}
    report["conformal_halfwidth_90"] = conformal
    report["n_train_rows"], report["n_features"] = int(tr.sum()), len(feats)
    if save:
        OUT.mkdir(parents=True, exist_ok=True)
    report["stage_proxy_metrics"] = train_stage(panel, seed, save=save)
    report["train_seconds"] = round(time.time() - t0, 1)

    if save:
        OUT.mkdir(parents=True, exist_ok=True)
        joblib.dump(fb, OUT / "feature_builder.joblib")
        for name in ("xgboost", "random_forest", "persistence", "seasonal_mean"):
            joblib.dump(models[name], OUT / f"{name}.joblib")
        import torch
        for name in ("gru", "hybrid_xgb_gru"):
            joblib.dump(models[name], OUT / f"{name}.joblib")
        report["exports"] = {
            "gru": export_torch(models["gru"], X[te], seq[te], OUT / "gru"),
            "hybrid_corrector": export_torch(models["hybrid_xgb_gru"].corrector, X[te], seq[te],
                                             OUT / "hybrid_corrector",
                                             extra=models["hybrid_xgb_gru"].xgb.predict(X[te].iloc[:4]).to_numpy()),
        }
        meta = {"horizons": HORIZONS, "features": feats, "gru_static": static_feats,
                "seeds": report["seeds"], "split": report["split"], "conformal_halfwidth_90": conformal,
                "torch": torch.__version__}
        (OUT / "meta.json").write_text(json.dumps(meta, indent=2, default=str))
        (config.ROOT / "eval" / "forecast_report.json").write_text(json.dumps(report, indent=2, default=str))
    return report


def stage_panel(panel: pd.DataFrame, aquifer: str = "unknown") -> pd.DataFrame:
    """Daily rolling-12-month stage-of-extraction PROXY per station (from §3.3 analytics) as a forecast target."""
    from backend.analytics.recharge import stage_of_extraction_proxy

    out = []
    for sid, g in panel.groupby("station_id", sort=False):
        d = g.set_index("date")[["depth", "rainfall_mm"]]
        st = stage_of_extraction_proxy(d, aquifer)["stage_of_extraction_pct_proxy"].clip(0, 500)
        out.append(g.assign(depth=st.to_numpy()))      # reuse the 'depth' slot as the generic target column
    return pd.concat(out, ignore_index=True)


def train_stage(panel: pd.DataFrame, seed: int = 0, save: bool = True) -> dict:
    sp = stage_panel(panel)
    fb, split, X, Y = build(sp, max(HORIZONS.values()))
    feats = feature_columns(X)
    Ytr = masked_targets(Y, X, split, "train")
    tr = Ytr.notna().any(axis=1).to_numpy()
    te = split.masks(X["date"], 0)["test"]
    dv = split.masks(X["date"], 0)["dev"]
    Ydv = masked_targets(Y, X, split, "dev")
    rep, q = {}, {}
    base = X["depth_now"].to_numpy()
    for name, m in (("persistence", Persistence(HORIZONS)), ("seasonal_mean", SeasonalMean(HORIZONS)),
                    ("xgboost", XGB(HORIZONS, feats, seed))):
        m.fit(X[tr], Ytr[tr])
        p_dv, p_te = m.predict(X[dv]), m.predict(X[te])
        rep[name], q[name] = {}, {}
        for hn in HORIZONS:
            q[name][hn] = M.conformal_q(Ydv.loc[dv, hn].to_numpy() - p_dv[hn].to_numpy())
            yt, yp = base[te] + Y.loc[te, hn].to_numpy(), base[te] + p_te[hn].to_numpy()
            rep[name][hn] = {k: round(v, 4) for k, v in M.all_metrics(yt, yp, base[te]).items()}
        if save:
            (OUT / "stage").mkdir(parents=True, exist_ok=True)
            joblib.dump(m, OUT / "stage" / f"{name}.joblib")
    if save:
        joblib.dump(fb, OUT / "stage" / "feature_builder.joblib")
        (OUT / "stage" / "meta.json").write_text(json.dumps({"target": "stage_of_extraction_pct_proxy",
                                                              "is_proxy": True, "features": feats,
                                                              "conformal_halfwidth_90": q}, indent=2))
    return rep


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--data-seed", type=int, default=2024)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    r = train(quick=a.quick, data_seed=a.data_seed, seed=a.seed)
    for name, hm in r["metrics"].items():
        print(name.ljust(16), " ".join(f"{h}: rmse={v['rmse']:.3f} skill={v['skill_vs_persistence']:.3f} "
                                       f"cov={v['coverage_90']:.2f}" for h, v in hm.items()))
    print(f"seeds={r['seeds']} train_rows={r['n_train_rows']} {r['train_seconds']}s")
