"""Register manually downloaded policy PDFs from data/policy_docs/manual/ into data/policy_docs/ (§3.6).

Usage:
    python -m scripts.add_policy_pdf [--title ...] [--publisher ...] [--region ...] [--url ...] [--no-index]

Any *.pdf dropped into data/policy_docs/manual/ is validated (%PDF header), SHA-256 deduplicated against
existing documents in data/policy_docs/, copied to data/policy_docs/<doc_id>.pdf, recorded in
data/policy_docs/manifest.json and SOURCES.md, and indexed via backend.rag.index.build() unless --no-index is set.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from backend import config
from backend.rag.fetch import DOCS, SOURCES, write_sources_md

MANUAL_DIR = DOCS / "manual"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def register_manual_pdfs(
    manual_dir: Path = MANUAL_DIR,
    docs_dir: Path = DOCS,
    title: str | None = None,
    publisher: str | None = None,
    region: str | None = None,
    url: str | None = None,
    rebuild_index: bool = True,
) -> dict:
    manual_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)

    manifest_path = docs_dir / "manifest.json"
    known_sources = {s["doc_id"]: s for s in json.loads(SOURCES.read_text(encoding="utf-8"))}
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.exists()
        else [{**s, "status": s.get("status", "not_fetched")} for s in known_sources.values()]
    )
    by_id = {m["doc_id"]: m for m in manifest}

    existing_hashes: dict[str, str] = {}
    for p in sorted(docs_dir.glob("*.pdf")):
        h = _sha256(p)
        existing_hashes[h] = p.name

    added, skipped = [], []
    for pdf in sorted(manual_dir.glob("*.pdf"), key=lambda p: (p.stem not in known_sources, p.name)):
        raw = pdf.read_bytes()
        if not raw[:5].startswith(b"%PDF"):
            skipped.append({"file": pdf.name, "reason": "not a valid %PDF header"})
            continue
        h = hashlib.sha256(raw).hexdigest()
        doc_id = pdf.stem
        target = docs_dir / f"{doc_id}.pdf"
        if h in existing_hashes and existing_hashes[h] != target.name:
            skipped.append({"file": pdf.name, "reason": f"duplicate SHA-256 of {existing_hashes[h]}"})
            continue
        shutil.copy2(pdf, target)
        existing_hashes[h] = target.name
        base = known_sources.get(doc_id, {})
        rec = {
            "doc_id": doc_id,
            "title": title or base.get("title") or doc_id.replace("_", " "),
            "publisher": publisher or base.get("publisher") or "manual",
            "region": region or base.get("region") or "India",
            "url": url or base.get("url") or "manual://local",
            "file": target.name,
            "status": "manual_added",
            "sha256": h,
            "bytes": len(raw),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
        by_id[doc_id] = rec
        added.append(rec)

    updated_manifest = list(by_id.values())
    manifest_path.write_text(json.dumps(updated_manifest, indent=2), encoding="utf-8")
    write_sources_md(updated_manifest, docs_dir=docs_dir)

    index_info = None
    if rebuild_index and added:
        from backend.rag.index import build
        index_info = build(docs_dir=docs_dir)
    return {"added": added, "skipped": skipped, "index": index_info}


def main() -> None:
    ap = argparse.ArgumentParser(description="Register manual policy PDFs and rebuild RAG index.")
    ap.add_argument("--manual-dir", type=Path, default=MANUAL_DIR)
    ap.add_argument("--title", default=None)
    ap.add_argument("--publisher", default=None)
    ap.add_argument("--region", default=None)
    ap.add_argument("--url", default=None)
    ap.add_argument("--no-index", action="store_true")
    args = ap.parse_args()
    res = register_manual_pdfs(
        manual_dir=args.manual_dir,
        title=args.title,
        publisher=args.publisher,
        region=args.region,
        url=args.url,
        rebuild_index=not args.no_index,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
