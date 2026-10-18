"""Turn HTML into normalized visible text.

Only what a reader would see is kept: scripts, styles, comments, hidden
elements and markup are dropped, and whitespace is normalized. This is what
makes the comparison immune to build-tool churn such as reordered CSS rules,
regenerated class names or changing comments.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import PreformattedString

REMOVE_TAGS = [
    "script", "style", "noscript", "template", "head", "meta", "link",
    "svg", "canvas", "iframe", "object", "embed", "audio", "video", "source",
]

BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "body", "caption", "dd", "details",
    "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "html", "li", "main",
    "nav", "ol", "option", "p", "pre", "section", "summary", "table", "tbody", "tfoot",
    "thead", "title", "tr", "ul",
}
CELL_TAGS = {"td", "th"}

_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_WS_RE = re.compile(r"\s+")
_INVISIBLE_RE = re.compile("[​‌‍⁠﻿­]")


class ExtractError(Exception):
    pass


def _is_hidden(tag: Tag) -> bool:
    if tag.attrs is None:
        return False
    if tag.has_attr("hidden") or tag.get("aria-hidden") == "true":
        return True
    if tag.name == "input" and str(tag.get("type", "")).lower() == "hidden":
        return True
    style = tag.get("style")
    return bool(style and _HIDDEN_STYLE_RE.search(str(style)))


def _clean(root: Tag) -> None:
    for el in root.find_all(REMOVE_TAGS):
        if not el.decomposed:
            el.decompose()
    for el in root.find_all(_is_hidden):
        if not el.decomposed:
            el.decompose()
    # Comments, CDATA, doctype, processing instructions.
    for s in root.find_all(string=lambda s: isinstance(s, PreformattedString)):
        s.extract()


def _walk(node: Tag, out: list[str]) -> None:
    for child in node.children:
        if isinstance(child, NavigableString):
            if not isinstance(child, PreformattedString):
                out.append(str(child))
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name
        if name == "br":
            out.append("\n")
            continue
        if name == "img":
            continue
        sep = "\n" if name in BLOCK_TAGS else " " if name in CELL_TAGS else ""
        out.append(sep)
        _walk(child, out)
        out.append(sep)


def normalize(text: str) -> str:
    text = _INVISIBLE_RE.sub("", text)
    lines = (_WS_RE.sub(" ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def element_text(el: Tag) -> str:
    out: list[str] = []
    _walk(el, out)
    return normalize("".join(out))


def extract_text(html: str | bytes, selector: str | None = None, rendered: bool = False) -> str:
    """Return the normalized visible text of the page, or of the elements matching selector."""
    soup = BeautifulSoup(html, "lxml")
    if selector:
        matches = soup.select(selector)
        if not matches:
            raise ExtractError(f"selector {selector!r} matched no elements")
        parts = []
        for el in matches:
            if el.decomposed:  # nested inside an earlier match that was cleaned
                continue
            _clean(el)
            parts.append(element_text(el))
        text = "\n".join(p for p in parts if p)
        if not text:
            raise ExtractError(f"selector {selector!r} matched {len(matches)} element(s) but they contain no visible text")
        return text

    root = soup.body or soup
    _clean(root)
    text = element_text(root)
    if not text:
        hint = ("content may load late; add a 'selector' to wait for, or 'wait: 3s'" if rendered
                else "if the content is loaded by JavaScript, set 'render: true'")
        raise ExtractError(f"page has no visible text ({hint})")
    return text
