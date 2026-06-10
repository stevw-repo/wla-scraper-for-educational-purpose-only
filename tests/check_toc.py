"""Offline TOC-adapter checks (no network).

    python tests/check_toc.py      # or: pytest tests/check_toc.py

Validates ``nodes_from_toc`` against the real Westlaw shape (childTocNodes /
tocGuid / docGuid / childCount), the captured fixture, an alternate-key fallback,
and ``nodes_from_dom`` against the saved rendered Companies-Act TOC HTML.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wla import config  # noqa: E402
from wla.plugins.toc import nodes_from_dom, nodes_from_toc  # noqa: E402

RESEARCH = config.PROJECT_DIR.parent / "Research materials"


def check_real_shape() -> None:
    # real shape: branch = childCount>0 + tocGuid (no docGuid); leaf = docGuid (no childCount)
    data = {
        "tocGuid": "I0753314FF01B4AD18D14B2E2E19F4A4F",
        "name": "Table of Contents",
        "childCount": 2,
        "childTocNodes": [
            {"tocGuid": "ICD5E72ABFCDD4003A645625F9B1CAA90", "name": "Table of Cases",
             "childCount": 26},                                   # container branch
            {"tocGuid": "IFF92A7DC44554E54AF9AF6F57B214BA4",
             "docGuid": "I5C182BF9B5C04CD1BD9864B08E0FCF1D",
             "name": "Chapter 1: INTRODUCTION TO CRIMINAL LAW"},  # leaf document
        ],
    }
    nodes = nodes_from_toc(data)
    assert len(nodes) == 2, nodes
    branch, leaf = nodes
    assert branch.has_children and branch.doc_guid is None, branch    # container
    assert branch.toc_guid == "ICD5E72ABFCDD4003A645625F9B1CAA90", branch
    assert leaf.is_document and not leaf.has_children, leaf           # leaf doc
    assert leaf.doc_guid == "I5C182BF9B5C04CD1BD9864B08E0FCF1D", leaf  # the FETCHABLE guid
    assert leaf.toc_guid == "IFF92A7DC44554E54AF9AF6F57B214BA4", leaf  # distinct from doc
    print("OK real shape: docGuid→doc, tocGuid→recurse, childCount→branch")


def check_real_dump() -> None:
    for p in (RESEARCH / "toc-node-sample.json",
              config.PROJECT_DIR / ".state" / "toc-dump.json"):
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            nodes = nodes_from_toc(data)
            assert nodes, f"no nodes parsed from {p.name}"
            assert all(n.toc_guid and n.toc_guid.startswith("I") for n in nodes), nodes[:2]
            print(f"OK real dump ({p.name}): {len(nodes)} children, "
                  f"first={nodes[0].label!r} branch={nodes[0].has_children} "
                  f"doc={nodes[0].doc_guid}")
            return
    print("SKIP real dump (no toc-node-sample.json / .state/toc-dump.json)")


def check_fallback() -> None:
    # alternate child-list key + a leaf without childCount → tocGuid used as doc_guid
    data = {"nodes": [{"tocGuid": "I" + "A" * 32, "name": "Leaf"}]}
    nodes = nodes_from_toc(data)
    assert len(nodes) == 1 and nodes[0].is_document and not nodes[0].has_children, nodes
    assert nodes[0].doc_guid == "I" + "A" * 32, nodes[0]
    print("OK fallback: alternate list key + leaf-without-docGuid → tocGuid as doc")


def check_nodes_from_dom() -> None:
    html_path = RESEARCH / "Companies Act > Table of Contents.html"
    if not html_path.exists():
        print("SKIP nodes_from_dom (saved TOC HTML not present)")
        return
    html = html_path.read_text(encoding="utf-8", errors="replace")
    nodes = nodes_from_dom(html)
    assert len(nodes) > 50, f"expected many chapter anchors, got {len(nodes)}"
    assert all(n.toc_guid.startswith("I") and len(n.toc_guid) == 33 for n in nodes[:20])
    assert any("Chapter 1" in n.label for n in nodes[:5]), [n.label for n in nodes[:5]]
    print(f"OK nodes_from_dom: scraped {len(nodes)} immediate child anchors "
          f"(first: {nodes[0].label!r})")


def main() -> int:
    check_real_shape()
    check_real_dump()
    check_fallback()
    check_nodes_from_dom()
    print("\nTOC checks passed.")
    return 0


def test_real_shape():
    check_real_shape()


def test_real_dump():
    check_real_dump()


def test_fallback():
    check_fallback()


def test_nodes_from_dom():
    check_nodes_from_dom()


if __name__ == "__main__":
    raise SystemExit(main())
