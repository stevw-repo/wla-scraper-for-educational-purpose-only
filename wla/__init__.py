"""wla — a Westlaw Asia (launch.westlawasia.com) scraper.

Turns a publication's table of contents into a clean Markdown/JSONL corpus for
personal study / LLM-RAG use. Accessed through HKU Library SSO (Thomson Reuters
OnePass + SAML); a persistent Playwright browser carries the session and the
short-lived ``x-umu-token`` is replayed on the JSON API.

Architecture mirrors the prior Lexis ``lex`` scraper: a microkernel owns one
shared :class:`~wla.core.session.WlaSession`; plugins (auth, toc, content, parser,
writer, runner) reach the network only through it. Offline components (urls,
models, manifest, parser, writer, jwt) import without Playwright.
"""

__version__ = "0.1.0"
