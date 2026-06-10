"""Command-line interface.

    python -m wla login
    python -m wla crawl-toc "https://launch.westlawasia.com/search?tocguid=I..."
    python -m wla extract --seed "https://launch.westlawasia.com/search?tocguid=I..."
    python -m wla extract --seeds seeds.txt
    python -m wla status
    python -m wla build
    python -m wla serve
"""

from __future__ import annotations

import argparse
from pathlib import Path

from . import config
from .core.kernel import create_default_kernel
from .core.manifest import Manifest


def read_seeds(path: str | Path) -> list[tuple[str | None, str]]:
    """seeds.txt lines: ``Label | URL`` or just ``URL`` (a ?tocguid= URL or GUID).
    Blank lines and lines starting with '#' are ignored."""
    seeds: list[tuple[str | None, str]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 1:
            seeds.append((None, parts[0]))
        else:
            seeds.append((parts[0], parts[1]))
    return seeds


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wla",
        description="Extract Westlaw Asia publications into a Markdown/JSONL corpus.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("login", help="Open the browser and wait for interactive HKU login")

    pc = sub.add_parser("crawl-toc", help="Walk a publication's TOC and list documents")
    pc.add_argument("seed", help="The publication's TOC URL (…/search?tocguid=…) or GUID")
    pc.add_argument("--title", default=None, help="Publication name override (optional)")

    pe = sub.add_parser("extract", help="Crawl + fetch + parse + write the JSONL corpus")
    pe.add_argument("--seed", help="A publication TOC URL/GUID (one publication)")
    pe.add_argument("--title", default=None)
    pe.add_argument("--seeds", help="Path to a seeds.txt (defaults to ./seeds.txt)")
    pe.add_argument("--headless", action="store_true",
                    help="Run Chromium headless (only after a profile is logged in)")

    pr = sub.add_parser("retry", help="Re-attempt only the documents that previously failed")
    pr.add_argument("--seed")
    pr.add_argument("--title", default=None)
    pr.add_argument("--seeds")
    pr.add_argument("--headless", action="store_true")

    sub.add_parser("status", help="Show manifest counts (done / pending / failed)")
    sub.add_parser("build", help="Rebuild the JSONL corpus from the manifest (no network)")
    psv = sub.add_parser("serve", help="Launch the local web UI in your browser")
    psv.add_argument("--host", default="127.0.0.1")
    psv.add_argument("--port", type=int, default=8765)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if args.cmd == "status":
        print(Manifest().counts())
        return 0

    if args.cmd == "build":
        from .plugins.writer import Output
        print(Output().compile_jsonl(Manifest().done_records()))
        return 0

    if args.cmd == "serve":
        from .web.server import serve
        serve(host=args.host, port=args.port)
        return 0

    from .core.session import WlaSession
    from .plugins.writer import slug

    session = WlaSession(headless=getattr(args, "headless", False))
    kernel = create_default_kernel(session=session)
    try:
        if args.cmd == "login":
            session.wait_for_login()
            print("Profile saved at", config.PROFILE_DIR)
        elif args.cmd == "crawl-toc":
            kernel["auth"].ensure_logged_in()
            dump = config.STATE_DIR / f"toc_summary-{slug(args.title or 'publication')}.txt"
            print("[toc] walking (lazy, ~2–4s/node — one line per document found) …\n")

            def _show(d):
                crumb = " / ".join(d.hierarchy)
                print(f"{d.ord:>5}  {d.guid}  [{crumb}] :: {d.label}")

            docs = kernel["toc"].harvest(args.seed, args.title, dump_path=dump,
                                         on_node=_show)
            pub = kernel["toc"].publication or args.title or "?"
            print(f"\n{len(docs)} documents in “{pub}”  (summary -> {dump})")
            if not docs:
                print("\n[!] No documents harvested — check the seed tocguid URL, that "
                      "login succeeded, and (if using the API) that nodes_from_toc is "
                      "pinned to the real /api/v1/toc shape. Send me the terminal output.")
        elif args.cmd in ("extract", "retry"):
            only_failed = args.cmd == "retry"
            if args.seed:
                kernel["runner"].run_publication(args.seed, args.title,
                                                 only_failed=only_failed)
            else:
                seeds_path = args.seeds or config.SEEDS_FILE
                if not Path(seeds_path).exists():
                    raise SystemExit(f"no --seed and no seeds file at {seeds_path}")
                kernel["runner"].run_seeds(read_seeds(seeds_path), only_failed=only_failed)
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
