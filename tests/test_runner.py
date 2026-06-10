"""Runner checks (offline, no network): index→section expansion + 404 policy."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wla.core.exceptions import NotFound  # noqa: E402
from wla.core.manifest import Manifest  # noqa: E402
from wla.core.models import Document  # noqa: E402
from wla.plugins.parser import DocumentParser  # noqa: E402
from wla.plugins.runner import Runner, RunControls  # noqa: E402
from wla.plugins.writer import Output  # noqa: E402

INDEX = "I" + "0" * 32
S1 = "I" + "1" * 32
S2 = "I" + "2" * 32
GB = "I" + "A" * 32   # branch container
GL = "I" + "B" * 32   # leaf


def _doc(guid, header, body, cite=""):
    return {"docguid": guid, "cite": cite, "infotype": "x", "chunks": 1,
            "metadata": "{}",
            "fulltext": json.dumps({"version": "2", "header": header, "body": body})}


class _FakeContent:
    def __init__(self, docs):
        self.docs = docs

    def fetch(self, doc):
        if doc.guid not in self.docs:
            raise NotFound(f"HTTP 404 from /api/v1/documents/{doc.guid}")
        return self.docs[doc.guid]


class _Kernel:
    def __init__(self, **p):
        self._p = p

    def __getitem__(self, k):
        return self._p[k]


class _Silent(RunControls):
    def event(self, kind, **data):
        pass


def _runner(tmp, docs):
    m = Manifest(path=tmp / "m.sqlite")
    r = Runner(manifest=m)
    parser = DocumentParser()
    parser.kernel = None
    writer = Output(root=tmp)
    r.kernel = _Kernel(content=_FakeContent(docs), parser=parser, writer=writer)
    return r, m


def test_index_expands_to_section_records():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        idx_body = (f'<p class="aoc-1"><xref tuuid="{S1}">1.0. Sec One</xref></p>'
                    f'<p class="aoc-1"><xref tuuid="{S2}">1.1. Sec Two</xref></p>')
        docs = {
            INDEX: _doc(INDEX, "<div><h1>Pub</h1><h2>Chapter 1</h2></div>", idx_body),
            S1: _doc(S1, "<div><h1>Pub</h1><h2>Chapter 1</h2><h3>1.0. Sec One</h3></div>",
                     '<div class="item"><p>Real content one.</p></div>', cite="1.0. Sec One"),
            S2: _doc(S2, "<div><h1>Pub</h1><h2>Chapter 1</h2><h3>1.1. Sec Two</h3></div>",
                     '<div class="item"><p>Real content two.</p></div>', cite="1.1. Sec Two"),
        }
        runner, m = _runner(tmp, docs)
        entry = Document(guid=INDEX, publication="Pub", chapter="Chapter 1",
                         heading="Chapter 1")
        stats = runner.scrape_documents([entry], _Silent())
        assert stats["done"] == 2, stats              # two SECTION records
        assert stats["total"] == 3, stats             # index + 2 sections seen
        recs = m.done_records()
        content = [r for r in recs if not r.get("is_index")]
        assert {r["heading"] for r in content} == {"Sec One", "Sec Two"}, content
        # the index is stored (done) with its children for resume, emits no content
        assert m.is_done(INDEX)
        idx_rec = m.record_for(INDEX)
        assert idx_rec.get("is_index") and len(idx_rec["children"]) == 2, idx_rec
        # section hierarchy carries the chapter
        assert content[0]["hierarchy"] == ["Chapter 1"], content[0]["hierarchy"]
        # per-chapter output: output/<pub>/<chapter>.jsonl with the 2 sections
        lines = (tmp / "pub" / "chapter-1.jsonl").read_text(
            encoding="utf-8").splitlines()
        assert len(lines) == 2, lines
        m.close()


def test_resume_reexpands_index_without_refetch():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        idx_body = f'<p class="aoc-1"><xref tuuid="{S1}">1.0 Sec One</xref></p>'
        docs = {
            INDEX: _doc(INDEX, "<div><h1>Pub</h1><h2>Ch</h2></div>", idx_body),
            S1: _doc(S1, "<div><h1>Pub</h1><h3>1.0 Sec One</h3></div>",
                     '<div class="item"><p>One.</p></div>', cite="1.0 Sec One"),
        }
        runner, m = _runner(tmp, docs)
        entry = Document(guid=INDEX, publication="Pub", chapter="Ch", heading="Ch")
        runner.scrape_documents([entry], _Silent())
        # second run: index is done; S1 is done → both skipped, but index still expands
        stats2 = runner.scrape_documents([entry], _Silent())
        assert stats2["done"] == 0 and stats2["skipped"] == 1, stats2  # S1 skipped
        m.close()


def test_branch_404_benign_leaf_404_fails():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        runner, m = _runner(tmp, {})   # FakeContent 404s for everything
        branch = Document(guid=GB, is_branch=True, publication="P", chapter="C",
                          heading="Container")
        leaf = Document(guid=GL, is_branch=False, publication="P", chapter="C",
                        heading="A section")
        stats = runner.scrape_documents([branch, leaf], _Silent())
        assert stats["failed"] == 1, stats             # only the leaf fails
        assert m.is_done(GB)                            # branch benign-done
        assert m.done_records() == []                  # …no record emitted
        assert GL in m.failed_guids()
        m.close()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"OK {name}")
    print("\nrunner checks passed.")
