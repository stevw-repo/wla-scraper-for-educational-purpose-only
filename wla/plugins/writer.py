"""Build the Markdown/JSONL corpus for LLM/RAG use.

Layout::

    output/<publication-slug>.jsonl   # one JSON record per document, reading order
    output/corpus.jsonl               # every record, all publications

Records are rebuilt from the manifest (the source of truth), so compiling is
idempotent and safe to re-run after a resumed/partial crawl. Reading order comes
from the TOC depth-first ``order`` (Westlaw GUIDs carry no positional code).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .. import config
from ..core import urls
from ..core.models import Document
from .base import Plugin

_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Dropped from the *emitted* JSONL line — all recoverable from `breadcrumb`,
# `docguid`/`source_url`. `children`/`is_index` are resume-only manifest metadata.
# The manifest keeps the full record so `build` regenerates.
_REDUNDANT_FIELDS = frozenset({
    "id", "publication", "chapter", "heading", "hierarchy", "source_url",
    "children", "is_index",
})


def slug(text: str, max_len: int = 80) -> str:
    """Filesystem-safe, lowercased, hyphenated slug."""
    text = (text or "").replace("'", "").replace("’", "")
    s = _SLUG_RE.sub("-", text.lower()).strip("-")
    return s[:max_len].rstrip("-") or "untitled"


def _jurisdiction(publication: str | None) -> str:
    if config.JURISDICTION:
        return config.JURISDICTION
    pub = publication or ""
    for needle, juris in config.JURISDICTION_BY_PUBLICATION.items():
        if needle.lower() in pub.lower():
            return juris
    return config.JURISDICTION_DEFAULT


class Output(Plugin):
    def __init__(self, root: Path | None = None):
        self.root = root or config.OUTPUT_DIR

    def to_record(self, doc: Document, parsed: dict) -> dict:
        """Build the LLM-database record for one document. ``doc`` supplies the TOC
        walk's order/hierarchy/guid; ``parsed`` supplies the document's own
        publication/heading/body (authoritative where present)."""
        body = parsed.get("body_markdown", "") or ""
        footnotes = parsed.get("footnotes", {}) or {}
        publication = parsed.get("publication") or doc.publication
        chapter = parsed.get("chapter") or doc.chapter
        # prefer the TOC/contents-link heading (clean, number stripped) over the
        # doc's own `cite` (which repeats the number, e.g. "1.0. The …").
        heading = doc.heading or parsed.get("heading") or ""
        hierarchy = list(doc.hierarchy) or list(parsed.get("hierarchy") or [])
        last = f"{doc.number}. {heading}".strip() if doc.number else heading
        crumb = [publication, *hierarchy, last]
        return {
            "id": doc.guid,
            "publication": publication,
            "chapter": chapter,
            "section_number": doc.number,
            "heading": heading,
            "hierarchy": hierarchy,
            "breadcrumb": " › ".join(_dedup(x for x in crumb if x)),
            "body_markdown": body,
            "footnotes": footnotes,
            "paragraph_numbers": parsed.get("paragraph_numbers", []),
            "docguid": doc.guid,
            "infotype": parsed.get("infotype") or doc.infotype,
            "prev_guid": parsed.get("prev_guid"),
            "next_guid": parsed.get("next_guid"),
            "order": doc.ord,
            "source_url": doc.source_url or urls.build_document_url(doc.guid),
            "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "jurisdiction": _jurisdiction(publication),
            "word_count": len(body.split()),
            "footnote_count": len(footnotes),
        }

    def compile_jsonl(self, records: list[dict]) -> dict:
        """(Re)write a JSONL file per chapter (``output/<publication>/<chapter>.jsonl``)
        plus the combined ``output/corpus.jsonl``, each in reading order (``order``).

        Idempotent: rebuilt in full from the manifest each call, so it is safe to
        invoke incrementally (after each chapter) and on resume.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        groups: dict[tuple[str, str], list[dict]] = {}
        for r in records:
            if r.get("is_index"):
                continue  # pure contents-index node — not a content record
            key = (r.get("publication") or "Unknown", r.get("chapter") or "General")
            groups.setdefault(key, []).append(r)

        def order_key(r: dict):
            return (r.get("order") if r.get("order") is not None else 1 << 30,
                    r.get("heading") or "")

        # chapters laid out in reading order (by each chapter's earliest record)
        ordered_keys = sorted(groups, key=lambda k: (
            slug(k[0]), min(order_key(r) for r in groups[k])))

        corpus_path = self.root / "corpus.jsonl"
        total = 0
        pubs: set[str] = set()
        with corpus_path.open("w", encoding="utf-8") as corpus:
            for (publication, chapter) in ordered_keys:
                recs = sorted(groups[(publication, chapter)], key=order_key)
                pub_dir = self.root / slug(publication)
                pub_dir.mkdir(parents=True, exist_ok=True)
                with (pub_dir / f"{slug(chapter)}.jsonl").open(
                        "w", encoding="utf-8") as fh:
                    for r in recs:
                        slim = {k: v for k, v in r.items() if k not in _REDUNDANT_FIELDS}
                        line = json.dumps(slim, ensure_ascii=False)
                        fh.write(line + "\n")
                        corpus.write(line + "\n")
                        total += 1
                pubs.add(publication)
        return {"publications": len(pubs), "chapters": len(groups),
                "records": total, "corpus": str(corpus_path)}


def _dedup(items):
    seen, out = set(), []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out
