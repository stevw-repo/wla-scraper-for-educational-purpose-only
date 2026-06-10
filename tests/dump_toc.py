"""Dev diagnostic: drill the TOC tree and probe both endpoints to discover how a
TOC node maps to a fetchable document. Run after `python -m wla login`:

    python tests/dump_toc.py "https://launch.westlawasia.com/search?tocguid=I..."

From the given node it descends the first-child chain a few levels, and at each
node prints the FULL child JSON (all fields) and probes:
  * GET /api/v1/toc/{guid}        — does it have children? under what key?
  * GET /api/v1/documents/{guid}  — 200 or 404?
  * GET /api/v1/documents/{v}     — for every other GUID-looking field value
so we can see which field is the real document guid. Raw JSON for each level is
saved to .state/toc-drill-<n>.json.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wla import config  # noqa: E402
from wla.core import urls  # noqa: E402
from wla.core.exceptions import NotFound, WlaError  # noqa: E402
from wla.core.session import WlaSession  # noqa: E402

_GUID = re.compile(config.GUID_RE)


def _probe_doc(session, guid: str) -> str:
    try:
        d = session.request_json(urls.build_doc_api_url(guid),
                                 referer=urls.build_document_url(guid))
        keys = list(d.keys())
        return f"200 OK  keys={keys}  title={d.get('title','')[:50]!r}"
    except NotFound:
        return "404"
    except WlaError as exc:
        return f"ERR {type(exc).__name__}: {exc}"


def _children(data: dict) -> list:
    c = data.get("childTocNodes")
    return c if isinstance(c, list) else []


def main(argv) -> int:
    if not argv:
        print(__doc__)
        return 2
    tocguid = urls.parse_seed(argv[0]).get("tocguid") or urls.extract_guid(argv[0])
    if not tocguid:
        print(f"could not find a tocguid in: {argv[0]}")
        return 2

    session = WlaSession(headless=False)
    try:
        if not session.is_authed() and not session.is_logged_in():
            session.wait_for_login()
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)

        guid = tocguid
        for level in range(5):
            print(f"\n{'='*70}\nLEVEL {level}: GET /api/v1/toc/{guid}")
            data = session.request_json(urls.build_toc_api_url(guid),
                                        referer=urls.build_toc_search_url(guid))
            (config.STATE_DIR / f"toc-drill-{level}.json").write_text(
                json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
            kids = _children(data)
            print(f"  node name : {data.get('name')!r}")
            print(f"  childCount: {data.get('childCount')}   childTocNodes: {len(kids)}")
            print(f"  node keys : {list(data.keys())}")
            if not kids:
                print("  (no childTocNodes — this node is a leaf)")
                print(f"  probe /documents/{guid}: {_probe_doc(session, guid)}")
                break
            c0 = kids[0]
            print(f"  --- first child (FULL) ---\n  {json.dumps(c0, ensure_ascii=False)}")
            child_guid = c0.get("tocGuid") or urls.extract_guid(json.dumps(c0))
            print(f"  probe /documents/{{tocGuid={child_guid}}}: "
                  f"{_probe_doc(session, child_guid)}")
            # probe every OTHER guid-looking value in the child as a document
            for k, v in c0.items():
                if k == "tocGuid" or not isinstance(v, str) or not _GUID.fullmatch(v):
                    continue
                print(f"  probe /documents/{{{k}={v}}}: {_probe_doc(session, v)}")
            guid = child_guid
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
