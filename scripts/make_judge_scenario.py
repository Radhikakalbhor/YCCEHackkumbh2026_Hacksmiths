"""Reproducible judge-scenario DWLR fixture generator (Task 1).

Generates `data/demo/judge_scenario.csv` from `backend.qc.synth` + `backend.qc.faults`:
- Single 6-hourly station (`JUDGE_NGP_01`, Nagpur coordinates, 540 days = 2160 slots)
- Injected faults: (a) spike, (b) linear drift, (c) gap, (d) genuine rapid depletion breach
- Uses non-default column names (`Site_ID`, `Sampled_At`, `Water_Depth_cm`, `Latitude_DD`,
  `Longitude_DD`, `Precipitation_mm`), centimeter depth units, and `DD-MM-YYYY HH:MM` timestamps
  to exercise `backend.ingest.mapper` end-to-end.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from backend import config
from backend.qc import faults, synth

OUT_CSV = config.ROOT / "data" / "demo" / "judge_scenario.csv"
TRUTH_JSON = config.ROOT / "data" / "demo" / "judge_scenario_truth.json"


def build_judge_dataframe(seed: int = 21) -> tuple[pd.DataFrame, dict]:
    df = synth.generate(n_regions=1, stations_per_region=1, days=540, cadence_h=6.0, seed=seed)
    df["station_id"] = "JUDGE_NGP_01"
    df["lat"] = 21.1458
    df["lon"] = 79.0882
    df["label"] = "NORMAL"
    df["fault_type"] = ""

    rng = np.random.default_rng(seed)
    y = df["water_level"].to_numpy(float).copy()
    lab = df["label"].to_numpy(object).copy()
    ft = df["fault_type"].to_numpy(object).copy()

    s0 = 350
    s1 = faults.inject_station(y, lab, ft, s0, "spike", rng, 6.0, "heldout")
    d0 = 520
    d1 = faults.inject_station(y, lab, ft, d0, "linear_drift", rng, 6.0, "train")
    g0 = 1320
    g1 = faults.inject_station(y, lab, ft, g0, "gap", rng, 6.0, "heldout")

    df["water_level"] = y
    df["label"] = lab
    df["fault_type"] = ft

    # Genuine rapid depletion breach over the final ~45 days with accompanying rainfall deficit
    k0, L = 1960, 180
    t = np.arange(1, L + 1)
    add = 0.09 * 0.25 * t
    df.loc[k0:k0 + L - 1, "water_level"] += add
    df.loc[k0 + L:, "water_level"] += add[-1]
    df.loc[k0 - 120:k0 + L - 1, "rainfall_mm"] *= 0.1
    df.loc[k0:k0 + L - 1, "label"] = "TRUE_DEPLETION"
    df.loc[k0:k0 + L - 1, "fault_type"] = "depletion_linear"

    truth = {
        "station_id": "JUDGE_NGP_01",
        "lat": 21.1458,
        "lon": 79.0882,
        "seed": seed,
        "windows": {
            "spike": [df.loc[s0, "timestamp"].isoformat(), df.loc[s1 - 1, "timestamp"].isoformat()],
            "drift": [df.loc[d0, "timestamp"].isoformat(), df.loc[d1 - 1, "timestamp"].isoformat()],
            "gap": [df.loc[g0, "timestamp"].isoformat(), df.loc[g1 - 1, "timestamp"].isoformat()],
            "depletion": [df.loc[k0, "timestamp"].isoformat(), df.loc[k0 + L - 1, "timestamp"].isoformat()],
        },
        "fault_timestamps": {
            "spike": [ts.isoformat() for ts in df.loc[df["fault_type"] == "spike", "timestamp"]],
            "drift": [ts.isoformat() for ts in df.loc[df["fault_type"] == "linear_drift", "timestamp"]],
            "gap": [ts.isoformat() for ts in df.loc[df["fault_type"] == "gap", "timestamp"]],
            "depletion": [ts.isoformat() for ts in df.loc[df["fault_type"] == "depletion_linear", "timestamp"]],
        },
    }

    export = pd.DataFrame({
        "Site_ID": df["station_id"],
        "Sampled_At": df["timestamp"].dt.strftime("%d-%m-%Y %H:%M"),
        "Water_Depth_cm": np.round(df["water_level"] * 100.0, 2),
        "Latitude_DD": df["lat"],
        "Longitude_DD": df["lon"],
        "Precipitation_mm": np.round(df["rainfall_mm"], 3),
    })
    return export, truth


def main() -> None:
    export, truth = build_judge_dataframe()
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    export.to_csv(OUT_CSV, index=False)
    TRUTH_JSON.write_text(json.dumps(truth, indent=2), encoding="utf-8")
    print(f"wrote {len(export)} rows -> {OUT_CSV}")


if __name__ == "__main__":
    main()
