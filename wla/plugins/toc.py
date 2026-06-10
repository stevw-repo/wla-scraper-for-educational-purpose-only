"""TOC crawler: from a publication's ``tocguid`` seed, recursively walk
``GET /api/v1/toc/{guid}`` and harvest every document leaf (guid + hierarchy),
in depth-first reading order.

Design split for testability:
  * ``nodes_from_toc(data)`` — PURE, DOM-independent, *tolerant* adapter from a
    TOC node's JSON to its child nodes. **This is the one function to pin once a
    real /api/v1/toc/{guid} response is captured** (the field names are probed
    defensively until then).
  * ``nodes_from_dom(html)`` — bs4 fallback that scrapes the rendered
    ``app-toc-browser`` anchors (used when ``TOC_SOURCE`` is "dom"/"auto").
  * ``walk(seed_guid)`` — IO: recursion, pacing, cycle guard, ordering.

A node may be BOTH a branch (has children → recurse via /toc/) and a document
(carries content → fetch via /documents/): e.g. a chapter. Such nodes are emitted
*and* recursed; dedupe by guid keeps the first (lowest ``ord``).
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup

from .. import config
from ..core import urls
from ..core.exceptions import BlockedError, ContentNotFound, SessionExpired
from ..core.models import Document, split_number_heading
from .base import Plugin


@dataclass
class TocNode:
    toc_guid: str               # → recurse children via /api/v1/toc/{toc_guid}
    doc_guid: str | None        # → fetch content via /api/v1/documents/{doc_guid}
    label: str                  # display name
    has_children: bool          # childCount > 0

    @property
    def is_document(self) -> bool:
        return bool(self.doc_guid)


# --- JSON adapter (pinned to the real /api/v1/toc/{guid} shape) ---------------
# Verified shape (a node):
#   {parentGuid, tocGuid, name, fullTittle (sic), childCount, metadata,
#    childTocNodes: [ ...same shape... ]}
# `tocGuid` doubles as the document guid (GET /documents/{tocGuid}); branches
# (childCount>0) also carry content, so every node is treated as a document.
_CHILD_LIST_KEYS = ("childTocNodes", "children", "nodes", "childNodes", "tocNodes",
                    "items", "results", "content", "toc", "data")
_GUID_KEYS = ("tocGuid", "guid", "docguid", "tocguid", "id", "nodeId", "documentGuid")
_LABEL_KEYS = ("name", "fullTittle", "fullTitle", "title", "description", "label",
               "heading", "nodeTitle", "displayName")


def _first_str(d: dict, keys) -> str | None:
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _first_list_under_keys(obj, keys) -> list:
    """Breadth-first: first list found under any of ``keys`` anywhere in ``obj``."""
    stack = [obj]
    while stack:
        o = stack.pop(0)
        if isinstance(o, dict):
            for k in keys:
                if isinstance(o.get(k), list):
                    return o[k]
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return []


def nodes_from_toc(data: dict) -> list[TocNode]:
    """Parse one TOC node's JSON into its immediate child :class:`TocNode`s.

    Pinned to the real shape: children under ``childTocNodes``; ``tocGuid`` is for
    recursion; ``docGuid`` (present on document nodes only) is the fetchable
    document; ``childCount`` > 0 marks a branch. A node may have both (a chapter
    with its own content *and* sub-sections). Pure containers (front-matter like
    "Table of Cases") have neither a ``docGuid`` nor get fetched. Falls back to
    probing other key names so other content types still parse.
    """
    children = data.get("childTocNodes")
    if not isinstance(children, list):
        children = _first_list_under_keys(data, _CHILD_LIST_KEYS)
    out: list[TocNode] = []
    for c in children:
        if not isinstance(c, dict):
            continue
        toc_guid = urls.extract_guid(c.get("tocGuid") or "") or \
            (urls.extract_guid(_first_str(c, _GUID_KEYS) or "") or None)
        doc_guid = urls.extract_guid(c.get("docGuid") or "") or \
            urls.extract_guid(_first_str(c, ("docGuid", "documentGuid", "docguid")) or "")
        label = _first_str(c, _LABEL_KEYS) or ""
        cc = c.get("childCount")
        if isinstance(cc, int):
            has_children = cc > 0
        else:
            has_children = bool(
                (isinstance(c.get("childTocNodes"), list) and c["childTocNodes"])
                or any(isinstance(c.get(k), list) and c[k]
                       for k in ("children", "nodes", "childNodes"))
                or c.get("hasChildren") or c.get("haschildren")
                or c.get("expandable") or c.get("isParent")
            )
        # A leaf with no explicit docGuid: best-effort, treat its tocGuid as the
        # document guid (a leaf 404 will then surface as a real failure, as it
        # should). Branches with no docGuid are pure containers (doc_guid=None).
        if not doc_guid and not has_children:
            doc_guid = toc_guid
        if not toc_guid and not doc_guid:
            continue
        out.append(TocNode(toc_guid=toc_guid or doc_guid, doc_guid=doc_guid,
                           label=label, has_children=has_children))
    return out


def publication_title(data: dict) -> str | None:
    """Best-effort: the work/publication title carried on a root TOC node."""
    if isinstance(data, dict):
        for k in ("publication", "publicationTitle", "title", "name", "nodeTitle",
                  "description"):
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return None


# --- DOM fallback (rendered app-toc-browser) ---------------------------------

def nodes_from_dom(html: str) -> list[TocNode]:
    """Scrape immediate child nodes from a rendered TOC page.

    The TOC renders as nested ``<ul><li><app-document-node><a href=.../document/{guid}>``.
    We take the top-level ``<li>`` anchors as the immediate children and infer
    ``has_children`` from a nested ``<ul>`` (an expanded branch) under the same li.
    Best-effort: collapsed branches can't be distinguished from leaves here, so the
    JSON API path is preferred.
    """
    soup = BeautifulSoup(html, "lxml")
    browser = soup.select_one("app-toc-browser") or soup
    top_ul = browser.find("ul")
    out: list[TocNode] = []
    if top_ul is None:
        return out
    for li in top_ul.find_all("li", recursive=False):
        a = li.select_one("app-document-node a[href*='/document/']") or \
            li.select_one("a[href*='/document/']")
        if not a:
            continue
        guid = urls.extract_guid(a.get("href", ""))
        if not guid:
            continue
        label = a.get_text(" ", strip=True)
        has_children = li.find("ul") is not None
        # the DOM only exposes the /document/{guid}; use it for both roles
        out.append(TocNode(toc_guid=guid, doc_guid=guid, label=label,
                           has_children=has_children))
    return out


class TocCrawler(Plugin):
    """Harvest documents by recursively walking the TOC JSON API."""

    publication: str | None = None
    last_children: list[TocNode] = []

    # --- child fetch (API, with DOM fallback) -----------------------------

    def _fetch_children_api(self, guid: str) -> list[TocNode]:
        data = self.session.request_json(
            urls.build_toc_api_url(guid), referer=urls.build_toc_search_url(guid)
        )
        if self.publication is None:
            self.publication = publication_title(data)
        return nodes_from_toc(data)

    def _fetch_children_dom(self, guid: str) -> list[TocNode]:
        html = self.session.get_page_html(urls.build_toc_search_url(guid))
        return nodes_from_dom(html)

    def _fetch_children(self, guid: str) -> list[TocNode]:
        src = config.TOC_SOURCE
        if src == "dom":
            return self._fetch_children_dom(guid)
        try:
            nodes = self._fetch_children_api(guid)
        except (ContentNotFound,) as exc:
            if src == "auto":
                return self._fetch_children_dom(guid)
            raise exc
        if not nodes and src == "auto":
            return self._fetch_children_dom(guid)
        return nodes

    def list_children(self, tocguid: str) -> list[TocNode]:
        """Immediate children of a TOC node (e.g. a publication's chapters)."""
        tocguid = urls.extract_guid(tocguid) or tocguid
        self.last_children = self._fetch_children(tocguid)
        return self.last_children

    # --- recursive walk ---------------------------------------------------

    def walk(self, seed_guid: str, *, publication: str | None = None,
             on_node=None) -> list[Document]:
        """Depth-first walk from ``seed_guid``; returns ordered, deduped Documents
        (the TOC's docGuid nodes — chapter indexes and front-matter leaves; the
        runner expands indexes into their section docs). Each emitted doc's
        ``chapter`` is its OWN heading (propagated to its sections by the runner);
        ``hierarchy`` is the path of enclosing *content* nodes — pure structural
        containers (e.g. a "Table of Contents" wrapper, no docGuid) are skipped so
        they don't pollute breadcrumbs. ``on_node`` is called per discovered doc.
        """
        seed_guid = urls.extract_guid(seed_guid) or seed_guid
        if publication:
            self.publication = publication
        visited: set[str] = set()
        docs: list[Document] = []
        counter = itertools.count()

        def recurse(toc_guid: str, ancestors: list[str], depth: int) -> None:
            if toc_guid in visited:                   # cycle / "Back to top" guard
                return
            if depth > config.TOC_MAX_DEPTH or len(visited) > config.TOC_MAX_NODES:
                raise BlockedError("TOC walk exceeded depth/size cap (possible cycle)")
            visited.add(toc_guid)
            for n in self._fetch_children(toc_guid):
                number, heading = split_number_heading(n.label)
                if n.doc_guid:
                    doc = Document(
                        guid=n.doc_guid,
                        publication=self.publication or publication,
                        chapter=heading or n.label,
                        number=number, heading=heading,
                        hierarchy=list(ancestors),
                        toc_guid=n.toc_guid,
                        source_url=urls.build_document_url(n.doc_guid),
                        ord=next(counter),
                        is_branch=n.has_children,
                    )
                    docs.append(doc)
                    if on_node is not None:
                        on_node(doc)
                if n.has_children and n.toc_guid and n.toc_guid not in visited:
                    # extend the breadcrumb path only with real (doc-bearing) nodes
                    child_anc = ancestors + ([n.label] if n.doc_guid else [])
                    recurse(n.toc_guid, child_anc, depth + 1)

        recurse(seed_guid, [], 0)
        return _dedupe_by_guid(docs)

    # --- CLI entry --------------------------------------------------------

    def harvest(self, seed: str, title: str | None = None, *,
                dump_path: str | Path | None = None, on_node=None) -> list[Document]:
        """Harvest one publication from a ``?tocguid=`` seed (or a single document
        from a ``/document/`` seed)."""
        parsed = urls.parse_seed(seed)
        if title:
            self.publication = title
        if parsed["tocguid"]:
            docs = self.walk(parsed["tocguid"], publication=title, on_node=on_node)
        elif parsed["docguid"]:
            # a single-document seed: emit just that leaf (no TOC to walk)
            g = parsed["docguid"]
            docs = [Document(guid=g, publication=title, chapter=title,
                             source_url=urls.build_document_url(g), ord=0)]
        else:
            docs = []
        if dump_path:
            self._dump_summary(docs, dump_path)
        return docs

    @staticmethod
    def _dump_summary(docs: list[Document], dump_path: str | Path) -> None:
        lines = [f"{d.ord}\t{d.guid}\t[{' / '.join(d.hierarchy)}]\t{d.label}"
                 for d in docs]
        Path(dump_path).parent.mkdir(parents=True, exist_ok=True)
        Path(dump_path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _dedupe_by_guid(docs: list[Document]) -> list[Document]:
    """Keep the first occurrence of each guid (lowest ord), preserving order."""
    seen: set[str] = set()
    out: list[Document] = []
    for d in docs:
        if d.guid in seen:
            continue
        seen.add(d.guid)
        out.append(d)
    return out
