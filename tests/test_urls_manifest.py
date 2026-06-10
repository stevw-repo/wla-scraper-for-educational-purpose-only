"""Offline checks: URL/seed round-trips, the manifest resume/dedupe cycle, and
the writer's JSONL compilation + reading-order sort. No network.

    pytest tests/test_urls_manifest.py     # or: python tests/test_urls_manifest.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wla.core import urls  # noqa: E402
from wla.core.manifest import Manifest  # noqa: E402
from wla.core.models import Document, split_number_heading  # noqa: E402
from wla.plugins.writer import Output  # noqa: E402

G1 = "I0AB25707D6D342F7AE52884C69DA8A3F"
G2 = "I23FF870772DD484596F5446C0D3F0AF0"


def test_parse_seed():
    assert urls.parse_seed(f"https://launch.westlawasia.com/search?tocguid={G1}") == \
        {"tocguid": G1, "docguid": None}
    assert urls.parse_seed(f"https://launch.westlawasia.com/document/{G2}") == \
        {"tocguid": None, "docguid": G2}
    assert urls.parse_seed(G1) == {"tocguid": G1, "docguid": None}


def test_build_urls():
    assert urls.build_toc_api_url(G1) == f"https://launch.westlawasia.com/api/v1/toc/{G1}"
    assert urls.build_doc_api_url(G2) == f"https://launch.westlawasia.com/api/v1/documents/{G2}"
    assert urls.build_doc_api_url(G2, start_chunk=2, end_chunk=2).endswith(
        "?startChunk=2&endChunk=2")
    assert urls.build_document_url(G2) == f"https://launch.westlawasia.com/document/{G2}"


def test_split_number_heading():
    assert split_number_heading("1. Short title") == ("1", "Short title")
    assert split_number_heading("8A. Foo") == ("8A", "Foo")
    assert split_number_heading("1.0. The Criminal Justice System") == \
        ("1.0", "The Criminal Justice System")
    assert split_number_heading("3.2.5.1. Wilful blindness") == ("3.2.5.1", "Wilful blindness")
    assert split_number_heading("Planning Approvals") == ("", "Planning Approvals")
    assert split_number_heading("Introduction") == ("", "Introduction")


def test_manifest_cycle():
    with tempfile.TemporaryDirectory() as d:
        m = Manifest(path=Path(d) / "m.sqlite")
        doc = Document(guid=G2, publication="Companies Act", chapter="Chapter 1:",
                       number="1", heading="Short title", hierarchy=["Chapter 1:"],
                       toc_guid=G1, source_url=urls.build_document_url(G2), ord=3)
        m.record_harvested(doc)
        assert not m.is_done(G2)
        assert m.counts().get("pending") == 1
        rec = {"id": G2, "publication": "Companies Act", "order": 3, "heading": "Short title"}
        m.mark_done(G2, rec)
        assert m.is_done(G2)
        assert m.done_records() == [rec]
        # resume: re-harvesting must NOT revert a done row
        m.record_harvested(doc)
        assert m.is_done(G2)
        # title_counts keyed by chapter (the manifest `title` column)
        tc = m.title_counts()
        assert tc["Chapter 1:"]["done"] == 1, tc
        m.close()


def test_writer_compile_order():
    with tempfile.TemporaryDirectory() as d:
        out = Output(root=Path(d))
        recs = [
            {"publication": "Companies Act", "order": 2, "heading": "B", "body_markdown": "b"},
            {"publication": "Companies Act", "order": 1, "heading": "A", "body_markdown": "a"},
            {"publication": "Other Act", "order": 1, "heading": "Z", "body_markdown": "z"},
        ]
        stats = out.compile_jsonl(recs)
        assert stats["publications"] == 2 and stats["records"] == 3, stats
        # no chapter on these records → grouped under "General" per publication
        ca = (Path(d) / "companies-act" / "general.jsonl").read_text(
            encoding="utf-8").splitlines()
        order = [json.loads(line)["order"] for line in ca]
        assert order == [1, 2], order  # sorted by reading order
        corpus = (Path(d) / "corpus.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(corpus) == 3


def main() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"OK {name}")
    print("\nurls/manifest/writer checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
