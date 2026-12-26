#!/usr/bin/env python3
"""Blog cards and feed items show the text of their page, escaped once
(ops FIX-BLOG-UEBERSICHT-1223).

Until 24.12.2026 scripts/generate_blog_index.py escaped the raw value of the
meta tag, which is escaped already. The card of the prediction guide showed
"net P&amp;L" as visible text on https://moltrust.ch/blog/.

Read from the web root, with an HTML parser of its own, so a fault in the
generator's reading does not repeat itself here:

  card  title and description are what a browser reads from the page: og:title
        (or <title>) and og:description (or the description tag). A description
        cut by the generator ends in "..." and is the beginning of the page's.
  feed  no title or description still holds a character reference after it has
        been decoded once. The wording itself may differ from the page: existing
        feed items stay as published (moltrust-web scripts/generate_feed.py).

A card for a page that only redirects is a problem of its own: the page has no
title, so the card shows the file name (ops FIX-BLOG-STUB-KARTE-1224).

Last line is BLOG TEXT MATCHES ITS PAGES, or the number of problems.
Exit 0, 1, and 2 when a file cannot be read or holds no card or item.
"""
from __future__ import annotations

import html
import pathlib
import re
import sys
from html.parser import HTMLParser

BLOG = pathlib.Path("/var/www/html/blog")
SUFFIX = " — MolTrust Blog"
REFERENCE = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z][a-z0-9]*);", re.I)
ITEM = re.compile(r"<item>(.*?)</item>", re.S)


class Page(HTMLParser):
    """Title and description of a post, as a browser reads them."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self.stub = False
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title" and not self.title:
            self._in_title = True
        if tag != "meta":
            return
        if (a.get("http-equiv") or "").lower() == "refresh":
            self.stub = True
        key = a.get("property") or a.get("name")
        if key and a.get("content"):
            self.meta.setdefault(key, a["content"])

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data

    def texts(self) -> tuple[str, str]:
        title = (self.meta.get("og:title") or self.meta.get("title")
                 or self.title.replace(SUFFIX, ""))
        return title, self.meta.get("og:description") or self.meta.get("description") or ""


class Cards(HTMLParser):
    """(file name, title, description) of every card, as shown."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[tuple[str, str, str]] = []
        self._href = ""
        self._card = False
        self._field = ""
        self._text: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a":
            self._href = a.get("href") or ""
        elif tag == "article" and "post-card" in (a.get("class") or "").split():
            self._card, self._text = True, {"h2": "", "p": ""}
        elif self._card and tag in self._text:
            self._field = tag

    def handle_endtag(self, tag):
        if tag == self._field:
            self._field = ""
        elif tag == "article" and self._card:
            self._card = False
            self.cards.append((self._href.rsplit("/", 1)[-1],
                               self._text["h2"], self._text["p"]))

    def handle_data(self, data):
        if self._card and self._field:
            self._text[self._field] += data


def _norm(text: str) -> str:
    return " ".join(text.split())


def _parse(parser, path: pathlib.Path):
    parser.feed(path.read_text(encoding="utf-8", errors="replace"))
    parser.close()
    return parser


def judge_card(title: str, desc: str, page_title: str, page_desc: str) -> list[str]:
    title, desc, page_title, page_desc = map(_norm, (title, desc, page_title, page_desc))
    out = []
    if title != page_title:
        out.append(f"title is {title!r}, the page says {page_title!r}")
    cut = desc.endswith("...") and page_desc.startswith(desc[:-3])
    if desc != page_desc and not cut:
        out.append(f"description is {desc!r}, the page says {page_desc!r}")
    return out


def check_cards(blog: pathlib.Path) -> tuple[list[str], int, int]:
    """(problems, cards compared, cards of redirect stubs)."""
    problems, compared, stubs = [], 0, 0
    for name, title, desc in _parse(Cards(), blog / "index.html").cards:
        page = _parse(Page(), blog / name)
        if page.stub:
            stubs += 1
            problems.append(f"card {name}: the page only redirects")
            continue
        compared += 1
        problems += [f"card {name}: {p}" for p in judge_card(title, desc, *page.texts())]
    return problems, compared, stubs


def check_feed(text: str) -> tuple[list[str], int]:
    """(problems, items)."""
    problems, items = [], ITEM.findall(text)
    for item in items:
        fields = {}
        for field in ("link", "title", "description"):
            m = re.search(rf"<{field}>(.*?)</{field}>", item, re.S)
            fields[field] = html.unescape(m.group(1)).strip() if m else ""
        name = fields["link"].rsplit("/", 1)[-1]
        for field in ("title", "description"):
            m = REFERENCE.search(fields[field])
            if m:
                problems.append(f"feed {name}: {field} shows {m.group(0)}")
    return problems, len(items)


def main(blog: pathlib.Path = BLOG) -> int:
    try:
        problems, cards, stubs = check_cards(blog)
        feed_problems, items = check_feed(
            (blog / "feed.xml").read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    if not cards or not items:
        print(f"UNREADABLE: {cards} cards, {items} feed items")
        return 2
    problems += feed_problems
    for p in problems:
        print(f"  {p}")
    print(f"{cards} cards, {stubs} redirect stubs, {items} feed items")
    print(len(problems) if problems else "BLOG TEXT MATCHES ITS PAGES")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else BLOG))
