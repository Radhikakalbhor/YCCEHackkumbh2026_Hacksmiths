"""Train the discriminator on fault-injected synthetic series (train fault types only)."""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from backend import config
from backend.qc import engine, faults
from backend.qc.discriminator import Discriminator
from backend.qc.features import evidence
from backend.qc.pipeline import neighbor_map


def build_features(ds: pd.DataFrame, k: int, rng: np.random.Generator, solo_frac: float = 0.3,
                   no_rain_frac: float = 0.3, with_inj: bool = False) -> tuple:
    """Features + labels from a labelled dataset. Random stations lose neighbors / rainfall so the model learns
    the single-station and no-context fallbacks."""
    ds = ds.rename(columns={"water_level": "water_level_m"})
    results, coords, labels = {}, {}, {}
    for sid, g in ds.groupby("station_id", sort=False):
        g = g.copy()
        if rng.random() < no_rain_frac:
            g["rainfall_mm"] = np.nan
        res = engine.run_layers(g)
        results[sid] = res
        coords[sid] = (g["lat"].iloc[0], g["lon"].iloc[0])
        lab = g.set_index("timestamp")[["label", "fault_type"]].copy()
        lab["inj_m"] = (g.set_index("timestamp")["water_level_m"] - g.set_index("timestamp")["water_level_true"]).abs()
        labels[sid] = lab.reindex(res.grid["ts"]).reset_index(drop=True)
    nbrs = neighbor_map(coords)
    P, Cf, L, T, J = [], [], [], [], []
    for sid, res in results.items():
        nb = [] if rng.random() < solo_frac else [results[n] for n in nbrs[sid]]
        prov, conf = evidence(res, nb, k)
        lab = labels[sid]
        P.append(prov), Cf.append(conf), L.append(lab["label"].fillna("GAP")), T.append(lab["fault_type"].fillna(""))
        J.append(lab["inj_m"])
    out = (pd.concat(P, ignore_index=True), pd.concat(Cf, ignore_index=True),
           pd.concat(L, ignore_index=True), pd.concat(T, ignore_index=True))
    return out + (pd.concat(J, ignore_index=True),) if with_inj else out


def training_set(seeds: list[int], k: int, regime: str = "train", types=None, with_inj: bool = False, **kw):
    rng = np.random.default_rng(sum(seeds) + 7)
    parts = [build_features(faults.make_dataset(s, types or faults.TRAIN_TYPES, regime=regime, **kw), k, rng,
                            with_inj=with_inj) for s in seeds]
    return tuple(pd.concat([p[i] for p in parts], ignore_index=True) for i in range(len(parts[0])))


def _subsample_normal(P, Cf, L, ratio: float, rng):
    normal = np.flatnonzero((L == "NORMAL").to_numpy())
    other = np.flatnonzero((L != "NORMAL").to_numpy())
    keep_n = rng.choice(normal, size=min(len(normal), int(ratio * len(other))), replace=False)
    idx = np.sort(np.concatenate([keep_n, other]))
    return P.iloc[idx], Cf.iloc[idx], L.iloc[idx]


def train(quick: bool = False, seeds: list[int] | None = None, save: bool = True) -> Discriminator:
    k = config.CONFIRM_K
    seeds = seeds or ([101, 102] if quick else [101, 102, 103, 104, 105, 106])
    kw = {"n_regions": 4, "days": 300} if quick else {"n_regions": 6, "days": 365}
    P, Cf, L, _ = training_set(seeds, k, **kw)
    rng = np.random.default_rng(0)
    P, Cf, L = _subsample_normal(P, Cf, L, 3.0, rng)
    disc = Discriminator(k=k).fit(P, Cf, L)
    disc.meta.update({"seeds": seeds, "train_types": faults.TRAIN_TYPES, "rows": int(len(L))})
    if save:
        disc.save()
    return disc


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    d = train(quick=a.quick)
    print(f"trained discriminator on {d.meta['rows']} rows -> {config.MODELS_DIR / 'discriminator.joblib'}")
