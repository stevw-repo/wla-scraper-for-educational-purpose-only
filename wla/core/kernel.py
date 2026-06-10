"""Microkernel: owns the single shared session and a plugin registry.

The session is created lazily so offline components (urls, models, manifest,
parser, writer, jwt) can be imported and tested without Playwright installed.
"""

from __future__ import annotations


class Kernel:
    def __init__(self, session=None):
        self._session = session
        self._plugins: dict[str, object] = {}

    @property
    def session(self):
        """The one shared WlaSession; built on first use (lazy Playwright import)."""
        if self._session is None:
            from .session import WlaSession
            self._session = WlaSession()
        return self._session

    def register(self, name: str, plugin) -> "Kernel":
        plugin.kernel = self
        self._plugins[name] = plugin
        return self

    def get(self, name: str):
        return self._plugins.get(name)

    def __getitem__(self, name: str):
        return self._plugins[name]

    def close(self):
        if self._session is not None:
            self._session.close()


def create_default_kernel(session=None) -> Kernel:
    """Register the standard plugins. Imported lazily to keep optional deps
    (Playwright, bs4, markdownify) off the import path for offline tools."""
    from ..plugins.auth import AuthPlugin
    from ..plugins.toc import TocCrawler
    from ..plugins.content import ContentFetcher
    from ..plugins.parser import DocumentParser
    from ..plugins.writer import Output
    from ..plugins.runner import Runner

    kernel = Kernel(session=session)
    kernel.register("auth", AuthPlugin())
    kernel.register("toc", TocCrawler())
    kernel.register("content", ContentFetcher())
    kernel.register("parser", DocumentParser())
    kernel.register("writer", Output())
    kernel.register("runner", Runner())
    return kernel
