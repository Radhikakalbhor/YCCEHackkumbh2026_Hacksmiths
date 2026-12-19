"""§3.6 grounding: citation verifier, structured query, refusal below threshold, extractive fallback."""
import pytest

from backend.rag.engine import NO_ANSWER, Hit, State, build_query, verify
from backend.rag.index import INDEX_DIR


def _hits():
    c1 = {"doc_id": "planA", "title": "A", "page_start": 10, "page_end": 11, "section": "", "interventions": [],
          "severity": [], "text": "Construct percolation tanks and check dams to augment recharge in over-exploited "
                                  "watersheds of the basalt aquifer."}
    c2 = {"doc_id": "actB", "title": "B", "page_start": 4, "page_end": 4, "section": "", "interventions": [],
          "severity": [], "text": "No new well shall be sunk within 500 metres of a public drinking water source."}
    return [Hit(c1, 0.9, 1.0), Hit(c2, 0.8, 0.5)]


def test_verifier_accepts_only_supported_cited_lines():
    text = "\n".join([
        "- Construct percolation tanks and check dams to augment recharge [planA, p.11]",
        "- Prohibit new wells within 500 metres of public drinking water sources [actB, p.4]",
        "- Install solar pumps for every farmer",                                  # no citation
        "- Construct percolation tanks [planA, p.99]",                             # page not retrieved
        "- Desalinate seawater for irrigation in Nagpur [planA, p.10]",            # unsupported content
        "- Construct check dams [unknownDoc, p.1]",                                # doc not retrieved
    ])
    ok, bad = verify(text, _hits())
    assert [o["citations"] for o in ok] == [[["planA", 11]], [["actB", 4]]]
    reasons = " | ".join(b["reason"] for b in bad)
    assert "no citation" in reasons and "not among retrieved" in reasons and "unsupported" in reasons
    assert len(bad) == 4


def test_query_built_from_structured_state_only():
    q, want = build_query(State(district="Nagpur", stage_category="Over-exploited", stage_pct=110,
                                slope_30d_m_per_day=0.02, season="monsoon", severity="Critical"))
    assert "Nagpur" in q and "Over-exploited" in q and "recharge" in q
    assert "regulation" in want["interventions"] and "critical" in want["severity"]
    q2, _ = build_query(State(district="Nagpur", stage_category="Over-exploited", stage_pct=110,
                              slope_30d_m_per_day=0.02, season="monsoon", severity="Critical"))
    assert q == q2                                                                 # deterministic


@pytest.mark.skipif(not (INDEX_DIR / "index_meta.json").exists(), reason="run backend.rag.index first")
def test_refusal_and_extractive_fallback_on_real_index():
    from backend.rag.engine import RAG

    rag = RAG()
    off = rag.answer(query="recipe for chocolate cake with buttercream frosting", use_llm=False)
    assert off.status == "no_grounded_recommendation" and off.recommendations[0]["text"] == NO_ANSWER
    on = rag.answer(State(district="Nagpur", stage_category="Over-exploited", stage_pct=105,
                          slope_30d_m_per_day=0.03, season="pre-monsoon"), use_llm=False)
    assert on.status == "extractive" and on.recommendations
    retrieved = {(s["doc_id"], p) for s in on.sources for p in range(s["page"], s["page_end"] + 1)}
    for r in on.recommendations:
        assert r["citations"] and all(tuple(c) in retrieved for c in r["citations"])


@pytest.mark.skipif(not (INDEX_DIR / "index_meta.json").exists(), reason="run backend.rag.index first")
def test_verifier_drops_all_lines_refuses_below_extractive_threshold(monkeypatch):
    from backend.rag import engine
    from backend.rag.engine import RAG

    rag = RAG()
    monkeypatch.setattr(rag, "_ollama", lambda q, hits, t: "- Build a spaceport on the aquifer [nosuchdoc, p.1]")
    state = State(district="Nagpur", stage_category="Over-exploited", stage_pct=105, season="pre-monsoon")
    rag.extractive_threshold = 2.0            # confidence can never reach it → must refuse
    a = rag.answer(state)
    assert a.status == "no_grounded_recommendation" and a.rejected
    rag.extractive_threshold = 0.0            # strong retrieval → extractive with valid citations
    b = rag.answer(state)
    assert b.status == "extractive" and all(r["citations"] for r in b.recommendations)
    assert engine.RERANK_N <= 12


def test_add_policy_pdf_manual_registration_and_dedupe(tmp_path):
    import fitz
    from scripts.add_policy_pdf import register_manual_pdfs

    docs_dir = tmp_path / "policy_docs"
    manual_dir = docs_dir / "manual"
    manual_dir.mkdir(parents=True)

    # Create a real single-page PDF in manual/
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Artificial recharge and check dams for Deccan basalt aquifers.")
    pdf1 = manual_dir / "gec2015.pdf"
    doc.save(str(pdf1))
    doc.close()

    # Duplicate content under another filename -> must be SHA-256 deduplicated
    pdf_dup = manual_dir / "duplicate_copy.pdf"
    pdf_dup.write_bytes(pdf1.read_bytes())

    # Invalid file -> skipped
    bad = manual_dir / "not_a_pdf.pdf"
    bad.write_text("not a pdf", encoding="utf-8")

    res = register_manual_pdfs(manual_dir=manual_dir, docs_dir=docs_dir, rebuild_index=False)
    assert len(res["added"]) == 1 and res["added"][0]["doc_id"] == "gec2015"
    assert (docs_dir / "gec2015.pdf").exists()
    assert len(res["skipped"]) == 2
    assert (docs_dir / "manifest.json").exists() and (docs_dir / "SOURCES.md").exists()
