"""Orchestrator: harvest a publication's TOC, then fetch/parse/write each document.
Resumable, session-expiry aware, stop-on-block, skip-and-log on failure.

A ``RunControls`` object provides the hooks the per-document loop calls — progress
events, pause, stop, and re-authentication. The default (CLI) impl prints to
stdout and re-auths via a cheap token re-mint (falling back to interactive login);
the web UI supplies a subclass that drives the dashboard and pause/stop flags.
"""

from __future__ import annotations

import itertools

from .. import config
from ..core import urls
from ..core.exceptions import BlockedError, NotFound, SessionExpired
from ..core.manifest import Manifest
from ..core.models import Document, split_number_heading
from .base import Plugin


class RunControls:
    """Default control hooks (CLI behaviour)."""

    def __init__(self, session=None):
        self.session = session

    def stopped(self) -> bool:
        return False

    def wait_if_paused(self) -> None:
        pass

    def reauth(self) -> None:
        if self.session is None:
            return
        try:
            self.session.ensure_token_fresh()      # cheap: reload re-mints the token
        except SessionExpired:
            self.session.wait_for_login()          # SAML dead → full interactive login

    def event(self, kind: str, **data) -> None:
        if kind == "section":
            print(f"  [{data['i']}/{data['total']}] ✓ {data['label'][:64]}")
        elif kind == "fail":
            print(f"  ✗ {data.get('label', '')}: {data.get('error', '')[:90]}")
        elif kind == "info":
            print(data.get("msg", ""))


