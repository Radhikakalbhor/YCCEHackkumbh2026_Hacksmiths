"""One-line analytics smoke on a freshly generated station."""
import sys

import numpy as np


def main() -> int:
    try:
        from backend.analytics.recharge import analyze_station
        from backend.qc.synth import generate

        g = generate(n_regions=1, stations_per_region=1, days=3 * 365, seed=np.random.SeedSequence().entropy % 10**6)
        out = analyze_station(g.rename(columns={"water_level": "depth"}), "deccan_basalt_weathered")
        ok = len(out["recharge_wtf"]) >= 2 and out["slopes"].notna().any().all() and out["stage"].is_proxy.all()
        print(f"ANALYTICS SMOKE {'PASS' if ok else 'FAIL'} years={len(out['recharge_wtf'])} "
              f"lag={out['rain_corr']['best_lag_days']}d risk={out['risk'].level}")
        return 0 if ok else 1
    except Exception as e:  # noqa: BLE001
        print(f"ANALYTICS SMOKE FAIL {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
