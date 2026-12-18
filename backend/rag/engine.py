"""Grounded RAG (§3.6): structured-state query → hybrid retrieval (FAISS + BM25, RRF) → rerank → LLM composes ONLY
from retrieved chunks → [doc, page] citation verifier → threshold refusal → extractive fallback."""
from __future__ import annotations

import json
import os
import pickle
import re
import time
from dataclasses import asdict, dataclass, field

import numpy as np

from backend.rag.index import INDEX_DIR, Embedder, tokenize

NO_ANSWER = "No grounded recommendation found."
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
_LLM_DOWN_UNTIL = 0.0      # skip the LLM for 60 s after a connection failure (fast extractive fallback)
# Ollama structured output: decoding is constrained to this schema (Ollama >= 0.5)
_REC_SCHEMA = {"type": "object", "required": ["recommendations"], "properties": {"recommendations": {
    "type": "array", "maxItems": 5, "items": {"type": "object", "required": ["source", "recommendation"],
                                             "properties": {"source": {"type": "string", "pattern": "^S[0-9]+$"},
                                                            "recommendation": {"type": "string"}}}}}}
OLLAMA_MODEL = os.environ.get("NEERSETU_LLM", "qwen2.5:3b")
RERANKER = os.environ.get("NEERSETU_RERANKER", "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1")
RERANK_N = int(os.environ.get("NEERSETU_RERANK_N", 12))
LLM_KEEP_ALIVE = os.environ.get("NEERSETU_LLM_KEEP_ALIVE", "60m")      # keep weights + KV warm between alerts
CITE_RE = re.compile(r"\[([A-Za-z0-9_\-]+),\s*p\.?\s*(\d+)(?:\s*-\s*(\d+))?\]")


# ------------------------------------------------------------------ structured query
@dataclass
class State:
    """DWLR-derived state. Every field optional; the query is built only from what is known."""
    block: str | None = None
    district: str | None = None
    state: str | None = "Maharashtra"
    aquifer_type: str | None = None              # e.g. 'deccan_basalt_weathered'
    stage_pct: float | None = None
    stage_category: str | None = None            # Safe / Semi-critical / Critical / Over-exploited
    slope_30d_m_per_day: float | None = None     # + = deepening
    trend_m_per_year: float | None = None
    forecast_6m_change_m: float | None = None    # + = deeper in 6 months
    season: str | None = None                    # pre-monsoon / monsoon / post-monsoon
    severity: str | None = None                  # Watch / Warning / Critical
    risk_level: str | None = None
    # weather fields (proxy indicators from precomputed weather tables; never official drought assessments)
    rain_deficit_pct: float | None = None        # inter-survey interval rainfall vs 1991-2020 normal, %
    dry_spell_days: int | None = None
    heat_days_7d: int | None = None
    weather_stress: str | None = None            # elevated / watch / neutral / improving


def build_query(s: State) -> tuple[str, dict]:
    """Deterministic query text + metadata filters from structured state (not free text)."""
    parts, want = [], {"interventions": set(), "severity": set(), "region": set()}
    where = ", ".join(x for x in (s.block and f"{s.block} block", s.district and f"{s.district} district", s.state) if x)
    if where:
        parts.append(f"groundwater management in {where}")
        want["region"] |= {x for x in (s.district, s.state) if x}
    if s.aquifer_type:
        parts.append(f"{s.aquifer_type.replace('_', ' ')} aquifer")
    if s.stage_category or s.stage_pct is not None:
        cat = s.stage_category or ""
        parts.append(f"stage of groundwater extraction {cat} {'' if s.stage_pct is None else f'{s.stage_pct:.0f}%'}".strip())
        if cat in ("Over-exploited", "Critical"):
            parts.append("regulation of groundwater extraction in notified over-exploited areas, demand side management")
            want["interventions"] |= {"regulation", "demand_management"}
            want["severity"].add("critical")
        elif cat == "Semi-critical":
            parts.append("artificial recharge and water use efficiency measures")
            want["interventions"] |= {"recharge_structures", "demand_management"}
            want["severity"].add("elevated")
    declining = any(v is not None and v > 0 for v in (s.slope_30d_m_per_day, s.trend_m_per_year, s.forecast_6m_change_m))
    if declining:
        parts.append("declining groundwater levels, interventions to arrest water level decline")
        want["interventions"].add("recharge_structures")
    if s.forecast_6m_change_m is not None and s.forecast_6m_change_m > 1:
        parts.append("drinking water source protection and drought contingency")
        want["interventions"] |= {"drinking_water_protection", "drought_response"}
    if s.season:
        parts.append({"pre-monsoon": "summer scarcity, drinking water supply, crop water demand",
                      "monsoon": "rainwater harvesting and artificial recharge structures during monsoon",
                      "post-monsoon": "rabi season irrigation planning and water budgeting"}.get(s.season, s.season))
    if s.severity:
        parts.append(f"{s.severity.lower()} groundwater alert response actions")
        if s.severity.lower() == "critical":
            want["severity"].add("critical")
            want["interventions"].add("drought_response")
    if s.rain_deficit_pct is not None and s.rain_deficit_pct <= -20:
        parts.append("rainfall deficit, drought contingency planning and drinking water source protection")
        want["interventions"] |= {"drought_response", "drinking_water_protection"}
    if s.dry_spell_days is not None and s.dry_spell_days >= 15:
        parts.append("prolonged dry spell, protective irrigation and water conservation")
        want["interventions"].add("demand_management")
    if s.heat_days_7d is not None and s.heat_days_7d >= 3:
        parts.append("heat stress, summer drinking water demand and evaporation losses")
    if s.weather_stress == "elevated":
        want["severity"].add("elevated")
        want["interventions"] |= {"recharge_structures", "demand_management"}
    if s.risk_level in ("High", "Critical"):
        want["severity"].add("critical")
    return ". ".join(parts) + ".", {k: sorted(v) for k, v in want.items()}


