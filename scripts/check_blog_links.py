#!/usr/bin/env python3
"""Every blog card and feed item leads to the post it names
(ops FIX-BLOG-UMLEITUNG-KARTE-1224).

The card "Two of Three: ..." linked rsac-2026-gaps.html. nginx answered 301 to
rsac-2026-three-gaps.html, and that page carried the article of a third post,
hardening-the-moltrust-trust-stack.html. The files in the web root show neither
the redirect nor a wrong article, so this check asks the public address.

Reads https://moltrust.ch/blog/ and /blog/feed.xml, then asks every address they
list once with GET, redirects not followed:

  - 3xx, or a page with a refresh tag, is a problem: the reader lands elsewhere;
  - 404 and 410 are a problem: the page is gone;
  - two listed addresses with the same <h1> are a problem: one of them shows the
    article of the other;
  - anything else but 200, no answer included, is asked a second time and is then
    UNREADABLE.

Last line is BLOG LINKS LEAD TO THEIR POSTS, the number of problems, or
UNREADABLE. Exit 0, 1, 2.
"""
from __future__ import annotations

import html
import os
import re
import sys
import time
from urllib.parse import urljoin

import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from scripts.check_blog_index_text import ITEM, Page  # noqa: E402

INDEX = "https://moltrust.ch/blog/"
FEED = "https://moltrust.ch/blog/feed.xml"
CARD = re.compile(r'<a\s[^>]*href="([^"]+)"[^>]*>\s*<article\b[^>]*\bpost-card\b')
LINK = re.compile(r"<link>\s*([^<\s]+)\s*</link>")
GONE = (404, 410)

Answer = tuple      # (status or name of the error, Location, body)


class Post(Page):
    """A page with its first <h1>."""

    def __init__(self) -> None:
        super().__init__()
        self.h1 = ""
        self._h1 = 0        # 0 before, 1 inside, 2 after

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == "h1" and self._h1 == 0:
            self._h1 = 1
        elif tag == "br" and self._h1 == 1:
            self.h1 += " "

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == "h1" and self._h1 == 1:
            self._h1 = 2

    def handle_data(self, data):
        super().handle_data(data)
        if self._h1 == 1:
            self.h1 += data


def ask(url: str) -> Answer:
    try:
        r = httpx.get(url, follow_redirects=False, timeout=20,
                      headers={"User-Agent": "MolTrust-Selftest/1.0"})
        return r.status_code, r.headers.get("location", ""), r.text
    except httpx.HTTPError as exc:
        return type(exc).__name__, "", ""


def settled(status: int | str) -> bool:
    return isinstance(status, int) and (200 <= status < 400 or status in GONE)


def listed(index: str, feed: str) -> dict[str, str]:
    """address -> where it is listed: "card", "feed" or "card and feed"."""
    cards = [urljoin(INDEX, html.unescape(h)) for h in CARD.findall(index)]
    items = [html.unescape(u) for item in ITEM.findall(feed) for u in LINK.findall(item)]
    if not cards or not items:
        return {}
    out = dict.fromkeys(cards, "card")
    for url in items:
        out[url] = "card and feed" if out.get(url, "feed") != "feed" else "feed"
    return out


def main(asker=ask, pause: float = 5) -> int:
    def get(url: str) -> Answer:
        answer = asker(url)
        if not settled(answer[0]):
            time.sleep(pause)
            answer = asker(url)
        return answer

    index, feed = get(INDEX), get(FEED)
    for url, answer in ((INDEX, index), (FEED, feed)):
        if answer[0] != 200:
            print(f"UNREADABLE: {url}: {answer[0]}")
            return 2
    where = listed(index[2], feed[2])
    if not where:
        print("UNREADABLE: no card on the index or no item in the feed")
        return 2

    problems, unread = [], []
    articles: dict[str, str] = {}
    for url, place in where.items():
        status, location, body = get(url)
        line = f"{place} {url}"
        if status in GONE:
            problems.append(f"{line}: {status}, the page is gone")
        elif isinstance(status, int) and 300 <= status < 400:
            problems.append(f"{line}: {status} to {location or 'nowhere'}")
        elif status != 200:
            unread.append(f"UNREADABLE: {line}: {status}")
        else:
            page = Post()
            page.feed(body)
            page.close()
            if page.stub:
                problems.append(f"{line}: the page only redirects")
                continue
            h1 = " ".join(page.h1.split())
            if h1 and h1 in articles:
                problems.append(f"{line}: shows the article of {articles[h1]} ({h1!r})")
            elif h1:
                articles[h1] = url
    for text in problems + unread:
        print(text)
    print(f"{len(where)} addresses asked")
    if problems:
        print(f"{len(problems)} problems")
        return 1
    if unread:
        print(f"UNREADABLE: {len(unread)} addresses")
        return 2
    print("BLOG LINKS LEAD TO THEIR POSTS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
