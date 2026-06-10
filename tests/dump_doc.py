"""Dev diagnostic: fetch one document and analyse how its body links to other
documents (so we can tell structural section links from inline citations). Run
after `python -m wla login`:

    python tests/dump_doc.py I5C182BF9B5C04CD1BD9864B08E0FCF1D     # a chapter "index" doc
    python tests/dump_doc.py <guid> --raw                          # also print raw body

Saves raw JSON to .state/doc-dump.json and prints: chunks, header prev/next,
and every guid-bearing element in the body with its tag/attrs/parent so we can
see the encoding (e.g. <xref tuuid=…> inside a contents list vs inline citations).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bs4 import BeautifulSoup  # noqa: E402

from wla import config  # noqa: E402
from wla.core import urls  # noqa: E402
from wla.core.session import WlaSession  # noqa: E402

_GUID = re.compile(config.GUID_RE)


def main(argv) -> int:
    if not argv:
        print(__doc__)
        return 2
    guid = urls.extract_guid(argv[0])
    show_raw = "--raw" in argv
    if not guid:
        print(f"no guid in: {argv[0]}")
        return 2

    session = WlaSession(headless=False)
    try:
        if not session.is_authed() and not session.is_logged_in():
            session.wait_for_login()
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        doc = session.request_json(urls.build_doc_api_url(guid),
                                   referer=urls.build_document_url(guid))
        (config.STATE_DIR / "doc-dump.json").write_text(
            json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
        ft = json.loads(doc["fulltext"]) if isinstance(doc.get("fulltext"), str) else {}
        print(f"title    : {doc.get('title')!r}")
        print(f"cite     : {doc.get('cite')!r}   chunks: {doc.get('chunks')}")
        print(f"fulltext keys: {list(ft.keys())}")
        print(f"relatedInfo : {json.dumps(ft.get('relatedInfo'))[:300]}")

        header = BeautifulSoup(ft.get("header", ""), "lxml")
        print("\n--- header links (prev/next & breadcrumb) ---")
        for x in header.find_all(["xref", "a"]):
            g = x.get("tuuid") or urls.extract_guid(x.get("href", "") or "")
            if g:
                print(f"  <{x.name} tuuid/href={g}> {x.get_text(' ', strip=True)[:50]!r}")

        body = BeautifulSoup(ft.get("body", ""), "lxml")
        print("\n--- body: every guid-bearing element (tag | attrs | parent | text) ---")
        n = 0
        for x in body.find_all(["xref", "a"]):
            g = x.get("tuuid") or urls.extract_guid(x.get("href", "") or "")
            if not g:
                continue
            n += 1
            parent = x.parent
            pinfo = f"{parent.name}.{'.'.join(parent.get('class', []))}" if parent else "?"
            attrs = {k: v for k, v in x.attrs.items() if k in ("tuuid", "href", "class", "type")}
            print(f"  [{n}] <{x.name} {attrs}>  parent={pinfo}  "
                  f"text={x.get_text(' ', strip=True)[:45]!r}")
        print(f"\ntotal guid-bearing elements in body: {n}")
        if show_raw:
            print("\n--- raw body[:3000] ---\n" + (ft.get("body", "")[:3000]))
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
