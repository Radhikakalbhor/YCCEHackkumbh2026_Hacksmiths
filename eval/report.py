"""Render EVAL_REPORT.md from eval/eval_summary.json (python -m eval.report)."""
from __future__ import annotations

import json

from backend import config

CLASSES = ["NORMAL", "SENSOR_SPIKE", "SENSOR_FLATLINE", "SENSOR_DRIFT", "GAP", "TRUE_DEPLETION"]


def _f(v, nd=3):
    return "—" if v is None else (f"{v:.{nd}f}" if isinstance(v, float) else str(v))


def write_report(s: dict) -> str:
    L = []
    a = L.append
    a("# NeerSetu evaluation report")
    a("")
    a(f"> **Data provenance:** {s['data_provenance']}")
    a(f"> Generated {s['generated_at']} · commit `{s.get('commit')}` · seeds {json.dumps(s['seeds'])}")
    a(f"> Hardware: {s['hardware']['platform']}, {s['hardware']['cpu_count']} CPUs, Python {s['hardware']['python']}. "
      "Reproduce: `.\\run.ps1 eval`.")
    a("")
    a("All numbers below are **synthetic** (simulated aquifers + injected faults). They measure the method, not "
      "field performance, and must not be quoted as real-world accuracy.")
    a("")
    # 1 QC
    q = s["qc_per_fault"]
    a("## 1. QC discriminator (held-out fault types and magnitudes) — synthetic")
    a("")
    a(f"Macro-F1 **{q['macro_f1']}** on {q['n']} confirmed decisions. Training used spike, flatline, linear drift, "
      "gap and linear depletion; evaluation uses *unseen* noise bursts, exponential drift, step offsets, jittered "
      "flatlines and accelerating depletion.")
    a("")
    a("| class | precision | recall | recall (detectable only¹) | support |")
    a("|---|---|---|---|---|")
    for c in CLASSES:
        v = q["per_class"].get(c, {})
        a(f"| {c} | {_f(v.get('precision'))} | {_f(v.get('recall'))} | {_f(q.get('recall_detectable', {}).get(c))} | "
          f"{int(v.get('support', 0))} |")
    a("")
    a("¹ sensor-fault readings whose injected offset is ≥ 0.1 m; below that a fault is indistinguishable from noise.")
    a("")
    a("Recall by injected fault type: " + ", ".join(f"{k} {v}" for k, v in q["recall_by_fault_type"].items()))
    a("")
    if "confusion" in q:
        a("### Held-out confusion matrix (rows = true, cols = predicted) — synthetic")
        a("")
        labs = q["confusion"]["labels"]
        a("| true \\\\ pred | " + " | ".join(labs) + " |")
        a("|---" * (len(labs) + 1) + "|")
        for lab, row in zip(labs, q["confusion"]["matrix"]):
            a(f"| {lab} | " + " | ".join(str(x) for x in row) + " |")
        a("")
    if "fault_to_depletion_audit" in q:
        fa = q["fault_to_depletion_audit"]
        a("### Fault-to-depletion confusion audit (SPIKE / FLATLINE / DRIFT / GAP predicted as TRUE_DEPLETION)")
        a("")
        a("| stage | faults as TRUE_DEPLETION | total faults | rate | SPIKE | FLATLINE | DRIFT | GAP |")
        a("|---|---:|---:|---:|---:|---:|---:|---:|")
        for label, key in (
            ("Before confirmation & gates (provisional model)", "before_confirmation_and_gates"),
            ("After confirmation window, before gates", "after_confirmation_before_gates"),
            ("After confirmation window + corroboration & physical gates", "after_confirmation_and_gates"),
        ):
            st = fa[key]
            bc = st["by_class"]
            a(f"| {label} | {st['faults_as_true_depletion']} | {st['total_faults']} | {st['rate'] * 100:.2f}% | "
              f"{bc['SENSOR_SPIKE']} | {bc['SENSOR_FLATLINE']} | {bc['SENSOR_DRIFT']} | {bc['GAP']} |")
        a("")
    ab = s["qc_ablation"]
    a("### QC ablation: raw pipeline vs QC-validated pipeline (same alert engine) — synthetic")
    a("")
    a("| pipeline | alerts raised | false crises | false crises / station-month | depletion recall | "
      "median detection latency (days) |")
    a("|---|---|---|---|---|---|")
    for k in ("raw_no_qc", "qc_validated"):
        v = ab[k]
        a(f"| {k} | {v['alerts_raised']} | {v['false_crises']} | {v['false_crises_per_station_month']} | "
          f"{v['depletion_recall']} ({v['depletion_stations_alerted']}/{v['depletion_stations']}) | "
          f"{_f(v['detection_latency_days_median'], 1)} |")
    a("")
    a(f"Median latency from depletion onset to the first *confirmed* TRUE_DEPLETION reading: "
      f"{_f(ab['qc_true_depletion_confirmation_latency_days_median'], 1)} days. Rule: a fault can never become "
      "TRUE_DEPLETION without neighbour or rainfall-deficit corroboration.")
    a("")
    # 2 forecast
    f = s["forecast"]
    a("## 2. Forecasts on the blind holdout (6 models × 3 horizons) — synthetic")
    a("")
    a(f"Split {f['split']['train_end'][:10]} | embargo {f['split']['embargo_days']} d | dev from "
      f"{f['split']['dev_start'][:10]} | blind test from {f['split']['test_start'][:10]}. Intervals: split-conformal "
      "90% calibrated on dev.")
    a("")
    a("| model | horizon | RMSE (m) | MAE (m) | NSE | KGE | skill vs persistence | 90% coverage |")
    a("|---|---|---|---|---|---|---|---|")
    for m, hs in f["metrics"].items():
        for h, v in hs.items():
            a(f"| {m} | {h} | {_f(v['rmse'])} | {_f(v['mae'])} | {_f(v['nse'])} | {_f(v['kge'])} | "
              f"{_f(v['skill_vs_persistence'])} | {_f(v['coverage_90'], 2)} |")
    a("")
    if "stage_proxy_metrics" in f:
        a("Stage-of-extraction **proxy** forecast (RMSE in percentage points, skill vs persistence): " + "; ".join(
            f"{m} " + ", ".join(f"{h} {v['rmse']:.1f}/{v['skill_vs_persistence']:.2f}" for h, v in hs.items())
            for m, hs in f["stage_proxy_metrics"].items()))
        a("")
    # 3 surge
    sg = s["surge"]
    a("## 3. Surge-day false alarms — synthetic")
    a("")
    a(f"{sg['data']['stations']} stations, {sg['data']['surges_per_station']} monsoon storm surges each, no faults and "
      "no depletion (every alert is false).")
    a("")
    a("| thresholds | alerts raised | monsoon alerts | false alarms / station-month (monsoon) |")
    a("|---|---|---|---|")
    for k in ("monsoon_aware", "naive_thresholds"):
        v = sg[k]
        a(f"| {k} | {v['alerts_raised']} | {v['monsoon_alerts']} | {v['false_alarms_per_station_month_monsoon']} |")
    a("")
    # 4 grounding
    g = s["grounding"]
    a("## 4. Grounding (real policy corpus, LLM " + str(g.get("llm")) + ")")
    a("")
    a(f"- {g['answers']} structured-state queries → statuses {g['status_counts']}")
    a(f"- **{g['grounding_pct']}%** of served recommendation lines carry a valid `[doc, page]` citation that points "
      f"to a retrieved page ({g['lines_with_valid_citation']}/{g['recommendation_lines']})")
    a(f"- LLM lines rejected by the citation/support verifier: {g['llm_lines_rejected_by_verifier']}")
    a(f"- off-topic refusal rate: {g['off_topic_refusal_rate']} · median RAG latency {g['rag_latency_ms_median']:.0f} ms")
    a("")
    # 5 latency
    lt = s["latency"]
    a("## 5. End-to-end latency, network OFF")
    a("")
    a(f"Non-loopback sockets blocked in-process (verified: {lt['network_blocked']}); local Ollama on loopback only, "
      f"cached embeddings, Bhashini unreachable → offline-English fallback. {lt['runs']} unseen files: {lt['file']}.")
    a("")
    a(f"**median {lt['median_s']} s · p95 {lt['p95_s']} s** (budget {lt['budget_s']} s); startup preload "
      f"{lt['startup_preload_s']} s (once).")
    a("")
    a("| step | median s | p95 s |")
    a("|---|---|---|")
    for k, v in lt["per_step_median_s"].items():
        a(f"| {k} | {v} | {lt['per_step_p95_s'][k]} |")
    a("")
    # limitations
    a("## Known limitations")
    a("")
    for x in limitations():
        a(f"- {x}")
    a("")
    text = "\n".join(L) + "\n"
    (config.ROOT / "EVAL_REPORT.md").write_text(text, encoding="utf-8")
    return text


