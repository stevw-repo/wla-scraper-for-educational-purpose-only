"""Offline checks for the web worker's TOC-tree mechanics (no browser/network).

    python tests/check_worker.py      # or: pytest tests/check_worker.py

Drives ScrapeWorker's tree methods directly (single-threaded) with fakes for the
session/kernel, validating publication load, lazy expand/collapse, snapshot
flattening, and entry-doc construction for doc vs container nodes.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wla.core.models import Document  # noqa: E402
from wla.plugins.toc import TocNode  # noqa: E402
from wla.web.worker import ScrapeWorker  # noqa: E402

ROOT = "I" + "0" * 32
A = "I" + "A" * 32      # container (no docGuid, has children)
B = "I" + "B" * 32      # leaf document
A1 = "I" + "1" * 32     # leaf doc under A
A2 = "I" + "2" * 32     # doc-bearing branch under A
A2A = "I" + "3" * 32    # leaf doc under A2 (nested)


class _FakeToc:
    publication = None

    def list_children(self, guid):
        if guid == ROOT:
            self.publication = "Test Publication"   # real crawler sets this while listing
            return [TocNode(toc_guid=A, doc_guid=None, label="Part A", has_children=True),
                    TocNode(toc_guid=B, doc_guid=B, label="1. Standalone", has_children=False)]
        if guid == A:
            return [TocNode(toc_guid=A1, doc_guid=A1, label="1.0. Alpha", has_children=False),
                    TocNode(toc_guid=A2, doc_guid=A2, label="1.1. Beta", has_children=True)]
        if guid == A2:
            return [TocNode(toc_guid=A2A, doc_guid=A2A, label="1.1.1. Gamma",
                            has_children=False)]
        return []

    def walk(self, guid, publication=None, on_node=None):
        if guid == A:
            return [Document(guid=A1, publication=publication, chapter="Alpha",
                             heading="Alpha", source_url="u"),
                    Document(guid=A2, publication=publication, chapter="Beta",
                             heading="Beta", source_url="u")]
        return []


class _FakeManifest:
    def title_counts(self):
        return {}


class _FakeKernel:
    def __init__(self):
        self._p = {"toc": _FakeToc(), "runner": type("R", (), {"manifest": _FakeManifest()})()}

    def __getitem__(self, k):
        return self._p[k]


class _FakeSession:
    def is_authed(self):
        return True


def _worker() -> ScrapeWorker:
    w = ScrapeWorker()
    w.session = _FakeSession()
    w.kernel = _FakeKernel()
    return w


def check_tree() -> None:
    w = _worker()
    w._set_publication(f"https://launch.westlawasia.com/search?tocguid={ROOT}")
    rows = w.snapshot()["tree"]
    assert [r["nodeid"] for r in rows] == [A, B], rows
    assert rows[0]["has_children"] and not rows[0]["expanded"], rows[0]
    assert rows[1]["is_doc"] and not rows[1]["has_children"], rows[1]
    assert w.snapshot()["publication"] == "Test Publication"

    # expand Part A → its two leaves appear nested at depth 1
    w._expand_node(A)
    rows = w.snapshot()["tree"]
    assert [r["nodeid"] for r in rows] == [A, A1, A2, B], [r["nodeid"] for r in rows]
    assert rows[0]["expanded"] and rows[1]["depth"] == 1 and rows[2]["depth"] == 1, rows

    # collapse hides them again
    w._collapse_node(A)
    assert [r["nodeid"] for r in w.snapshot()["tree"]] == [A, B]
    print("OK tree: publication load, lazy expand/collapse, snapshot flattening")


def check_entries() -> None:
    w = _worker()
    w._set_publication(f"https://launch.westlawasia.com/search?tocguid={ROOT}")
    # a doc node → itself (one entry, fetched as a document/index)
    b = w._nodes[B]
    eb = w._entries_for_node(b)
    assert len(eb) == 1 and eb[0].guid == B and eb[0].heading == "Standalone", eb
    assert eb[0].number == "1", eb[0]
    # a container node → its doc-bearing descendants via walk
    a = w._nodes[A]
    ea = w._entries_for_node(a)
    assert {d.guid for d in ea} == {A1, A2}, ea
    print("OK entries: doc node → self; container → walked descendants")


def check_reserve() -> None:
    w = _worker()
    assert w.try_reserve() is True            # first claim wins
    assert w.busy() is True
    assert w.try_reserve() is False           # second is rejected (no stacking)
    w.release()
    assert w.busy() is False and w.try_reserve() is True
    print("OK reserve: atomic single-claim closes the busy-guard TOCTOU")


def check_ancestors() -> None:
    w = _worker()
    w._set_publication(f"https://launch.westlawasia.com/search?tocguid={ROOT}")
    w._expand_node(A)
    w._expand_node(A2)
    e = w._entries_for_node(w._nodes[A2A])      # directly scrape a nested doc node
    assert len(e) == 1 and e[0].guid == A2A, e
    # breadcrumb carries the doc-bearing ancestor (A2), skips the container (A)
    assert e[0].hierarchy == ["1.1. Beta"], e[0].hierarchy
    print("OK ancestors: direct nested scrape carries the doc-bearing breadcrumb")


def main() -> int:
    check_tree()
    check_entries()
    check_reserve()
    check_ancestors()
    print("\nworker checks passed.")
    return 0


def test_tree():
    check_tree()


def test_entries():
    check_entries()


def test_reserve():
    check_reserve()


def test_ancestors():
    check_ancestors()


if __name__ == "__main__":
    raise SystemExit(main())