class Runner(Plugin):
    def __init__(self, manifest: Manifest | None = None):
        self._manifest = manifest

    @property
    def manifest(self) -> Manifest:
        if self._manifest is None:
            self._manifest = Manifest()
        return self._manifest

    # --- entry points -----------------------------------------------------

    def run_publication(self, seed: str, title: str | None = None,
                        only_failed: bool = False,
                        controls: RunControls | None = None) -> dict:
        controls = controls or RunControls(self.session)
        if self.session is not None and not self.session.is_authed():
            controls.reauth()
        controls.event("info", msg=f"[toc] harvesting {title or seed} …")
        docs = self._harvest(seed, title, controls)
        controls.event("info", msg=f"[toc] harvested {len(docs)} documents")
        return self.scrape_documents(docs, controls, only_failed=only_failed)

    def run_seeds(self, seeds, only_failed: bool = False,
                  controls: RunControls | None = None) -> list[dict]:
        return [self.run_publication(url, title, only_failed=only_failed,
                                     controls=controls)
                for title, url in seeds]

    def _harvest(self, seed, title, controls):
        toc = self.kernel["toc"]
        try:
            return toc.harvest(seed, title)
        except SessionExpired:
            controls.reauth()
            return toc.harvest(seed, title)

    # --- the per-document recursive fetch + expand (shared by CLI and UI) ---

    def scrape_documents(self, entry_docs, controls: RunControls,
                         only_failed: bool = False) -> dict:
        """Process TOC-entry docs, expanding index docs into their section docs.

        Westlaw content forms a doc-link tree: a TOC leaf can be an *index* whose
        body lists ``<xref>`` links to its section docs (the real content), which
        may themselves be indexes. We fetch each doc once; if it carries contents
        links we expand into them, else we emit a content record. Depth-first, so
        records come out in reading order. Resumable: a done index re-expands from
        its stored ``children`` list without re-fetching.
        """
        writer = self.kernel["writer"]
        stats = {"done": 0, "skipped": 0, "failed": 0}
        total_seen = [0]
        stopped = [False]
        visited: set[str] = set()
        # continue the global reading-order sequence (survives per-chapter calls/resume)
        counter = itertools.count(self.manifest.max_order() + 1)

        def emit(doc) -> None:
            controls.event("section", i=stats["done"], total=total_seen[0],
                           done=stats["done"], failed=stats["failed"],
                           title=doc.chapter or doc.publication, guid=doc.guid,
                           label=doc.label or "(section)")

        def fail(doc, exc, prefix="") -> None:
            self._fail(doc, exc)
            stats["failed"] += 1
            controls.event("fail", title=doc.chapter or doc.publication, guid=doc.guid,
                           label=doc.label, error=f"{prefix}{exc}")

        def process(doc) -> None:
            if stopped[0] or doc.guid in visited:
                return
            controls.wait_if_paused()
            if controls.stopped():
                stopped[0] = True
                controls.event("info", msg="stopped")
                return
            visited.add(doc.guid)
            self.manifest.record_harvested(doc)
            total_seen[0] += 1

            if self.manifest.is_done(doc.guid):
                # already done: re-expand a stored index so retry/resume reaches its
                # (possibly failed or never-fetched) descendants; else skip.
                kids = (self.manifest.record_for(doc.guid) or {}).get("children")
                if kids:
                    for cd in self._rebuild_children(doc, kids):
                        process(cd)
                else:
                    stats["skipped"] += 1
                return
            # not done → process it (retry/resume completes both failed AND any
            # never-fetched 'pending' docs reachable under a stored index).

            try:
                data = self._fetch_doc(doc, controls)
            except NotFound as exc:
                if doc.is_branch:          # a TOC container with no document of its own
                    self.manifest.mark_done(doc.guid, None)
                else:
                    fail(doc, exc)
                return
            except BlockedError as exc:
                fail(doc, exc, prefix="BLOCKED: ")
                if config.STOP_ON_BLOCK:
                    stopped[0] = True
                    controls.event("info", msg="stopping immediately (stop-on-block)")
                return
            except Exception as exc:       # noqa: BLE001
                fail(doc, exc, prefix=f"{type(exc).__name__}: ")
                return

            try:
                doc.infotype = data.get("infotype") or doc.infotype
                doc.chunks = int(data.get("chunks") or 1)
                parsed = self.kernel["parser"].parse_structured(data)
            except Exception as exc:       # noqa: BLE001
                fail(doc, exc, prefix=f"{type(exc).__name__}: ")
                return

            children = parsed.get("contents_links") or []
            has_content = bool((parsed.get("body_markdown") or "").strip()
                               or parsed.get("footnotes"))
            if children:
                child_docs = [self._child_doc(doc, c) for c in children]
                serial = [self._serialize_child(cd) for cd in child_docs]
                if has_content:            # an index that also has its own prose
                    doc.ord = next(counter)
                    rec = writer.to_record(doc, parsed)
                    rec["children"] = serial
                    self.manifest.mark_done(doc.guid, rec)
                    stats["done"] += 1
                    emit(doc)
                else:                      # a pure contents index → emit no record
                    self.manifest.mark_done(doc.guid, {"is_index": True,
                                                       "children": serial})
                for cd in child_docs:
                    process(cd)
            else:                          # a content leaf
                doc.ord = next(counter)
                self.manifest.mark_done(doc.guid, writer.to_record(doc, parsed))
                stats["done"] += 1
                emit(doc)

        out = {"records": 0}
        for entry in entry_docs:
            if stopped[0]:
                break
            process(entry)
            out = writer.compile_jsonl(self.manifest.done_records())  # save per chapter
        if not entry_docs:
            out = writer.compile_jsonl(self.manifest.done_records())

        controls.event("done", done=stats["done"], skipped=stats["skipped"],
                       failed=stats["failed"], total=total_seen[0],
                       records=out.get("records", 0))
        return {"total": total_seen[0], **stats}

    # --- helpers ----------------------------------------------------------

    def _fetch_doc(self, doc, controls):
        """Fetch one document; one re-auth + retry on SessionExpired."""
        content = self.kernel["content"]
        try:
            return content.fetch(doc)
        except SessionExpired:
            controls.event("info", msg="session expired; re-authenticating")
            controls.reauth()
            return content.fetch(doc)

    def _child_doc(self, parent: Document, link: dict) -> Document:
        number, heading = split_number_heading(link.get("title", ""))
        hier = [x for x in (list(parent.hierarchy) + [parent.heading]) if x]
        return Document(
            guid=link["guid"], publication=parent.publication,
            chapter=parent.chapter or parent.heading,
            number=number, heading=heading, hierarchy=hier, toc_guid=None,
            source_url=urls.build_document_url(link["guid"]), ord=0, is_branch=False,
        )

    @staticmethod
    def _serialize_child(cd: Document) -> dict:
        return {"guid": cd.guid, "publication": cd.publication, "chapter": cd.chapter,
                "number": cd.number, "heading": cd.heading, "hierarchy": cd.hierarchy}

    @staticmethod
    def _rebuild_children(parent: Document, kids: list[dict]) -> list[Document]:
        out = []
        for k in kids:
            out.append(Document(
                guid=k["guid"], publication=k.get("publication"),
                chapter=k.get("chapter"), number=k.get("number", ""),
                heading=k.get("heading", ""), hierarchy=k.get("hierarchy", []),
                toc_guid=None, source_url=urls.build_document_url(k["guid"]), ord=0))
        return out

    def _fail(self, doc, exc) -> None:
        self.manifest.mark_failed(doc.guid, repr(exc))
        try:
            config.FAILURES_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(config.FAILURES_LOG, "a", encoding="utf-8") as fh:
                fh.write(f"{doc.guid}\t{doc.publication}\t{doc.number}\t"
                         f"{type(exc).__name__}: {str(exc)[:200]}\n")
        except OSError:
            pass