def limitations() -> list[str]:
    import json as _j
    from backend.analytics.recharge import load_norms

    n = load_norms()
    man = config.ROOT / "data" / "policy_docs" / "manifest.json"
    failed =[m["doc_id"] for m in _j.loads(man.read_text()) if str(m.get("status", "")).startswith("FAILED")] \
        if man.exists() else []
    return [
        f"**Unverified norms**: `backend/analytics/norms.json` is_verified={bool(n.get('_verified'))}. The GEC-2015 "
        "report PDF is unavailable, so specific-yield and rainfall-infiltration values are placeholders; recharge "
        "and stage figures are shown as unverified in the UI and PDF briefs.",
        "**Stage of extraction is a proxy** (rolling 12-month level-decline/recharge ratio), not the GEC assessment.",
        "**No ET, temperature, soil or land-use data**: those feature slots and the map's soil layer are empty.",
        "**Rainfall response lag untested on real data** (synthetic recharge reacts the same day → lag 0).",
        "**Low 7-day forecast skill** vs persistence; stage-proxy forecasts are weak.",
        "**All metrics are synthetic**; no real DWLR series were evaluated.",
        f"**Policy documents that failed to download**: {', '.join(failed) or 'none'} (see data/policy_docs/SOURCES.md).",
        "**No TorchScript**: torch 2.16 lacks jit.trace; GRU exported as torch.export (.pt2) + ONNX.",
        "**Bhashini** is untested against the live API (no credentials here); templates cover mr/hi offline.",
    ]


if __name__ == "__main__":
    write_report(json.loads((config.ROOT / "eval" / "eval_summary.json").read_text()))
    print("EVAL_REPORT.md written")
