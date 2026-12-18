"""One-line forecast smoke: load saved weights, forecast an unseen synthetic station set, check latency < 1 s/horizon."""
import sys


def main() -> int:
    try:
        from backend.forecast.data import HORIZONS
        from backend.forecast.infer import DIR, Forecaster
        from backend.forecast.train import synthetic_panel

        if not (DIR / "meta.json").exists():
            print("FORECAST SMOKE FAIL no weights: run `run.ps1 train`")
            return 1
        fc = Forecaster()
        panel = synthetic_panel(seed=909, years=2, n_regions=1, per_region=2)     # unseen series
        sid = panel.station_id.iloc[0]
        worst, ok = 0.0, True
        for model in fc.models:
            r = fc.predict(panel, sid, model=model)
            worst = max(worst, r["latency_ms"] / len(HORIZONS))
            for v in r["horizons"].values():
                ok &= v["lo"] <= v["yhat_depth_m"] <= v["hi"]
        ok &= worst < 1000
        print(f"FORECAST SMOKE {'PASS' if ok else 'FAIL'} models={len(fc.models)} worst_latency_per_horizon={worst:.0f}ms "
              f"onnx={'yes' if fc.ort else 'no'}")
        return 0 if ok else 1
    except Exception as e:  # noqa: BLE001
        print(f"FORECAST SMOKE FAIL {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
