"""One-line RAG smoke: structured state → cited answer; off-topic → refusal; LLM path or extractive fallback."""
import sys


def main() -> int:
    try:
        from backend.rag.engine import RAG, State
        from backend.rag.index import INDEX_DIR

        if not (INDEX_DIR / "index_meta.json").exists():
            print("RAG SMOKE FAIL no index: run `run.ps1 rag-fetch` then `run.ps1 rag-index`")
            return 1
        rag = RAG()
        a = rag.answer(State(district="Nagpur", aquifer_type="deccan_basalt_weathered", stage_category="Over-exploited",
                             stage_pct=104, slope_30d_m_per_day=0.03, forecast_6m_change_m=1.2, season="pre-monsoon",
                             severity="Warning"), llm_timeout=20)
        off = rag.answer(query="which team won the football world cup", use_llm=False)
        cited = all(r["citations"] for r in a.recommendations)
        ok = a.status in ("grounded", "extractive") and cited and off.status == "no_grounded_recommendation"
        print(f"RAG SMOKE {'PASS' if ok else 'FAIL'} status={a.status} recs={len(a.recommendations)} "
              f"conf={a.confidence:.2f} refusal={off.status} gen='{a.generator}' chunks={rag.meta['n_chunks']} "
              f"embedder={rag.meta['embedder']} latency={a.latency_ms:.0f}ms")
        return 0 if ok else 1
    except Exception as e:  # noqa: BLE001
        print(f"RAG SMOKE FAIL {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
