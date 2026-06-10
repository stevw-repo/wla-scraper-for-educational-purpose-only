"""Data model for one harvested Westlaw document (a TOC leaf, or a branch that
also carries content).

Westlaw GUIDs carry no positional code (unlike the Lexis base-26 nodeid), so
reading order comes from the TOC depth-first walk: each Document gets a monotonic
``ord``. ``hierarchy`` is the chain of ancestor branch labels from the publication
root down to (but not including) this node; ``chapter`` is the top-level branch
under the root — the natural per-row grouping for the UI and the manifest ``title``
column.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# number = an integer with optional dotted sub-levels and an optional letter suffix,
# followed by a dot: "1.", "8A.", "1.0.", "3.2.5.1." → captured without the trailing dot.
_NUM_HEAD_RE = re.compile(r"^\s*(\d+(?:\.\d+)*[A-Za-z]?)\.\s*(.+?)\s*$")


def split_number_heading(label: str) -> tuple[str, str]:
    """'1. Short title' -> ('1', 'Short title'); '1.0. The Criminal Justice System'
    -> ('1.0', 'The Criminal Justice System'); 'Planning Approvals' -> ('', 'Planning Approvals')."""
    m = _NUM_HEAD_RE.match(label or "")
    return (m.group(1), m.group(2)) if m else ("", (label or "").strip())


@dataclass
class Document:
    """A single harvested document. ``guid`` is the stable dedupe key."""

    guid: str                        # contentItem GUID ('I'+32hex) — harvested, never synthesised
    publication: str | None = None   # the work, e.g. "Companies Act"
    chapter: str | None = None       # top-level branch label (= manifest `title`)
    number: str = ""                 # leaf number, e.g. "1" / "8A"
    heading: str = ""                # leaf heading, e.g. "Short title"
    hierarchy: list[str] = field(default_factory=list)  # ancestor branch labels (root → parent)
    toc_guid: str | None = None      # the TOC node this leaf was found under
    source_url: str | None = None    # /document/{guid}
    ord: int = 0                     # depth-first sequence number (reading order)
    infotype: str | None = None      # e.g. "hk-commonlaw" (set after fetch)
    is_branch: bool = False          # had children in the TOC (may also be a document)
    chunks: int = 1                  # body chunk count (set after fetch; >1 → multi-chunk)

    @property
    def key(self) -> str:
        """Stable dedupe key."""
        return self.guid

    @property
    def label(self) -> str:
        """Human label for logs: 'number. heading' (or just heading)."""
        return f"{self.number}. {self.heading}".strip() if self.number else self.heading
