"""Offline parser checks against the real captured document bodies (no network).

    python tests/check_parser.py      # or: pytest tests/check_parser.py

Loads the document JSON bodies embedded in the captured HARs under
``../Research materials/`` and runs the parser end-to-end.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wla import config  # noqa: E402
from wla.plugins.parser import DocumentParser  # noqa: E402

RESEARCH = config.PROJECT_DIR.parent / "Research materials"
HARS = {
    "construction": (RESEARCH / "toc-Law-and-Practice-of-Construction-Contracts.har",
                     "I2BC840D8FB6943CCA18C20291B019916"),
    "companies_table": (RESEARCH / "toc-companies-act.har",
                        "I04E65016319D4D8FA62424B1EEF466AD"),
    "short_title": (RESEARCH / "launch.westlawasia.com.har",
                    "I23FF870772DD484596F5446C0D3F0AF0"),
}


def _doc_body(har_path: Path, guid: str) -> dict | None:
    if not har_path.exists():
        return None
    har = json.loads(har_path.read_text(encoding="utf-8"))
    for e in har["log"]["entries"]:
        url = e["request"]["url"]
        if "/api/v1/documents/" not in url or not url.endswith(guid):
            continue  # skip the /document/{guid} HTML page nav — we want the JSON API
        text = e["response"].get("content", {}).get("text")
        if not text:
            continue
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            continue
    return None


def _parser() -> DocumentParser:
    p = DocumentParser()

    class _K:  # parser only needs config, not the session
        session = None
    p.kernel = _K()
    return p


def _no_chrome(md: str) -> bool:
    # real markup leakage only — NOT bare words like "provision" that occur in prose
    low = md.lower()
    return not any(tok in low for tok in ("<fnote", "</fnote", "<xref", "tuuid", "fnbody"))


def check_construction() -> None:
    doc = _doc_body(*HARS["construction"])
    if doc is None:
        print("SKIP construction (HAR/body not present)")
        return
    p = _parser()
    r = p.parse_structured(doc)
    assert r["heading"] == "Planning Approvals", r["heading"]
    assert len(r["footnotes"]) == 14, f"expected 14 footnotes, got {len(r['footnotes'])}"
    assert set(r["footnotes"]) == {str(i) for i in range(1, 15)}, sorted(r["footnotes"])
    assert r["paragraph_numbers"][:3] == ["1.010", "1.011", "1.012"], r["paragraph_numbers"]
    assert r["prev_guid"] and r["next_guid"], (r["prev_guid"], r["next_guid"])
    assert "[^1]" in r["body_markdown"], "missing inline footnote marker"
    assert _no_chrome(r["body_markdown"]), "chrome leaked into body markdown"
    assert not r["is_legislation"]
    print(f"OK construction: heading={r['heading']!r}, {len(r['footnotes'])} footnotes, "
          f"{len(r['paragraph_numbers'])} para-numbers, prev/next ok")


def check_companies_table() -> None:
    doc = _doc_body(*HARS["companies_table"])
    if doc is None:
        print("SKIP companies_table (HAR/body not present)")
        return
    p = _parser()
    r = p.parse_structured(doc)
    assert r["footnotes"] == {}, r["footnotes"]
    assert "|" in r["body_markdown"], "expected a GFM table in the body"
    assert r["publication"] == "Companies Act", r["publication"]
    assert _no_chrome(r["body_markdown"])
    print(f"OK companies_table: publication={r['publication']!r}, "
          f"is_legislation={r['is_legislation']}, table present")


def check_chapter_index() -> None:
    p = RESEARCH / "doc-chapter-index-sample.json"
    if not p.exists():
        print("SKIP chapter index (fixture not present)")
        return
    doc = json.loads(p.read_text(encoding="utf-8"))
    r = _parser().parse_structured(doc)
    links = r["contents_links"]
    assert len(links) == 6, f"expected 6 contents links, got {len(links)}"
    assert links[0]["guid"] == "I3064BC90087B4D9F9B12DB2AAE36A325", links[0]
    assert links[0]["title"].startswith("1.0"), links[0]
    assert not r["body_markdown"].strip(), f"index body should be empty: {r['body_markdown']!r}"
    print(f"OK chapter index: {len(links)} contents_links extracted, body empty "
          f"(pure index → expands to section docs)")


def check_section() -> None:
    p = RESEARCH / "doc-section-sample.json"
    if not p.exists():
        print("SKIP section (fixture not present)")
        return
    doc = json.loads(p.read_text(encoding="utf-8"))
    r = _parser().parse_structured(doc)
    assert r["contents_links"] == [], r["contents_links"]
    assert "Criminal law is the part" in r["body_markdown"], r["body_markdown"][:120]
    assert r["footnotes"], "expected footnotes on the section"
    assert _no_chrome(r["body_markdown"]), "chrome leaked"
    print(f"OK section: heading={r['heading']!r}, {len(r['footnotes'])} footnotes, "
          f"real prose, no contents_links")


def check_short_title() -> None:
    doc = _doc_body(*HARS["short_title"])
    if doc is None:
        print("SKIP short_title (HAR/body not present)")
        return
    p = _parser()
    r = p.parse_structured(doc)
    assert r["footnotes"] == {}, r["footnotes"]
    assert "may be cited as the Companies Act" in r["body_markdown"], r["body_markdown"]
    assert _no_chrome(r["body_markdown"])
    print(f"OK short_title: heading={r['heading']!r}, body={r['body_markdown']!r}")


def main() -> int:
    check_construction()
    check_companies_table()
    check_short_title()
    check_chapter_index()
    check_section()
    print("\nparser checks passed.")
    return 0


# pytest entry points
def test_construction():
    check_construction()


def test_companies_table():
    check_companies_table()


def test_short_title():
    check_short_title()


def test_chapter_index():
    check_chapter_index()


def test_section():
    check_section()


if __name__ == "__main__":
    raise SystemExit(main())
