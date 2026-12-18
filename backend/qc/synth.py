"""Synthetic DWLR series generator (placeholder data until real series are loaded).

Physically-motivated depth-below-ground (mbgl) model per station:
  depth = base + long_trend + seasonal_pumping - recharge_store + diurnal_pumping + AR(1) + sensor noise
where recharge_store is driven by a region-shared stochastic monsoon rainfall process. Stations in a region are
clustered spatially (neighbors), regions are far apart. Everything is randomised from a seed; nothing is fixed.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class SynthConfig:
    n_regions: int = 3
    stations_per_region: int = 4
    days: int = 365
    cadence_h: float = 6.0
    seed: int = 0


def _rainfall(rng: np.random.Generator, ts: pd.DatetimeIndex, cadence_h: float) -> np.ndarray:
    doy = ts.dayofyear.values
    # monsoon probability peaks ~ mid-July, with a random annual intensity factor
    p_wet = 0.04 + 0.5 * np.exp(-0.5 * ((doy - rng.uniform(185, 215)) / rng.uniform(25, 40)) ** 2)
    p_wet = p_wet * cadence_h / 24.0 * 2.0
    wet = rng.random(len(ts)) < np.clip(p_wet, 0, 0.95)
    amount = rng.gamma(shape=0.8, scale=rng.uniform(6, 14) * cadence_h / 6.0, size=len(ts))
    return np.where(wet, amount, 0.0)


def _station_series(rng, ts, rain, cadence_h):
    n = len(ts)
    t_days = np.arange(n) * cadence_h / 24.0
    base = rng.uniform(2.0, 40.0)
    trend = rng.normal(0.0, 0.3) / 365.0 * t_days                        # m/yr long-term trend
    doy = ts.dayofyear.values
    pump_amp = rng.uniform(0.3, 3.0)
    seasonal = pump_amp * np.sin(2 * np.pi * (doy - rng.uniform(60, 100)) / 365.25)
    tau_steps = rng.uniform(20, 90) * 24.0 / cadence_h                    # recharge recession time constant
    beta = rng.uniform(0.002, 0.01)                                       # m of rise per mm infiltrated
    decay = np.exp(-1.0 / tau_steps)
    store = np.zeros(n)
    for i in range(1, n):
        store[i] = store[i - 1] * decay + beta * rain[i]
    hours = ts.hour.values + ts.minute.values / 60.0
    diurnal = rng.uniform(0.0, 0.05) * np.sin(2 * np.pi * (hours - rng.uniform(0, 24)) / 24.0)
    phi, sig = rng.uniform(0.85, 0.98), rng.uniform(0.005, 0.03)
    ar = np.zeros(n)
    eps = rng.normal(0, sig, n)
    for i in range(1, n):
        ar[i] = phi * ar[i - 1] + eps[i]
    noise = rng.normal(0, rng.uniform(0.002, 0.01), n)
    depth = base + trend + seasonal - store + diurnal + ar + noise
    return np.clip(depth, 0.1, None)


def generate(cfg: SynthConfig | None = None, **kw) -> pd.DataFrame:
    """Return long-format frame: station_id, timestamp, water_level (mbgl), rainfall_mm, lat, lon, region."""
    cfg = cfg or SynthConfig(**kw)
    rng = np.random.default_rng(cfg.seed)
    start = pd.Timestamp("2015-01-01", tz="UTC") + pd.Timedelta(days=int(rng.integers(0, 3000)))
    n = int(cfg.days * 24 / cfg.cadence_h)
    ts = pd.date_range(start, periods=n, freq=pd.Timedelta(hours=cfg.cadence_h))
    frames = []
    for r in range(cfg.n_regions):
        rain = _rainfall(rng, ts, cfg.cadence_h)
        clat, clon = rng.uniform(10, 30), rng.uniform(70, 88)
        for s in range(cfg.stations_per_region):
            local_rain = rain * rng.uniform(0.7, 1.3)                      # spatial rainfall variability
            frames.append(pd.DataFrame({
                "station_id": f"R{cfg.seed}_{r}_S{s}",
                "timestamp": ts,
                "water_level": _station_series(rng, ts, local_rain, cfg.cadence_h),
                "rainfall_mm": local_rain,
                "lat": clat + rng.normal(0, 0.05),
                "lon": clon + rng.normal(0, 0.05),
                "region": f"R{cfg.seed}_{r}",
            }))
    return pd.concat(frames, ignore_index=True)
