"""Embed chunks locally and build FAISS (dense) + BM25 (sparse) indexes (§3.6).

Embedder preference: multilingual-e5 (sentence-transformers, local cache). If the model cannot be loaded (offline
/ download failed), fall back to a local TF-IDF+SVD (LSA) embedder fit on the corpus — recorded in index meta.
    python -m backend.rag.index
"""
from __future__ import annotations

import json
import os
import pickle
import re
from pathlib import Path

import numpy as np

from backend import config
from backend.rag.chunking import Chunk, chunk_pdf

DOCS = config.ROOT / "data" / "policy_docs"
INDEX_DIR = config.ROOT / "data" / "processed" / "rag"
E5_MODEL = os.environ.get("NEERSETU_EMBED_MODEL", "intfloat/multilingual-e5-small")
_TOKEN_RE = re.compile(r"[\wऀ-ॿ]+", re.UNICODE)       # Latin + Devanagari


def tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text) if len(t) > 1]


class Embedder:
    """E5 with 'query: ' / 'passage: ' prefixes, or LSA fallback."""

    def __init__(self, kind: str, model=None):
        self.kind, self.model = kind, model

    @staticmethod
    def load_e5(name: str = E5_MODEL) -> "Embedder | None":
        try:
            from sentence_transformers import SentenceTransformer
            return Embedder("e5", SentenceTransformer(name, device="cpu"))
        except Exception as e:  # noqa: BLE001  single attempt; offline is expected
            print(f"[rag] e5 unavailable ({type(e).__name__}); using LSA fallback")
            return None

    @staticmethod
    def fit_lsa(texts: list[str], dim: int = 256, seed: int = 0) -> "Embedder":
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.pipeline import make_pipeline

        dim = max(2, min(dim, len(texts) - 1))
        pipe = make_pipeline(TfidfVectorizer(tokenizer=tokenize, token_pattern=None, sublinear_tf=True, min_df=1,
                                             ngram_range=(1, 2), max_features=60000),
                             TruncatedSVD(dim, random_state=seed)).fit(texts)
        return Embedder("lsa", pipe)

    def encode(self, texts: list[str], is_query: bool) -> np.ndarray:
        if self.kind == "e5":
            pre = "query: " if is_query else "passage: "
            v = self.model.encode([pre + t for t in texts], batch_size=32, normalize_embeddings=True,
                                  show_progress_bar=False)
            return np.asarray(v, dtype=np.float32)
        v = self.model.transform(texts).astype(np.float32)
        v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
        return v


def build(docs_dir: Path = DOCS, out_dir: Path = INDEX_DIR, use_e5: bool = True) -> dict:
    import faiss
    from rank_bm25 import BM25Okapi

    meta_by_file = {}
    srcs = Path(__file__).with_name("sources.json")
    for s in json.loads(srcs.read_text()):
        meta_by_file[f"{s['doc_id']}.pdf"] = s
    import hashlib

    chunks: list[Chunk] = []
    skipped = []
    seen_hash: dict[str, str] = {}
    # deterministic order with files newest-last, so an earlier-cached original keeps its identity over a copy
    for pdf in sorted(docs_dir.glob("*.pdf"), key=lambda p: (p.stat().st_mtime, p.name)):
        h = hashlib.sha256(pdf.read_bytes()).hexdigest()
        if h in seen_hash:                         # byte-identical duplicate (e.g. mis-named copy) → skip
            skipped.append(f"{pdf.name}: duplicate of {seen_hash[h]}")
            continue
        seen_hash[h] = pdf.name
        meta = meta_by_file.get(pdf.name, {"doc_id": pdf.stem, "title": pdf.stem, "region": "", "publisher": ""})
        try:
            chunks += chunk_pdf(pdf, meta)
        except Exception as e:  # noqa: BLE001
            skipped.append(f"{pdf.name}: {type(e).__name__}")
    if not chunks:
        raise RuntimeError(f"no chunks: put PDFs in {docs_dir} (python -m backend.rag.fetch)")
    texts = [c.text for c in chunks]
    emb = (Embedder.load_e5() if use_e5 else None) or Embedder.fit_lsa(texts)
    X = emb.encode(texts, is_query=False)
    index = faiss.IndexFlatIP(X.shape[1])
    index.add(X)
    out_dir.mkdir(parents=True, exist_ok=True)
    faiss.write_index(index, str(out_dir / "dense.faiss"))
    with open(out_dir / "chunks.jsonl", "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c.to_dict(), ensure_ascii=False) + "\n")
    with open(out_dir / "bm25.pkl", "wb") as f:
        pickle.dump(BM25Okapi([tokenize(t) for t in texts]), f)
    if emb.kind == "lsa":
        with open(out_dir / "lsa.pkl", "wb") as f:
            pickle.dump(emb.model, f)
    info = {"embedder": emb.kind, "model": E5_MODEL if emb.kind == "e5" else "tfidf+svd(256)", "n_chunks": len(chunks),
            "n_docs": len({c.doc_id for c in chunks}), "dim": int(X.shape[1]), "skipped": skipped,
            "tokens_median": int(np.median([c.n_tokens for c in chunks]))}
    (out_dir / "index_meta.json").write_text(json.dumps(info, indent=2))
    return info


if __name__ == "__main__":
    print(build())
