"""Fetch one document's JSON from the API, retrying transient misses with backoff
and stitching multi-chunk bodies."""

from __future__ import annotations

import json
import time

from .. import config
from ..core import urls
from ..core.exceptions import BlockedError, ContentNotFound, NotFound, SessionExpired
from ..core.models import Document
from .base import Plugin


class ContentFetcher(Plugin):
    def fetch(self, doc: Document) -> dict:
        """GET /api/v1/documents/{guid}; returns the raw doc dict (metadata/fulltext
        still JSON-strings — the parser un-stringifies). Stitches chunks>1."""
        data = self._get_with_retry(
            urls.build_doc_api_url(doc.guid),
            referer=urls.build_document_url(doc.guid),
        )
        try:
            chunks = int(data.get("chunks") or 1)
        except (TypeError, ValueError):
            chunks = 1
        if chunks > 1:
            data = self._merge_chunks(doc.guid, data, chunks)
        return data

    def _get_with_retry(self, url: str, *, referer: str | None = None) -> dict:
        last: Exception | None = None
        for attempt in range(config.MAX_RETRIES):
            try:
                return self.session.request_json(url, referer=referer)
            except (SessionExpired, BlockedError, NotFound):
                raise  # auth/block/404 are definitive — never retried here
            except Exception as exc:  # timeouts, transient HTTP, non-JSON
                last = exc
                time.sleep(config.RETRY_BACKOFF_BASE * (2 ** attempt))
        raise last if last else ContentNotFound(url)

    def _merge_chunks(self, guid: str, first: dict, chunks: int) -> dict:
        """Fetch chunks 2..N via ?startChunk=i&endChunk=i and concatenate the body
        (and footnotes), keeping chunk 1's metadata/relatedInfo/header.

        NOTE: unverified against a real chunks>1 document — the chunk-param shape
        on /documents is assumed from the SPA. Validate on a multi-chunk doc.
        """
        merged = dict(first)
        try:
            ft = json.loads(first["fulltext"]) if isinstance(first.get("fulltext"), str) \
                else (first.get("fulltext") or {})
        except (ValueError, TypeError):
            return merged  # can't parse — return chunk 1 as-is
        bodies = [ft.get("body", "")]
        notes = [ft["footnotes"]] if ft.get("footnotes") else []
        for i in range(2, chunks + 1):
            try:
                d = self._get_with_retry(
                    urls.build_doc_api_url(guid, start_chunk=i, end_chunk=i),
                    referer=urls.build_document_url(guid),
                )
                cft = json.loads(d["fulltext"]) if isinstance(d.get("fulltext"), str) \
                    else (d.get("fulltext") or {})
            except Exception:
                break  # partial is better than nothing; stop stitching on error
            bodies.append(cft.get("body", ""))
            if cft.get("footnotes"):
                notes.append(cft["footnotes"])
        ft["body"] = "\n".join(b for b in bodies if b)
        if notes:
            ft["footnotes"] = "\n".join(notes)
        merged["fulltext"] = json.dumps(ft, ensure_ascii=False)
        return merged
