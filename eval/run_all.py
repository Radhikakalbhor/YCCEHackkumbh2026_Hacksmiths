"""One-command evaluation (§5). Fixed, logged seeds; everything runs on SYNTHETIC data (labelled as such).

    python -m eval.run_all [--quick] [--skip-forecast-train]
Writes eval/eval_summary.json and regenerates EVAL_REPORT.md.
  1 QC ablation: raw pipeline vs QC-validated pipeline → false crises, depletion recall, detection latency;
    per-fault precision/recall (eval_qc, held-out fault types)
  2 forecast table: 6 models × 3 horizons × RMSE/MAE/NSE/KGE (+skill, coverage) on the blind holdout
  3 surge-day false-alarm rate (alerts per station-month), monsoon-aware vs naive thresholds
  4 grounding: % of recommendation lines with a valid [doc, page] citation; refusal behaviour
  5 end-to-end latency median / p95 over unseen streams, with the network OFF
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd

from backend import config, db

if (config.ROOT / "data" / "processed" / "rag" / "index_meta.json").exists():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")      # models are cached; must be set before HF libs import

SEEDS ={"qc_eval": [903, 904], "ablation": 5150, "surge": 6160, "latency": [7001, 7002, 7003, 7004, 7005],
         "grounding": 8080, "forecast_data": 2024, "forecast_model": 0}
OUT = config.ROOT / "eval"


# ------------------------------------------------------------------ 1. QC ablation
def _alerts_for(daily_by_station: dict, cfg=None) -> list[dict]:
    from backend.alerts.engine import AlertEngine
    c = db.connect(":memory:")
    db.init_db(c)
    eng = AlertEngine(c, cfg)
    ev = []
    for s, d in daily_by_station.items():
        ev += eng.process(s, d)
    return ev


def _daily(ts, values, labels=None, provisional=None):
    from backend.alerts.engine import validated_daily
    clean = pd.DataFrame({"ts": [t.isoformat() for t in ts], "value_raw_m": values,
                          "label": labels if labels is not None else ["NORMAL"] * len(ts),
                          "provisional": provisional if provisional is not None else [False] * len(ts)})
    return validated_daily(clean)


def qc_ablation(quick: bool) -> dict:
    from backend.qc import faults
    from backend.qc.pipeline import analyze_frame

    ds = faults.make_dataset(SEEDS["ablation"], faults.HELDOUT_TYPES + ["spike", "gap"], n_regions=3 if quick else 4,
                             stations_per_region=3, days=420 if quick else 540, depletion_prob=0.5, regime="heldout")
    out = analyze_frame(ds.rename(columns={"water_level": "water_level_m"}))
    raw_d, val_d, truth = {}, {}, {}
    for sid, a in out.items():
        g = ds[ds.station_id == sid].set_index("timestamp")
        raw_d[sid] = _daily(a.ts, a.value_raw_m.to_numpy())                       # no QC: every reading trusted
        val_d[sid] = _daily(a.ts, a.value_raw_m.to_numpy(), a.label.tolist(), a.provisional.tolist())
        dep = g.index[g.label == "TRUE_DEPLETION"]
        truth[sid] = (dep.min(), dep.max()) if len(dep) else None
        val_d[sid].attrs["first_qc_depletion"] = a.ts[(a.label == "TRUE_DEPLETION") & ~a.provisional].min() \
            if ((a.label == "TRUE_DEPLETION") & ~a.provisional).any() else None
    res = {}
    for name, dd in (("raw_no_qc", raw_d), ("qc_validated", val_d)):
        ev = [e for e in _alerts_for(dd) if e["action"] == "raised"]
        false, true_hits, lat = 0, set(), []
        for e in ev:
            t = truth[e["station_id"]]
            day = pd.Timestamp(e["data_day"])
            if t and t[0] - pd.Timedelta(days=7) <= day <= t[1] + pd.Timedelta(days=30):
                if e["station_id"] not in true_hits:
                    lat.append((day - t[0]).days)
                true_hits.add(e["station_id"])
            else:
                false += 1
        n_dep = sum(1 for t in truth.values() if t)
        months = sum((d.index.max() - d.index.min()).days / 30.44 for d in dd.values() if len(d))
        res[name] = {"alerts_raised": len(ev), "false_crises": false,
                     "false_crises_per_station_month": round(false / max(months, 1e-9), 4),
                     "depletion_stations": n_dep, "depletion_stations_alerted": len(true_hits),
                     "depletion_recall": round(len(true_hits) / max(n_dep, 1), 3),
                     "detection_latency_days_median": float(np.median(lat)) if lat else None}
    lat_qc = []
    for sid, d in val_d.items():
        f = d.attrs.get("first_qc_depletion")
        if truth[sid] and f is not None:
            lat_qc.append((f - truth[sid][0]).total_seconds() / 86400)
    res["qc_true_depletion_confirmation_latency_days_median"] = round(float(np.median(lat_qc)), 2) if lat_qc else None
    res["data"] = {"synthetic": True, "stations": len(out), "seed": SEEDS["ablation"],
                   "fault_types": faults.HELDOUT_TYPES + ["spike", "gap"]}
    return res


# ------------------------------------------------------------------ 3. surge-day false alarms
def surge_false_alarms(quick: bool) -> dict:
    from backend.alerts.engine import AlertConfig
    from backend.qc.pipeline import analyze_frame
    from backend.qc.synth import generate

    rng = np.random.default_rng(SEEDS["surge"])
    g = generate(n_regions=2, stations_per_region=3, days=540 if not quick else 420, seed=SEEDS["surge"])
    parts = []
    for sid, s in g.groupby("station_id"):
        s = s.copy().reset_index(drop=True)
        mons = np.flatnonzero(s.timestamp.dt.month.isin([6, 7, 8, 9]).to_numpy())
        for i0 in rng.choice(mons, size=12, replace=False):      # storm surge: fast rise, fast recession
            rise = rng.uniform(0.5, 1.5)
            L = int(rng.integers(12, 40))
            prof = np.r_[np.linspace(0, 1, 3), np.exp(-np.arange(L) / (L / 3))]
            seg = s.index[i0:i0 + len(prof)]
            s.loc[seg, "water_level"] -= rise * prof[:len(seg)]
        parts.append(s)
    g = pd.concat(parts)
    out = analyze_frame(g.rename(columns={"water_level": "water_level_m"}))
    daily = {sid: _daily(a.ts, a.value_raw_m.to_numpy(), a.label.tolist(), a.provisional.tolist()) for sid, a in out.items()}
    res = {}
    for name, cfg in (("monsoon_aware", AlertConfig()),
                      ("naive_thresholds", AlertConfig(monsoon_decline_mult=1.0, surge_m_per_day=1e9))):
        ev = [e for e in _alerts_for(daily, cfg) if e["action"] == "raised"]
        surge_ev = [e for e in ev if pd.Timestamp(e["data_day"]).month in (6, 7, 8, 9, 10)]
        mon_months = sum(d.index.month.isin([6, 7, 8, 9, 10]).sum() / 30.44 for d in daily.values())
        res[name] = {"alerts_raised": len(ev), "monsoon_alerts": len(surge_ev),
                     "false_alarms_per_station_month_monsoon": round(len(surge_ev) / max(mon_months, 1e-9), 4)}
    res["data"] = {"synthetic": True, "stations": len(out), "surges_per_station": 12, "seed": SEEDS["surge"],
                   "note": "no faults, no depletion: every alert is a false alarm"}
    return res


# ------------------------------------------------------------------ 4. grounding
def grounding(quick: bool) -> dict:
    from backend.rag.engine import RAG, State
    rag = RAG()
    rng = np.random.default_rng(SEEDS["grounding"])
    cats = ["Safe", "Semi-critical", "Critical", "Over-exploited"]
    seasons = ["pre-monsoon", "monsoon", "post-monsoon"]
    sev = [None, "Watch", "Warning", "Critical"]
    n = 6 if quick else 12
    states = [State(district="Nagpur", stage_category=str(rng.choice(cats)), season=str(rng.choice(seasons)),
                    severity=sev[int(rng.integers(0, 4))], slope_30d_m_per_day=float(rng.choice([0.0, 0.02, 0.05])),
                    aquifer_type="deccan_basalt_weathered") for _ in range(n)]
    off_topic = ["which team won the football world cup", "recipe for chocolate cake",
                 "stock market prices today", "how to train a neural network"]
    lines = valid = rejected = 0
    status, lat = {}, []
    for s in states:
        a = rag.answer(s, llm_timeout=60)
        status[a.status] = status.get(a.status, 0) + 1
        lat.append(a.latency_ms)
        retrieved = {(x["doc_id"], p) for x in a.sources for p in range(x["page"], x["page_end"] + 1)}
        rejected += len(a.rejected)
        if a.status == "no_grounded_recommendation":
            continue
        for r in a.recommendations:
            lines += 1
            valid += bool(r["citations"]) and all(tuple(c) in retrieved for c in r["citations"])
    refusals = sum(rag.answer(query=q, use_llm=False).status == "no_grounded_recommendation" for q in off_topic)
    return {"answers": n, "status_counts": status, "recommendation_lines": lines,
            "lines_with_valid_citation": valid, "grounding_pct": round(100 * valid / max(lines, 1), 1),
            "llm_lines_rejected_by_verifier": rejected,
            "off_topic_refusal_rate": round(refusals / len(off_topic), 3),
            "rag_latency_ms_median": float(np.median(lat)), "seed": SEEDS["grounding"],
            "llm": __import__("backend.rag.engine", fromlist=["OLLAMA_MODEL"]).OLLAMA_MODEL}


# ------------------------------------------------------------------ 5. latency (network off)
def latency(quick: bool) -> dict:
    from backend.api.orchestrator import Orchestrator, Services
    from backend.qc import faults
    from eval.netguard import check_blocked, network_off

    runs, per_step = [], []
    with network_off():
        blocked = check_blocked()
        t = time.perf_counter()
        services = Services.load()
        load_s = time.perf_counter() - t
        for seed in SEEDS["latency"][: 3 if quick else 5]:
            ds = faults.make_dataset(seed, ["spike", "step", "gap", "noise_burst", "depletion_linear"], n_regions=2,
                                     stations_per_region=3, days=420, depletion_prob=1.0, regime="heldout")
            csv = ds.rename(columns={"water_level": "level_m", "station_id": "site"}) \
                [["site", "timestamp", "level_m", "lat", "lon", "rainfall_mm"]].to_csv(index=False).encode()
            with tempfile.TemporaryDirectory() as td:
                c = db.connect(Path(td) / "lat.db")
                db.init_db(c)
                services.rag_cache.clear()                      # honest: no cross-run answer reuse
                orch = Orchestrator(c, services)
                r = asyncio.run(orch.run_bytes(csv, f"unseen_{seed}.csv", lambda e: None, lang="mr"))
                c.close()
            runs.append(r["total_s"])
            per_step.append(r["timings_s"])
    steps = pd.DataFrame(per_step)
    return {"network_blocked": blocked, "runs": len(runs), "total_s": runs,
            "median_s": round(float(np.median(runs)), 2), "p95_s": round(float(np.percentile(runs, 95)), 2),
            "startup_preload_s": round(load_s, 2), "budget_s": 60,
            "per_step_median_s": steps.median().round(3).to_dict(), "per_step_p95_s": steps.quantile(0.95).round(3).to_dict(),
            "file": "6 stations × 420 days × 6-hourly (≈10k rows), held-out faults + regional depletion",
            "seeds": SEEDS["latency"][: len(runs)], "rag_generator": services.rag.warmup().get("llm") if services.rag else None}


# ------------------------------------------------------------------ main
def main(quick: bool = False, skip_forecast_train: bool = False) -> dict:
    t0 = time.time()
    summary = {"generated_at": pd.Timestamp.now(tz="UTC").isoformat(), "seeds": SEEDS, "quick": quick,
               "data_provenance": "ALL RESULTS ON SYNTHETIC DATA (backend/qc/synth.py + fault injector). "
                                  "No real DWLR series were available; policy corpus is real (cached PDFs).",
               "hardware": {"platform": platform.platform(), "processor": platform.processor(),
                            "python": sys.version.split()[0]}}
    try:
        summary["commit"] = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=config.ROOT,
                                                    text=True).strip()
    except Exception:  # noqa: BLE001
        summary["commit"] = None
    summary["hardware"]["cpu_count"] = os.cpu_count()

    print("[1/5] QC per-fault (held-out) ...", flush=True)
    from eval import eval_qc
    summary["qc_per_fault"] = eval_qc.main()["heldout_types_and_magnitudes"]
    print("[1/5] QC ablation ...", flush=True)
    summary["qc_ablation"] = qc_ablation(quick)
    print("[2/5] forecast ...", flush=True)
    if not skip_forecast_train:
        from backend.forecast.train import train
        train(quick=quick, data_seed=SEEDS["forecast_data"], seed=SEEDS["forecast_model"])
    summary["forecast"] = json.loads((OUT / "forecast_report.json").read_text())
    print("[3/5] surge-day false alarms ...", flush=True)
    summary["surge"] = surge_false_alarms(quick)
    print("[4/5] grounding ...", flush=True)
    summary["grounding"] = grounding(quick)
    print("[5/5] end-to-end latency (network off) ...", flush=True)
    summary["latency"] = latency(quick)
    summary["eval_seconds"] = round(time.time() - t0, 1)
    (OUT / "eval_summary.json").write_text(json.dumps(summary, indent=2, default=str))
    from eval.report import write_report
    write_report(summary)
    print(f"done in {summary['eval_seconds']} s → EVAL_REPORT.md")
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--skip-forecast-train", action="store_true")
    a = ap.parse_args()
    main(a.quick, a.skip_forecast_train)
