"""Parse one Westlaw document's JSON into structured Markdown.

The API returns ``fulltext`` as a JSON *string* → ``{version, header, body,
relatedInfo, footnotes?}`` where ``header``/``body``/``footnotes`` are HTML.
Output Markdown::

    # <heading>

    **1.010**

    <body commentary, inline [^n] footnote markers exactly in place>

    [^1]: <footnote text>

Inline ``<fnote type="popup">`` markers are swapped for a private ``{FN-n}`` token
*before* markdownify (so its escaping can't mangle them) and restored to ``[^n]``
in post-processing — the same trick the Lexis parser uses. Footnote definitions
come from the separate ``footnotes`` HTML block (``<fnote type="footnotes">`` +
``<span class="fnbody">``), falling back to the inline popup text.
"""

from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter

from .. import config
from ..core import urls
from ..core.exceptions import ParseError
from .base import Plugin

_PLACEHOLDER_RE = re.compile(r"\{FN-([^}]+)\}")
_HSPACE = r"[^\S\n]"                      # horizontal whitespace incl. nbsp, not newline
_HSPACE_RE = re.compile(_HSPACE + r"+")
_MULTINL_RE = re.compile(r"\n{3,}")

_MD_OPTS = dict(
    heading_style=config.MD_HEADING_STYLE,
    escape_asterisks=False,
    escape_underscores=False,
    escape_misc=False,
    strip=["script", "style"],
)


def _md(node) -> str:
    return MarkdownConverter(**_MD_OPTS).convert(str(node))