# ------------------------------------------------------------------ retrieval
@dataclass
class Hit:
    chunk: dict
    dense: float
    bm25: float
    score: float = 0.0

    @property
    def cite(self) -> str:
        c = self.chunk
        return f"[{c['doc_id']}, p.{c['page_start']}]"


@dataclass
class Answer:
    status: str                              # grounded | extractive | no_grounded_recommendation
    recommendations: list[dict] = field(default_factory=list)   # {text, citations:[(doc,page)]}
    query: str = ""
    confidence: float = 0.0
    sources: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    latency_ms: float = 0.0
    generator: str = ""

    def to_dict(self):
        return asdict(self)


class RAG:
    def __init__(self, index_dir=INDEX_DIR, use_reranker: bool = True):
        import faiss

        self.meta = json.loads((index_dir / "index_meta.json").read_text())
        self.chunks = [json.loads(l) for l in open(index_dir / "chunks.jsonl", encoding="utf-8")]
        self.faiss = faiss.read_index(str(index_dir / "dense.faiss"))
        with open(index_dir / "bm25.pkl", "rb") as f:
            self.bm25 = pickle.load(f)
        if self.meta["embedder"] == "e5":
            self.emb = Embedder.load_e5(self.meta["model"])
        else:
            with open(index_dir / "lsa.pkl", "rb") as f:
                self.emb = Embedder("lsa", pickle.load(f))
        self.reranker = None
        if use_reranker:
            try:
                from sentence_transformers import CrossEncoder
                self.reranker = CrossEncoder(RERANKER, device="cpu", max_length=256)
            except Exception:  # noqa: BLE001
                self.reranker = None
        # confidence thresholds (calibrated per scorer; overridable)
        self.threshold = float(os.environ.get("NEERSETU_RAG_THRESHOLD",
                                              0.8 if self.reranker else (0.80 if self.meta["embedder"] == "e5" else 0.25)))
        # stricter bar for serving raw extracts after the verifier rejected every LLM line
        self.extractive_threshold = float(os.environ.get("NEERSETU_RAG_EXTRACTIVE_THRESHOLD",
                                                         0.95 if self.reranker else self.threshold + 0.05))

    def retrieve(self, query: str, want: dict | None = None, k: int = 6, pool: int = 20) -> list[Hit]:
        qv = self.emb.encode([query], is_query=True)
        D, I = self.faiss.search(qv, pool)
        dense = {int(i): float(d) for i, d in zip(I[0], D[0]) if i >= 0}
        bm = self.bm25.get_scores(tokenize(query))
        bm_top = np.argsort(-bm)[:pool]
        # reciprocal-rank fusion of the two candidate lists
        rrf: dict[int, float] = {}
        for rank, i in enumerate(sorted(dense, key=dense.get, reverse=True)):
            rrf[i] = rrf.get(i, 0) + 1 / (60 + rank)
        for rank, i in enumerate(bm_top):
            rrf[int(i)] = rrf.get(int(i), 0) + 1 / (60 + rank)
        cand = sorted(rrf, key=rrf.get, reverse=True)[:pool]
        cvec = None
        missing = [i for i in cand if i not in dense]
        if missing:   # dense score for BM25-only candidates
            cvec = self.emb.encode([self.chunks[i]["text"] for i in missing], is_query=False) @ qv[0]
            dense.update({i: float(s) for i, s in zip(missing, cvec)})
        bmax = float(bm.max()) or 1.0
        hits = [Hit(self.chunks[i], dense[i], float(bm[i]) / bmax) for i in cand]
        want = want or {}
        if self.reranker is not None:
            # latency budget (<1.5 s on CPU): cross-encode only the top RERANK_N fused candidates (hits are in RRF
            # order), inputs truncated to 256 tokens
            head, tail = hits[:RERANK_N], hits[RERANK_N:]
            logits = self.reranker.predict([(query, h.chunk["text"][:1000]) for h in head], show_progress_bar=False,
                                           batch_size=RERANK_N)
            for h, z in zip(head, np.atleast_1d(logits)):
                h.score = float(1 / (1 + np.exp(-z)))
            for h in tail:
                h.score = 0.0
            hits = head + tail
        else:
            for h in hits:
                h.score = h.dense
        for h in hits:     # transparent metadata boost (does not affect the refusal confidence)
            m = len(set(want.get("interventions", [])) & set(h.chunk["interventions"])) * 0.01 + \
                len(set(want.get("severity", [])) & set(h.chunk["severity"])) * 0.005 + \
                (0.01 if h.chunk.get("region") in want.get("region", []) else 0)
            h.chunk = {**h.chunk, "_boost": m}
        hits.sort(key=lambda h: h.score + h.chunk["_boost"], reverse=True)
        return hits[:k]

    # -------------------------------------------------------------- generation
    def _ollama(self, query: str, hits: list[Hit], timeout: float) -> str:
        import requests

        # Sources are labelled S1..Sk; the model returns JSON {source, recommendation}. Citations are attached in
        # code from the source label, so small models cannot invent or mangle [doc, page] tags. The verifier then
        # still checks that each recommendation is supported by the cited text.
        ctx = "\n\n".join(f"[S{i + 1}]\n{h.chunk['text'][:2500]}" for i, h in enumerate(hits))
        prompt = (
            "You are a groundwater policy assistant. Use ONLY the numbered sources; no outside knowledge.\n\n"
            f"SOURCES:\n{ctx}\n\nSITUATION: {query}\n\n"
            "TASK: give 2-5 recommendations for this situation. Each item has 'source' (the label of the ONE source "
            "it comes from, e.g. \"S2\") and 'recommendation' (one actionable sentence restating what that source "
            "says, using its own wording where possible). If no source supports a recommendation, return an empty "
            "list.")
        global _LLM_DOWN_UNTIL
        if time.monotonic() < _LLM_DOWN_UNTIL:
            raise ConnectionError("llm marked down")
        try:
            requests.get(f"{OLLAMA_URL}/api/tags", timeout=(1.0, 2.0)).raise_for_status()
        except Exception:
            _LLM_DOWN_UNTIL = time.monotonic() + 60
            raise
        r = requests.post(f"{OLLAMA_URL}/api/generate", timeout=(1.0, timeout),
                          json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False, "format": _REC_SCHEMA,
                                "keep_alive": LLM_KEEP_ALIVE,
                                "options": {"temperature": 0.1, "num_predict": 500}})
        r.raise_for_status()
        raw = r.json()["response"]
        try:
            items = json.loads(raw).get("recommendations", [])
        except (json.JSONDecodeError, AttributeError):
            return raw                                     # free text → verifier decides (usually rejects)
        if not items:
            return NO_ANSWER
        lines = []
        for it in items:
            if not isinstance(it, dict):
                continue
            m = re.fullmatch(r"\s*S?(\d+)\s*", str(it.get("source", "")))
            text = str(it.get("recommendation", "")).strip()
            if m and 1 <= int(m.group(1)) <= len(hits) and text:
                lines.append(f"- {text} {hits[int(m.group(1)) - 1].cite}")
            elif text:
                lines.append(f"- {text}")                  # no valid source → verifier rejects it
        return "\n".join(lines)

    def warmup(self) -> dict:
        """Load LLM weights into memory (keep_alive) and run the embedder/reranker once, so the first alert
        doesn't pay cold-start cost. Safe to call when Ollama is down."""
        import requests

        out = {"llm": False}
        t0 = time.perf_counter()
        self.retrieve("groundwater recharge", k=1)
        out["retrieval_warm_s"] = round(time.perf_counter() - t0, 2)
        try:
            t1 = time.perf_counter()
            requests.post(f"{OLLAMA_URL}/api/generate", timeout=(1.0, 120),
                          json={"model": OLLAMA_MODEL, "prompt": "OK", "stream": False, "keep_alive": LLM_KEEP_ALIVE,
                                "options": {"num_predict": 1}}).raise_for_status()
            out["llm"], out["llm_warm_s"] = True, round(time.perf_counter() - t1, 2)
        except Exception as e:  # noqa: BLE001
            out["llm_error"] = type(e).__name__
        return out

    def extractive(self, query: str, hits: list[Hit], n: int = 3) -> list[dict]:
        q = set(tokenize(query))
        out = []
        for h in hits[:n]:
            sents = [s.strip() for s in re.split(r"(?<=[.;])\s+", h.chunk["text"])
                     if 60 < len(s) < 500 and len(s.split()) >= 10]
            if not sents:
                continue
            best = max(sents, key=lambda s: len(q & set(tokenize(s))) / (1 + len(set(tokenize(s))) ** 0.5))
            out.append({"text": f"{best} {h.cite}", "citations": [[h.chunk["doc_id"], h.chunk["page_start"]]]})
        return out

    def answer(self, state: State | None = None, query: str | None = None, k: int = 6, use_llm: bool = True,
               llm_timeout: float = 25.0) -> Answer:
        t0 = time.perf_counter()
        want = {}
        if state is not None:
            query, want = build_query(state)
        hits = self.retrieve(query, want, k=k)
        conf = hits[0].score if hits else 0.0
        ans = Answer(status="", query=query, confidence=round(conf, 4),
                     sources=[{"doc_id": h.chunk["doc_id"], "title": h.chunk["title"], "page": h.chunk["page_start"],
                               "page_end": h.chunk["page_end"], "section": h.chunk["section"],
                               "score": round(h.score, 4)} for h in hits])
        if conf < self.threshold:
            ans.status, ans.recommendations = "no_grounded_recommendation", [{"text": NO_ANSWER, "citations": []}]
        else:
            recs, rejected, gen = [], [], "extractive"
            if use_llm:
                try:
                    raw = self._ollama(query, hits, llm_timeout)
                    gen = f"ollama:{OLLAMA_MODEL}"
                    if NO_ANSWER.lower().rstrip(".") in raw.lower():
                        recs = []
                    else:
                        recs, rejected = verify(raw, hits)
                except Exception as e:  # noqa: BLE001  slow / down → extractive
                    gen = f"extractive (llm unavailable: {type(e).__name__})"
            if not recs:
                if gen.startswith("ollama") and conf < self.extractive_threshold:
                    # the LLM ran but nothing survived verification and retrieval is not strong enough to trust
                    # raw extracts → refuse rather than guess
                    recs, gen = [], gen + " → verifier dropped all lines; below extractive threshold"
                else:
                    recs = self.extractive(query, hits)
                    if gen.startswith("ollama"):
                        gen += " → extractive (no verified lines)"
            ans.recommendations, ans.rejected, ans.generator = recs, rejected, gen
            ans.status = "grounded" if gen.startswith("ollama") and "extractive" not in gen else "extractive"
            if not recs:
                ans.status, ans.recommendations = "no_grounded_recommendation", [{"text": NO_ANSWER, "citations": []}]
        ans.latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        return ans


