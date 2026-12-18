"""End-to-end QC for stations: layers → evidence fusion (with neighbors) → discriminator → causal repair.

Also registers the ingestion processor that runs on every newly ingested batch and persists results.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from backend import config, db
from backend.qc import engine
from backend.qc.discriminator import Discriminator
from backend.qc.features import evidence
from backend.qc.regularize import orient
from backend.qc.repair import causal_repair

_DISC: Discriminator | None = None


def get_discriminator() -> Discriminator:
    global _DISC
    if _DISC is None:
        path = config.MODELS_DIR / "discriminator.joblib"
        if path.exists():
            _DISC = Discriminator.load(path)
        else:
            from backend.qc.train import train
            _DISC = train(quick=True)
    return _DISC


def set_discriminator(d: Discriminator) -> None:
    global _DISC
    _DISC = d


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2 +
         math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def neighbor_map(coords: dict[str, tuple[float, float]], radius_km: float = config.NEIGHBOR_RADIUS_KM) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for s, (la, lo) in coords.items():
        if la is None or lo is None or not np.isfinite(la) or not np.isfinite(lo):
            out[s] = []
            continue
        out[s] = [t for t, (lb, lob) in coords.items() if t != s and lb is not None and lob is not None
                  and np.isfinite(lb) and np.isfinite(lob) and haversine_km(la, lo, lb, lob) <= radius_km]
    return out


def finalize(res: engine.LayerResult, cls: pd.DataFrame) -> pd.DataFrame:
    g = res.grid
    y = g["y"].to_numpy(dtype=float)
    clean_y, repaired = causal_repair(y, cls["label"].to_numpy())
    out = pd.DataFrame({"ts": g["ts"], "value_raw_m": g["value_m"],
                        "value_clean_m": orient(pd.Series(clean_y, index=g.index), res.level_kind),
                        "repaired": repaired})
    return pd.concat([out, cls], axis=1)


def analyze(results: dict[str, engine.LayerResult], nbrs: dict[str, list[str]], disc: Discriminator | None = None,
            stations: list[str] | None = None, explain: bool = True) -> dict[str, pd.DataFrame]:
    disc = disc or get_discriminator()
    out = {}
    for sid in stations or list(results):
        prov, conf = evidence(results[sid], [results[n] for n in nbrs.get(sid, []) if n in results], disc.k)
        out[sid] = finalize(results[sid], disc.classify(prov, conf, explain=explain))
    return out


def analyze_frame(df: pd.DataFrame, level_kind: str = "depth", disc: Discriminator | None = None,
                  radius_km: float = config.NEIGHBOR_RADIUS_KM) -> dict[str, pd.DataFrame]:
    """Analyze any normalized multi-station frame (timestamp, water_level_m, station_id[, lat, lon, rainfall_mm])."""
    results, coords = {}, {}
    for sid, g in df.groupby("station_id", sort=False):
        results[str(sid)] = engine.run_layers(g, level_kind=level_kind)
        coords[str(sid)] = (g["lat"].dropna().iloc[0] if "lat" in g and g["lat"].notna().any() else None,
                            g["lon"].dropna().iloc[0] if "lon" in g and g["lon"].notna().any() else None)
    return analyze(results, neighbor_map(coords, radius_km), disc)


# ---------------- ingestion processor (DB-backed, streaming) ----------------

def _station_frames(conn, sids: list[str]) -> dict[str, pd.DataFrame]:
    q = ("SELECT station_id, ts AS timestamp, value_m AS water_level_m, rainfall_mm FROM readings_raw "
         f"WHERE station_id IN ({','.join('?' * len(sids))}) ORDER BY id")
    raw = pd.read_sql_query(q, conn, params=sids)
    raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True, format="ISO8601")
    return {s: g for s, g in raw.groupby("station_id", sort=False)}


def process_batch(conn, norm: pd.DataFrame) -> list[dict]:
    touched = sorted(norm["station_id"].astype(str).unique())
    results, nbrs = stage_layers(conn, touched)
    return stage_classify(conn, results, nbrs, touched)


def stage_layers(conn, touched: list[str]) -> tuple[dict, dict]:
    """Pipeline step 2: L1/L2/L3 for touched stations and their neighbors (from immutable raw readings)."""
    st = pd.read_sql_query("SELECT station_id, lat, lon, level_kind, cadence_s FROM stations", conn)
    coords = {r.station_id: (r.lat, r.lon) for r in st.itertuples()}
    nbrs = neighbor_map(coords)
    need = sorted(set(touched) | {n for s in touched for n in nbrs.get(s, [])})
    frames = _station_frames(conn, need)
    meta = st.set_index("station_id")
    results = {}
    for s, g in frames.items():
        if g["water_level_m"].notna().sum() < 3:
            continue
        kind = meta.at[s, "level_kind"] if s in meta.index and meta.at[s, "level_kind"] else "depth"
        cad = int(meta.at[s, "cadence_s"]) if s in meta.index and pd.notna(meta.at[s, "cadence_s"]) else None
        results[s] = engine.run_layers(g, cadence_s=cad, level_kind=kind)
    return results, nbrs


def stage_classify(conn, results: dict, nbrs: dict, touched: list[str]) -> list[dict]:
    """Pipeline step 3: evidence fusion + discriminator + causal repair → readings_clean / qc_events."""
    analyzed = analyze(results, nbrs, stations=[s for s in touched if s in results])
    events: list[dict] = []
    for sid, a in analyzed.items():
        prev = pd.read_sql_query("SELECT ts, label, provisional FROM readings_clean WHERE station_id=?", conn,
                                 params=(sid,)).set_index("ts")
        a = a.assign(ts_iso=a["ts"].map(lambda t: t.isoformat()))
        rows = []
        for r in a.itertuples(index=False):
            p = prev.loc[r.ts_iso] if r.ts_iso in prev.index else None
            changed = p is None or p["label"] != r.label or bool(p["provisional"]) != bool(r.provisional)
            if not changed:
                continue
            rows.append({"station_id": sid, "ts": r.ts_iso,
                         "value_raw_m": None if pd.isna(r.value_raw_m) else float(r.value_raw_m),
                         "value_clean_m": None if pd.isna(r.value_clean_m) else float(r.value_clean_m),
                         "label": r.label, "provisional": bool(r.provisional), "confidence": float(r.confidence),
                         "repaired": bool(r.repaired)})
            was_flagged = p is not None and p["label"] != "NORMAL"
            if r.label != "NORMAL" or was_flagged:
                events.append({"type": "qc_event", "station_id": sid, "ts": r.ts_iso, "layer": "discriminator",
                               "label": r.label, "provisional": bool(r.provisional),
                               "confidence": round(float(r.confidence), 4), "escalate": bool(r.escalate),
                               "why": r.why})
        db.upsert_clean(conn, rows)
    db.insert_qc_events(conn, events)
    return events


def register() -> None:
    from backend.ingest import service
    service.register_processor(process_batch)
