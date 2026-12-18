"""PyMuPDF parsing + section-aware chunking (§3.6): ~500-800 tokens with overlap, metadata per chunk."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

MIN_TOK, MAX_TOK, OVERLAP_TOK = 500, 800, 80
_HEADING_RE = re.compile(r"^((\d+(\.\d+){0,3})\.?\s+[A-Z][^\n]{2,90}|[A-Z][A-Z0-9 ,&()/\-:]{6,90}|(CHAPTER|Chapter|SECTION|Section|ANNEX\w*|Annex\w*)\b.{0,80})$")

INTERVENTIONS = {
    "recharge_structures": ["recharge", "check dam", "percolation tank", "recharge shaft", "nala bund", "farm pond",
                            "rainwater harvesting", "desilting", "injection well"],
    "demand_management": ["micro irrigation", "micro-irrigation", "drip", "sprinkler", "crop diversification",
                          "cropping pattern", "water budget", "demand side", "water use efficiency"],
    "regulation": ["notified area", "permit", "registration", "regulat", "prohibit", "noc", "no objection",
                   "authority", "penalt", "section "],
    "drinking_water_protection": ["drinking water", "public water source", "protection zone", "500 m", "tanker"],
    "drought_response": ["drought", "scarcity", "contingency", "relief", "declaration"],
    "monitoring": ["monitoring", "piezometer", "dwlr", "observation well", "water level data", "telemetry"],
    "community_participation": ["gram panchayat", "water user", "community", "village", "awareness", "participatory"],
}
SEVERITY = {
    "critical": ["over-exploited", "over exploited", "critical", "severe", "emergency", "acute"],
    "elevated": ["semi-critical", "semi critical", "moderate", "declining", "decline", "deficit"],
    "normal": ["safe", "normal"],
}


def ntokens(text: str) -> int:
    """Approximate subword tokens (multilingual tokenizers average ~1.3 tokens / word)."""
    return int(len(text.split()) * 1.3) + 1


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    title: str
    page_start: int
    page_end: int
    section: str
    text: str
    region: str = ""
    publisher: str = ""
    interventions: list[str] = field(default_factory=list)
    severity: list[str] = field(default_factory=list)
    n_tokens: int = 0

    def to_dict(self):
        return asdict(self)


def _tags(text: str, vocab: dict) -> list[str]:
    t = text.lower()
    return [k for k, kws in vocab.items() if any(w in t for w in kws)]


def parse_pdf(path: Path) -> list[dict]:
    """Return text blocks with page numbers (1-based) and a heading flag (font-size / pattern based)."""
    import pymupdf

    blocks = []
    with pymupdf.open(path) as doc:
        sizes = []
        pages = []
        for pno, page in enumerate(doc, start=1):
            d = page.get_text("dict")
            for b in d["blocks"]:
                if b.get("type") != 0:
                    continue
                spans = [s for l in b["lines"] for s in l["spans"] if s["text"].strip()]
                if not spans:
                    continue
                text = " ".join(" ".join(s["text"] for s in l["spans"]).strip() for l in b["lines"]).strip()
                size = max(s["size"] for s in spans)
                bold = any("bold" in s.get("font", "").lower() for s in spans)
                sizes.append(size)
                pages.append((pno, text, size, bold))
        body = sorted(sizes)[len(sizes) // 2] if sizes else 10
        # running headers/footers: identical short text (digits normalised) on >= 20% of pages
        n_pages = max(1, len({p[0] for p in pages}))
        norm = lambda t: re.sub(r"\d+", "#", re.sub(r"\s+", " ", t).strip().lower())  # noqa: E731
        seen: dict[str, set] = {}
        for pno, text, _, _ in pages:
            if len(text) < 160:
                seen.setdefault(norm(text), set()).add(pno)
        running = {k for k, v in seen.items() if n_pages >= 5 and len(v) >= max(3, 0.2 * n_pages)}
        for pno, text, size, bold in pages:
            text = re.sub(r"\s+", " ", text)
            if re.fullmatch(r"(page\s*)?\d{1,4}", text.strip().lower()) or norm(text) in running:
                continue                                                    # page numbers, running headers
            short = len(text) < 120
            heading = short and (size >= body * 1.15 or (bold and _HEADING_RE.match(text) is not None)
                                 or _HEADING_RE.match(text) is not None and size >= body)
            blocks.append({"page": pno, "text": text, "heading": bool(heading)})
    return blocks


def chunk_blocks(blocks: list[dict], meta: dict) -> list[Chunk]:
    chunks: list[Chunk] = []
    cur: list[dict] = []
    section = meta.get("title", "")

    def flush(keep_overlap=True):
        nonlocal cur
        if not cur:
            return
        text = " ".join(b["text"] for b in cur).strip()
        if ntokens(text) >= 40:
            chunks.append(Chunk(
                chunk_id=f"{meta['doc_id']}#{len(chunks)}", doc_id=meta["doc_id"], title=meta.get("title", ""),
                page_start=cur[0]["page"], page_end=cur[-1]["page"], section=cur[0].get("section", section),
                text=text, region=meta.get("region", ""), publisher=meta.get("publisher", ""),
                interventions=_tags(text, INTERVENTIONS), severity=_tags(text, SEVERITY), n_tokens=ntokens(text)))
        if keep_overlap:
            tail, tok = [], 0
            for b in reversed(cur):
                tail.insert(0, b)
                tok += ntokens(b["text"])
                if tok >= OVERLAP_TOK:
                    break
            cur = tail if tok < MIN_TOK else []
        else:
            cur = []

    for b in blocks:
        if b["heading"]:
            section = b["text"][:120]
            if sum(ntokens(x["text"]) for x in cur) >= MIN_TOK:      # section boundary → close chunk (no overlap)
                flush(keep_overlap=False)
        # split very long blocks into sentence groups so no chunk exceeds MAX_TOK
        pieces = [b["text"]] if ntokens(b["text"]) <= MAX_TOK // 2 else \
            _split_sentences(b["text"], MAX_TOK // 2)
        for p in pieces:
            cur.append({"page": b["page"], "text": p, "section": section})
            if sum(ntokens(x["text"]) for x in cur) >= MAX_TOK:
                flush()
    flush(keep_overlap=False)
    return chunks


def _split_sentences(text: str, max_tok: int) -> list[str]:
    sents = re.split(r"(?<=[.;:])\s+", text)
    out, buf = [], ""
    for s in sents:
        if buf and ntokens(buf + " " + s) > max_tok:
            out.append(buf)
            buf = s
        else:
            buf = (buf + " " + s).strip()
        while ntokens(buf) > max_tok:                       # pathological run-on text
            words = buf.split()
            k = int(max_tok / 1.3)
            out.append(" ".join(words[:k]))
            buf = " ".join(words[k:])
    if buf:
        out.append(buf)
    return out


def chunk_pdf(path: Path, meta: dict) -> list[Chunk]:
    return chunk_blocks(parse_pdf(path), meta)
