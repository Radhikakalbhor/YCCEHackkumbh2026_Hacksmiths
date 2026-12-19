"""Generate seeded SIMULATED Nagpur demo wells for Explorer3D from synth + faults + QC + analytics."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from backend import config
from backend.analytics.recharge import analyze_station
from backend.qc import faults, pipeline, synth

OUT_JSON = config.ROOT / "frontend" / "src" / "explorer" / "demo" / "nagpur_demo_wells.json"

# Synthetic placements around Nagpur district (explicitly marked as simulated locations)
SPECS = [
    ("SIM_NGP_01", "Hingna (Sim)", 21.080, 78.960, "normal"),
    ("SIM_NGP_02", "Kamptee (Sim)", 21.225, 79.195, "normal"),
    ("SIM_NGP_03", "Kalmeshwar (Sim)", 21.235, 78.915, "normal"),
    ("SIM_NGP_04", "Umred (Sim)", 20.855, 79.325, "normal"),
    ("SIM_NGP_05", "Parseoni (Sim)", 21.380, 79.155, "normal"),
    ("SIM_NGP_06", "Saoner (Sim Spike)", 21.390, 78.920, "spike"),
    ("SIM_NGP_07", "Katol (Sim Drift)", 21.270, 78.590, "linear_drift"),
    ("SIM_NGP_08", "Narkhed (Sim Flatline)", 21.460, 78.535, "flatline"),
    ("SIM_NGP_09", "Ramtek (Sim Gap)", 21.395, 79.325, "gap"),
    ("SIM_NGP_10", "Mauda (Sim Breach)", 21.150, 79.390, "depletion"),
]


def build_demo_wells(seed: int = 2026) -> list[dict]:
    base = synth.generate(n_regions=1, stations_per_region=len(SPECS), days=420, cadence_h=6.0, seed=seed)
    sids = sorted(base["station_id"].unique())
    rng = np.random.default_rng(seed)

    frames = []
    for raw_sid, (sid, name, lat, lon, kind) in zip(sids, SPECS):
        g = base[base["station_id"] == raw_sid].copy().reset_index(drop=True)
        g["station_id"] = sid
        g["lat"] = lat
        g["lon"] = lon
        y = g["water_level"].to_numpy(float).copy()
        lab = np.full(len(y), "NORMAL", dtype=object)
        ft = np.full(len(y), "", dtype=object)

        if kind == "spike":
            faults.inject_station(y, lab, ft, len(y) - 8, "spike", rng, 6.0, "heldout")
        elif kind == "linear_drift":
            faults.inject_station(y, lab, ft, len(y) - 60, "linear_drift", rng, 6.0, "train")
        elif kind == "flatline":
            faults.inject_station(y, lab, ft, len(y) - 36, "flatline", rng, 6.0, "train")
        elif kind == "gap":
            faults.inject_station(y, lab, ft, len(y) - 16, "gap", rng, 6.0, "heldout")
        elif kind == "depletion":
            k0 = len(y) - 200
            t = np.arange(1, len(y) - k0 + 1)
            y[k0:] += 0.14 * 0.25 * t
            g.loc[max(0, k0 - 120):, "rainfall_mm"] *= 0.1

        g["water_level_m"] = y
        frames.append(g)

    full = pd.concat(frames, ignore_index=True)
    # Force solo evaluation for each demo well (no accidental neighbor coupling across fault types)
    qc_out = pipeline.analyze_frame(full, radius_km=0.0)

    wells = []
    for sid, name, lat, lon, kind in SPECS:
        clean = qc_out[sid]
        valid = clean[clean["label"].isin(["NORMAL", "TRUE_DEPLETION"]) & (~clean["provisional"].astype(bool))]
        a_in = pd.DataFrame({
            "timestamp": valid["ts"],
            "depth": valid["value_raw_m"],
        })
        an = analyze_station(a_in)
        risk = an["risk"].level
        qc_flags = int((~clean["label"].isin(["NORMAL", "TRUE_DEPLETION"])).sum())
        latest_row = clean.iloc[-1]
        latest_obs = clean[clean["value_raw_m"].notna()].iloc[-1] if clean["value_raw_m"].notna().any() else latest_row
        recent_flags = clean.iloc[-56:]
        non_norm = recent_flags[recent_flags["label"] != "NORMAL"]
        qc_status = str(non_norm.iloc[0]["label"]) if (kind == "spike" and (non_norm["label"] == "SENSOR_SPIKE").any()) \
            else (str(non_norm.iloc[-1]["label"]) if (kind != "normal" and len(non_norm)) else str(latest_row["label"]))
        if kind == "spike" and (non_norm["label"] == "SENSOR_SPIKE").any():
            qc_status = "SENSOR_SPIKE"
        wells.append({
            "station_id": sid,
            "name": name,
            "district": "Nagpur",
            "state": "Maharashtra",
            "lat": lat,
            "lon": lon,
            "has_coords": True,
            "source": "SIMULATED",
            "location_note": "simulated location",
            "resolution": "live",
            "risk": risk,
            "risk_source": "analytics",
            "qc_flags": qc_flags,
            "open_alerts": 1 if risk in ("High", "Critical") else 0,
            "latest_depth_m": None if pd.isna(latest_obs["value_raw_m"]) else round(float(latest_obs["value_raw_m"]), 3),
            "last_observation": pd.Timestamp(latest_obs["ts"]).isoformat(),
            "qc_status": qc_status,
            "slope_30d_m_per_day": None if not np.isfinite(an["slopes"]["slope_30d_m_per_day"].dropna().iloc[-1])
            else round(float(an["slopes"]["slope_30d_m_per_day"].dropna().iloc[-1]), 5),
            "trend_m_per_year": None if an["trend_m_per_year"] is None else round(float(an["trend_m_per_year"]), 3),
            "risk_reasons": an["risk"].reasons,
            "scenario_kind": kind,
        })
    return wells


def main() -> None:
    wells = build_demo_wells()
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(wells, indent=2), encoding="utf-8")
    print(f"wrote {len(wells)} simulated wells -> {OUT_JSON}")
    for w in wells:
        print(w["station_id"], w["scenario_kind"], "risk=", w["risk"], "qc_flags=", w["qc_flags"], "latest_qc=", w["qc_status"])


if __name__ == "__main__":
    main()