# ------------------------------------------------------------------ verifier
def verify(text: str, hits: list[Hit], min_overlap: float = 0.35) -> tuple[list[dict], list[dict]]:
    """Keep a recommendation only if (1) it carries >=1 [doc, page] citation, (2) every citation points to a
    retrieved chunk's page range, and (3) its content words are supported by the cited chunk text."""
    by_doc: dict[str, list[dict]] = {}
    for h in hits:
        by_doc.setdefault(h.chunk["doc_id"], []).append(h.chunk)
    ok, bad = [], []
    for line in text.splitlines():
        line = line.strip().lstrip("-*• ").strip()
        if len(line) < 15:
            continue
        cites = [(m.group(1), int(m.group(2))) for m in CITE_RE.finditer(line)]
        body = CITE_RE.sub("", line).strip()
        if not cites:
            bad.append({"text": line, "reason": "no citation"})
            continue
        support, reason = [], ""
        for doc, page in cites:
            src = [c for c in by_doc.get(doc, []) if c["page_start"] <= page <= c["page_end"]]
            if not src:
                reason = f"citation [{doc}, p.{page}] not among retrieved sources"
                break
            support.append(" ".join(c["text"] for c in src))
        if reason:
            bad.append({"text": line, "reason": reason})
            continue
        words = {w for w in tokenize(body) if len(w) > 3}
        cov = len(words & set(tokenize(" ".join(support)))) / max(1, len(words))
        if cov < min_overlap:
            bad.append({"text": line, "reason": f"unsupported by cited text (overlap {cov:.2f})"})
            continue
        ok.append({"text": line, "citations": [[d, p] for d, p in cites]})
    return ok, bad
