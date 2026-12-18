"""Fault-injection library (§3.2) applied to clean series, with train / held-out fault-type splits.

Injected types and the discriminator class they map to:
  spike, noise_burst                -> SENSOR_SPIKE
  flatline                          -> SENSOR_FLATLINE
  linear_drift, exp_drift, step     -> SENSOR_DRIFT
  gap                               -> GAP
  depletion_linear, depletion_exp   -> TRUE_DEPLETION  (regional, corroborated by neighbors + rain deficit)
Magnitudes also have a train regime and a wider held-out regime.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

CLASSES = ["NORMAL", "SENSOR_SPIKE", "SENSOR_FLATLINE", "SENSOR_DRIFT", "GAP", "TRUE_DEPLETION"]
TYPE_TO_CLASS = {
    "spike": "SENSOR_SPIKE", "noise_burst": "SENSOR_SPIKE", "flatline": "SENSOR_FLATLINE",
    "flatline_jitter": "SENSOR_FLATLINE",
    "linear_drift": "SENSOR_DRIFT", "exp_drift": "SENSOR_DRIFT", "step": "SENSOR_DRIFT", "gap": "GAP",
    "depletion_linear": "TRUE_DEPLETION", "depletion_exp": "TRUE_DEPLETION",
}
TRAIN_TYPES = ["spike", "flatline", "linear_drift", "gap", "depletion_linear"]
HELDOUT_TYPES = ["noise_burst", "exp_drift", "step", "flatline_jitter", "depletion_exp"]
STATION_TYPES = [t for t in TYPE_TO_CLASS if not t.startswith("depletion")]


def _mag(rng, regime: str, train: tuple[float, float], heldout: tuple[float, float]) -> float:
    lo, hi = train if regime == "train" else heldout
    return float(rng.uniform(lo, hi))


def _steps(days: float, cadence_h: float) -> int:
    return max(1, int(round(days * 24 / cadence_h)))


def inject_station(y: np.ndarray, label: np.ndarray, ftype: np.ndarray, i0: int, kind: str,
                   rng: np.random.Generator, cadence_h: float, regime: str = "train") -> int:
    """Inject one station-level fault starting at i0 in place. Returns the end index (exclusive)."""
    n = len(y)
    sign = rng.choice([-1.0, 1.0])
    if kind == "spike":
        L = int(rng.integers(1, 3))
        mag = _mag(rng, regime, (0.8, 5.0), (0.3, 10.0))
        y[i0:i0 + L] += sign * mag * rng.uniform(0.7, 1.0, size=len(y[i0:i0 + L]))
    elif kind == "noise_burst":
        L = int(rng.integers(4, 20))
        sig = _mag(rng, regime, (0.2, 0.8), (0.1, 1.5))
        y[i0:i0 + L] += rng.normal(0, sig, size=len(y[i0:i0 + L]))
    elif kind == "flatline":
        L = int(rng.integers(max(6, _steps(1.5, cadence_h)), _steps(15, cadence_h)))
        stuck = y[i0 - 1] if rng.random() < 0.8 else rng.choice([0.0, round(float(y[i0 - 1]))])
        y[i0:i0 + L] = stuck
    elif kind == "flatline_jitter":
        # held-out variant: stuck sensor reporting its last value with +-1-2 mm quantisation jitter
        L = int(rng.integers(max(6, _steps(1.5, cadence_h)), _steps(15, cadence_h)))
        q = rng.choice([0.001, 0.002])
        y[i0:i0 + L] = y[i0 - 1] + q * rng.integers(-1, 2, size=len(y[i0:i0 + L]))
    elif kind == "linear_drift":
        L = _steps(rng.uniform(10, 60), cadence_h)
        rate = _mag(rng, regime, (0.03, 0.3), (0.01, 0.6)) * cadence_h / 24.0
        y[i0:i0 + L] += sign * rate * np.arange(1, len(y[i0:i0 + L]) + 1)
    elif kind == "exp_drift":
        L = _steps(rng.uniform(10, 60), cadence_h)
        total = _mag(rng, regime, (0.5, 3.0), (0.3, 6.0))
        t = np.linspace(0, 1, len(y[i0:i0 + L]))
        y[i0:i0 + L] += sign * total * (np.expm1(3 * t) / np.expm1(3))
    elif kind == "step":
        L = _steps(rng.uniform(5, 45), cadence_h)
        y[i0:i0 + L] += sign * _mag(rng, regime, (0.5, 3.0), (0.25, 6.0))
    elif kind == "gap":
        L = int(rng.integers(1, _steps(10, cadence_h)))
        y[i0:i0 + L] = np.nan
    else:
        raise ValueError(kind)
    end = min(n, i0 + L)
    label[i0:end] = TYPE_TO_CLASS[kind]
    ftype[i0:end] = kind
    return end


def inject_depletion(region: pd.DataFrame, kind: str, rng: np.random.Generator, cadence_h: float,
                     regime: str = "train") -> pd.DataFrame:
    """Regional depletion: correlated extra drawdown across the region's stations + rainfall deficit."""
    n = region.groupby("station_id").size().min()
    dur = _steps(rng.uniform(25, 90), cadence_h)
    if n < dur + 40:
        return region
    onset = int(rng.integers(20, n - dur))
    rate_day = _mag(rng, regime, (0.02, 0.15), (0.01, 0.3))          # plausible drawdown (m/day)
    out = []
    for _, g in region.groupby("station_id", sort=False):
        g = g.copy()
        k0 = onset + int(rng.integers(-2, 3))
        k0 = max(1, k0)
        L = min(dur, len(g) - k0)
        scale = rng.uniform(0.6, 1.4)
        t = np.arange(1, L + 1)
        if kind == "depletion_linear":
            add = rate_day * scale * cadence_h / 24.0 * t
        else:  # accelerating drawdown
            T = L * cadence_h / 24.0
            add = rate_day * scale * T * (np.expm1(2.0 * t / L) / np.expm1(2.0))
        idx = g.index[k0:k0 + L]
        g.loc[idx, "water_level"] += add
        g.loc[g.index[k0 + L:], "water_level"] += add[-1]               # new, deeper baseline persists
        pre = g.index[max(0, k0 - _steps(30, cadence_h)):k0 + L]
        g.loc[pre, "rainfall_mm"] *= rng.uniform(0.05, 0.4)             # rainfall deficit
        free = g.loc[idx, "label"] == "NORMAL"
        g.loc[idx[free.to_numpy()], "label"] = "TRUE_DEPLETION"
        g.loc[idx[free.to_numpy()], "fault_type"] = kind
        out.append(g)
    return pd.concat(out)