class DocumentParser(Plugin):
    # --- public API -------------------------------------------------------

    def parse_structured(self, doc_json: dict) -> dict:
        """Parse a raw document dict into a structured record fragment."""
        ft, meta = self._unwrap(doc_json)
        header_html = ft.get("header") or ""
        body_html = ft.get("body") or ""
        footnotes_html = ft.get("footnotes")

        header_soup = BeautifulSoup(header_html, "lxml")
        publication, chapter, heading, hierarchy = self._headings(
            header_soup, doc_json, meta
        )
        prev_guid, next_guid = self._nav_guids(header_soup)

        body_md, para_numbers, inline_defs, contents_links = \
            self._body_to_markdown(body_html)
        footnotes = self._footnotes(footnotes_html, inline_defs)

        return {
            "publication": publication,
            "chapter": chapter,
            "heading": heading,
            "hierarchy": hierarchy,
            "breadcrumb_titles": self._additional_titles(meta),
            "body_markdown": body_md,
            "footnotes": footnotes,
            "contents_links": contents_links,
            "paragraph_numbers": para_numbers,
            "prev_guid": prev_guid,
            "next_guid": next_guid,
            "infotype": doc_json.get("infotype"),
            "docguid": doc_json.get("docguid") or urls.extract_guid(
                doc_json.get("docguid") or ""),
            "chunks": doc_json.get("chunks") or 1,
            "is_legislation": not footnotes and not para_numbers,
        }

    def parse(self, doc_json: dict) -> str:
        """Assemble a standalone Markdown document (heading + body + [^n]: defs).
        Thin wrapper used by the offline check harness."""
        r = self.parse_structured(doc_json)
        return self._assemble(r["heading"], r["body_markdown"],
                              list(r["footnotes"].items()))

    # --- unwrap -----------------------------------------------------------

    def _unwrap(self, doc_json: dict) -> tuple[dict, dict]:
        ft_raw = doc_json.get("fulltext")
        if isinstance(ft_raw, str):
            try:
                ft = json.loads(ft_raw)
            except (ValueError, TypeError) as exc:
                raise ParseError(f"unparseable fulltext: {exc}") from exc
        elif isinstance(ft_raw, dict):
            ft = ft_raw
        else:
            raise ParseError("document has no fulltext")
        meta_raw = doc_json.get("metadata")
        meta: dict = {}
        if isinstance(meta_raw, str):
            try:
                meta = json.loads(meta_raw)
            except (ValueError, TypeError):
                meta = {}
        elif isinstance(meta_raw, dict):
            meta = meta_raw
        return ft, meta

    # --- headings / hierarchy --------------------------------------------

    def _headings(self, header_soup, doc_json, meta) -> tuple:
        h = {tag: self._clean(header_soup.find(tag)) for tag in ("h1", "h2", "h3", "h4")}
        publication = h["h1"] or None
        chapter = h["h2"] or self._meta_desc(meta, "breadcrumbTitle") or None
        heading = (
            self._clean_text(doc_json.get("cite"))
            or self._meta_desc(meta, "link")
            or h["h4"] or h["h3"] or ""
        )
        # intermediate group labels between chapter and heading
        hierarchy = [x for x in (h["h2"], h["h3"], h["h4"])
                     if x and x != chapter and x != heading]
        # de-dup while preserving order
        seen, ordered = set(), []
        for x in hierarchy:
            if x not in seen:
                seen.add(x)
                ordered.append(x)
        return publication, chapter, heading, ordered

    @staticmethod
    def _meta_desc(meta: dict, key: str) -> str:
        node = meta.get(key) if isinstance(meta, dict) else None
        if isinstance(node, dict):
            d = node.get("description")
            return d.strip() if isinstance(d, str) else ""
        return ""

    @staticmethod
    def _additional_titles(meta: dict) -> list[str]:
        v = meta.get("additionalTitles") if isinstance(meta, dict) else None
        return [s.strip() for s in v if isinstance(s, str) and s.strip()] \
            if isinstance(v, list) else []

    def _nav_guids(self, header_soup) -> tuple[str | None, str | None]:
        prev = next_ = None
        for x in header_soup.select(config.SEL_XREF):
            tu = x.get("tuuid")
            if not tu:
                continue
            if x.select_one(config.SEL_NAV_PREV_ICON):
                prev = urls.extract_guid(tu) or tu
            elif x.select_one(config.SEL_NAV_NEXT_ICON):
                next_ = urls.extract_guid(tu) or tu
        return prev, next_

    # --- body -------------------------------------------------------------

    def _body_to_markdown(self, body_html: str):
        soup = BeautifulSoup(body_html or "", "lxml")
        self._strip_nav(soup)
        for el in soup.select("script, style, noscript"):
            el.decompose()

        # contents links FIRST (capture + remove the aoc list, so it never becomes
        # body text). Remaining <xref>s are inline citations/cross-refs → text.
        contents_links = self._extract_contents_links(soup)
        inline_defs = self._swap_inline_footnotes(soup)
        para_numbers = self._handle_para_numbers(soup)
        self._handle_xrefs(soup)
        self._normalize_emphasis(soup)

        body_md = self._postprocess(_md(soup))
        return body_md, para_numbers, inline_defs, contents_links

    def _extract_contents_links(self, soup) -> list[dict]:
        """Extract structural "anchor of contents" section links — ``<xref tuuid>``
        inside a ``p.aoc-N`` (or any ancestor whose class starts with ``aoc``) — and
        remove them from the body. These point to the document's child SECTION docs
        (the real content, one level below in the doc-link tree). Returns ordered
        ``[{guid, title, level}]``. Inline citations (xref inside ``fnote``) and nav
        (xref inside ``p.text-center``) are NOT contents links and are left in place.
        """
        links: list[dict] = []
        to_remove = []
        for x in soup.find_all(config.SEL_XREF):
            tu = x.get("tuuid")
            if not tu:
                continue
            aoc = None
            level = 1
            for anc in x.parents:
                hit = next((c for c in (anc.get("class") or [])
                            if c.lower().startswith("aoc")), None)
                if hit:
                    aoc = anc
                    m = re.search(r"(\d+)", hit)
                    level = int(m.group(1)) if m else 1
                    break
            if aoc is None:
                continue
            links.append({"guid": urls.extract_guid(tu) or tu,
                          "title": x.get_text(" ", strip=True), "level": level})
            to_remove.append(aoc)
        for el in to_remove:
            try:
                el.decompose()
            except Exception:
                pass
        return links

    def _strip_nav(self, soup) -> None:
        if not config.STRIP_NAV:
            return
        for p in soup.select(config.SEL_NAV_BLOCK):
            if p.select_one(config.SEL_NAV_PREV_ICON) or p.select_one(config.SEL_NAV_NEXT_ICON):
                p.decompose()

    def _swap_inline_footnotes(self, soup) -> dict[str, str]:
        """Replace each inline <fnote> marker with a {FN-n} token; return the inline
        text as a fallback definition map."""
        inline: dict[str, str] = {}
        for fn in soup.select(config.SEL_FNOTE_INLINE):
            n = (fn.get("id") or "").strip()
            text = fn.get_text(" ", strip=True)
            if n and text:
                inline[n] = text
            fn.replace_with(f"{{FN-{n}}}" if n else "")
        # also catch any remaining <fnote> not matching the type selector
        for fn in soup.find_all("fnote"):
            n = (fn.get("id") or "").strip()
            text = fn.get_text(" ", strip=True)
            if text and n and n not in inline:
                inline[n] = text
            fn.replace_with(f"{{FN-{n}}}" if n else "")
        return inline

    def _handle_para_numbers(self, soup) -> list[str]:
        nums: list[str] = []
        for h6 in soup.select(config.SEL_PARA_NUMBER):
            num = h6.get_text(" ", strip=True)
            if num:
                nums.append(num)
            if config.WLA_PARANUM_STYLE == "drop" or not num:
                h6.decompose()
            elif config.WLA_PARANUM_STYLE == "heading":
                pass  # keep <h6> → markdownify emits '###### num'
            else:  # "bold" → own paragraph **num**
                p = soup.new_tag("p")
                strong = soup.new_tag("strong")
                strong.string = num
                p.append(strong)
                h6.replace_with(p)
        return nums

    def _handle_xrefs(self, soup) -> None:
        for x in soup.select(config.SEL_XREF):
            if config.RELINK_CROSSREFS:
                continue  # (future) map tuuid → local source_url
            x.unwrap()  # keep cross-reference text, drop the link wrapper

    def _normalize_emphasis(self, soup) -> None:
        for el in soup.find_all("b"):
            el.name = "strong"
        for el in soup.find_all("i"):
            el.name = "em"

    # --- footnotes --------------------------------------------------------

    def _footnotes(self, footnotes_html, inline_defs: dict[str, str]) -> dict[str, str]:
        if footnotes_html and config.PREFER_FOOTNOTE_BLOCK:
            block = self._footnotes_from_block(footnotes_html)
            if block:
                return block
        if footnotes_html:
            block = self._footnotes_from_block(footnotes_html)
            if block:
                return block
        # fallback: inline popup text captured during the token swap
        return {n: self._postprocess(t) for n, t in inline_defs.items()}

    def _footnotes_from_block(self, footnotes_html: str) -> dict[str, str]:
        soup = BeautifulSoup(footnotes_html, "lxml")
        out: dict[str, str] = {}
        for fn in soup.select(config.SEL_FNOTE_DEF):
            n = (fn.get("id") or "").strip()
            body = fn.find_next_sibling(
                lambda t: t.name == "span" and "fnbody" in (t.get("class") or [])
            )
            if body is None:
                body = fn.find_next_sibling("span")
            if not n:
                continue
            for a in (body.select("a") if body else []):
                a.unwrap()
            text = self._postprocess(_md(body)).strip() if body else ""
            out[n] = text
        return out

    # --- text tidy / assembly --------------------------------------------

    def _postprocess(self, text: str) -> str:
        text = _PLACEHOLDER_RE.sub(r"[^\1]", text)
        text = re.sub(_HSPACE + r"+(\[\^[^\]]+\])", r"\1", text)         # attach to word
        text = re.sub(r"(\[\^[^\]]+\])" + _HSPACE + r"+([,.;:)\]])", r"\1\2", text)
        text = re.sub(_HSPACE + r"*\n" + _HSPACE + r"*", "\n", text)
        text = _HSPACE_RE.sub(" ", text)
        text = _MULTINL_RE.sub("\n\n", text)
        return text.strip()

    def _assemble(self, heading, body_md, footnotes) -> str:
        parts: list[str] = []
        if heading:
            parts.append(f"# {heading.strip()}")
        if body_md:
            parts.append(body_md)
        if footnotes:
            parts.append("\n".join(f"[^{n}]: {t}" for n, t in footnotes))
        return "\n\n".join(parts).rstrip() + "\n"

    # --- small helpers ----------------------------------------------------

    @staticmethod
    def _clean(el) -> str:
        return DocumentParser._clean_text(el.get_text(" ", strip=True)) if el else ""

    @staticmethod
    def _clean_text(s) -> str:
        if not isinstance(s, str):
            return ""
        return _HSPACE_RE.sub(" ", s).strip()
