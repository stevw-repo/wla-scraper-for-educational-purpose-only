"""Typed errors so the orchestrator can react precisely (re-auth vs skip vs stop)."""


class WlaError(Exception):
    """Base for all scraper errors."""


class SessionExpired(WlaError):
    """Auth is dead (login redirect, 401/403, or a locally-detected token expiry).

    Orchestrator re-authenticates (cheap token re-mint, or interactive re-login)
    then retries the failed unit once.
    """


class BlockedError(WlaError):
    """A bot-management / rate-limit challenge was detected. Stop immediately."""


class ContentNotFound(WlaError):
    """The API returned no usable content (transient, or a genuinely empty doc)."""


class NotFound(ContentNotFound):
    """A definitive HTTP 404. For a TOC *branch* (container) node this is benign —
    the node has children but no document of its own — and is skipped, not failed.
    For a leaf it is a real failure."""


class ParseError(WlaError):
    """A document was fetched but could not be parsed into structured Markdown."""