def make_dataset(seed: int, types: list[str], n_regions: int = 6, stations_per_region: int = 4, days: int = 365,
                 cadence_h: float = 6.0, faults_per_station: float = 6.0, depletion_prob: float = 0.7,
                 regime: str = "train") -> pd.DataFrame:
    """Synthetic regions with injected faults. Columns: station_id, timestamp, water_level, water_level_true,
    rainfall_mm, lat, lon, region, label, fault_type."""
    from backend.qc.synth import generate

    rng = np.random.default_rng(seed + 10_000)
    df = generate(n_regions=n_regions, stations_per_region=stations_per_region, days=days,
                  cadence_h=cadence_h, seed=seed)
    df["label"] = "NORMAL"
    df["fault_type"] = ""
    dep_types = [t for t in types if t.startswith("depletion")]
    st_types = [t for t in types if not t.startswith("depletion")]
    regions = []
    for _, reg in df.groupby("region", sort=False):
        if dep_types and rng.random() < depletion_prob:
            reg = inject_depletion(reg, str(rng.choice(dep_types)), rng, cadence_h, regime)
        regions.append(reg)
    df = pd.concat(regions)
    df["water_level_true"] = df["water_level"]
    out = []
    for _, g in df.groupby("station_id", sort=False):
        g = g.copy()
        y = g["water_level"].to_numpy(dtype=float).copy()
        lab = g["label"].to_numpy(dtype=object).copy()
        ft = g["fault_type"].to_numpy(dtype=object).copy()
        n = len(y)
        n_f = rng.poisson(faults_per_station) if st_types else 0
        for _ in range(n_f):
            for _try in range(20):
                i0 = int(rng.integers(_steps(10, cadence_h), n - 10))
                span = slice(max(0, i0 - 8), min(n, i0 + _steps(60, cadence_h)))
                if (lab[span] == "NORMAL").all():
                    break
            else:
                continue
            inject_station(y, lab, ft, i0, str(rng.choice(st_types)), rng, cadence_h, regime)
        g["water_level"] = y
        g["label"] = lab
        g["fault_type"] = ft
        out.append(g)
    return pd.concat(out).sort_values(["station_id", "timestamp"]).reset_index(drop=True)
