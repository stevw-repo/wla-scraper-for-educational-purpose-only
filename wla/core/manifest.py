"""SQLite manifest for resume + dedupe + provenance.

Operational state only (lives under ``.state/``, not in the corpus). Keyed by the
document GUID — the stable dedupe key. The ``record`` column holds the full JSON
record so the JSONL corpus is recompilable offline (``build``) after a partial run.

Schema matches the pre-provisioned ``.state/manifest.sqlite``: a ``documents``
table whose ``title`` column holds the chapter label (the per-row grouping) and
``ord`` the depth-first reading-order index.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .. import config
from .models import Document

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_guid   TEXT PRIMARY KEY,
    toc_guid   TEXT,
    title      TEXT,
    number     TEXT,
    heading    TEXT,
    ord        INTEGER,
    source_url TEXT,
    status     TEXT NOT NULL DEFAULT 'pending',   -- pending | done | failed
    record     TEXT,                               -- the full JSON record (source of truth)
    error      TEXT,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS ix_status ON documents(status);
CREATE INDEX IF NOT EXISTS ix_title  ON documents(title);
"""


class Manifest:
    def __init__(self, path: Path | None = None):
        self.path = path or config.MANIFEST_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)
        self.db.commit()

    # --- recording --------------------------------------------------------

    def record_harvested(self, doc: Document) -> None:
        """Insert a harvested document as pending. Updates metadata on conflict but
        never reverts a row already marked ``done`` (so resume is safe)."""
        self.db.execute(
            """INSERT INTO documents (doc_guid, toc_guid, title, number, heading,
                                      ord, source_url, status, updated_at)
               VALUES (?,?,?,?,?,?,?, 'pending', ?)
               ON CONFLICT(doc_guid) DO UPDATE SET
                   toc_guid=excluded.toc_guid, title=excluded.title,
                   number=excluded.number, heading=excluded.heading,
                   ord=excluded.ord, source_url=excluded.source_url
               WHERE documents.status != 'done'""",
            (doc.guid, doc.toc_guid, doc.chapter or doc.publication, doc.number,
             doc.heading, doc.ord, doc.source_url, time.time()),
        )
        self.db.commit()

    def mark_done(self, guid: str, record: dict | None = None) -> None:
        self.db.execute(
            "UPDATE documents SET status='done', record=?, error=NULL, updated_at=? "
            "WHERE doc_guid=?",
            (json.dumps(record, ensure_ascii=False) if record is not None else None,
             time.time(), guid),
        )
        self.db.commit()

    def mark_failed(self, guid: str, error: str) -> None:
        self.db.execute(
            "UPDATE documents SET status='failed', error=?, updated_at=? WHERE doc_guid=?",
            (error[:1000], time.time(), guid),
        )
        self.db.commit()

    # --- queries ----------------------------------------------------------

    def failed_guids(self) -> set[str]:
        rows = self.db.execute(
            "SELECT doc_guid FROM documents WHERE status='failed'"
        ).fetchall()
        return {r["doc_guid"] for r in rows}

    def done_records(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT record FROM documents WHERE status='done' AND record IS NOT NULL"
        ).fetchall()
        out: list[dict] = []
        for r in rows:
            try:
                out.append(json.loads(r["record"]))
            except (ValueError, TypeError):
                pass
        return out

    def is_done(self, guid: str) -> bool:
        row = self.db.execute(
            "SELECT status FROM documents WHERE doc_guid=?", (guid,)
        ).fetchone()
        return bool(row) and row["status"] == "done"

    def max_order(self) -> int:
        """Highest ``order`` across finished content records (0 if none). Lets a
        new scrape continue the global reading-order sequence rather than restart
        at 0 — keeping corpus order monotonic across per-chapter runs and resumes."""
        mx = 0
        for rec in self.done_records():
            o = rec.get("order")
            if isinstance(o, int) and o > mx:
                mx = o
        return mx

    def record_for(self, guid: str) -> dict | None:
        """The stored JSON record for one document (or None). Used on resume to
        re-expand an index node's children without re-fetching it."""
        row = self.db.execute(
            "SELECT record FROM documents WHERE doc_guid=?", (guid,)
        ).fetchone()
        if row and row["record"]:
            try:
                return json.loads(row["record"])
            except (ValueError, TypeError):
                return None
        return None

    def pending(self, title: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM documents WHERE status!='done'"
        args: tuple = ()
        if title:
            sql += " AND title=?"
            args = (title,)
        return self.db.execute(sql, args).fetchall()

    def counts(self) -> dict[str, int]:
        rows = self.db.execute(
            "SELECT status, COUNT(*) n FROM documents GROUP BY status"
        ).fetchall()
        return {r["status"]: r["n"] for r in rows}

    def title_counts(self) -> dict[str, dict]:
        """Per-chapter ``{done, failed, pending, total}`` (keyed by the ``title`` column)."""
        rows = self.db.execute(
            "SELECT title, status, COUNT(*) n FROM documents GROUP BY title, status"
        ).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            d = out.setdefault(r["title"] or "Unknown",
                               {"done": 0, "failed": 0, "pending": 0, "total": 0})
            d[r["status"]] = d.get(r["status"], 0) + r["n"]
            d["total"] += r["n"]
        return out

    def close(self) -> None:
        self.db.close()
