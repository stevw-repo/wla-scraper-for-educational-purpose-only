"""Build and parse Westlaw Asia URLs.

A TOC node is addressed by a ``tocguid`` (SPA route ``/search?tocguid={guid}`` →
API ``GET /api/v1/toc/{guid}``). A document/leaf is addressed by its guid (SPA
route ``/document/{guid}`` → API ``GET /api/v1/documents/{guid}``). GUIDs are
``I`` + 32 uppercase hex and are opaque — always harvested, never synthesised.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from .. import config

_GUID = re.compile(config.GUID_RE)


def extract_guid(s: str) -> str | None:
    """First ``I``+32hex GUID found in any string (URL, href, or a bare guid)."""
    m = _GUID.search(s or "")
    return m.group(0) if m else None


# --- SPA routes (for the browser address bar / referers) --------------------

def build_toc_search_url(guid: str) -> str:
    return f"{config.ROUTE_TOC_SEARCH}?tocguid={guid}"


def build_document_url(guid: str) -> str:
    return f"{config.ROUTE_DOCUMENT}/{guid}"


# --- API endpoints ----------------------------------------------------------

def build_toc_api_url(guid: str) -> str:
    return f"{config.API_TOC}/{guid}"


def build_doc_api_url(guid: str, *, start_chunk: int | None = None,
                      end_chunk: int | None = None) -> str:
    url = f"{config.API_DOC}/{guid}"
    if start_chunk is not None and end_chunk is not None:
        url += (f"?{config.CHUNK_PARAM_START}={start_chunk}"
                f"&{config.CHUNK_PARAM_END}={end_chunk}")
    return url


def parse_seed(seed: str) -> dict:
    """Resolve a seed string to ``{"tocguid": .., "docguid": ..}`` (one populated).

    Accepts a ``?tocguid=`` URL, a ``/document/{guid}`` URL, or a bare GUID.
    A bare GUID is assumed to be a TOC seed (the common case for ``seeds.txt``).
    """
    seed = (seed or "").strip()
    q = parse_qs(urlparse(seed).query)
    tg = q.get("tocguid", [None])[0]
    if tg:
        return {"tocguid": extract_guid(tg), "docguid": None}
    if "/document/" in seed:
        return {"tocguid": None, "docguid": extract_guid(seed)}
    return {"tocguid": extract_guid(seed), "docguid": None}
