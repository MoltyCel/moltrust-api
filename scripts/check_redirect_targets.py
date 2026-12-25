#!/usr/bin/env python3
"""Every address nginx redirects to still has a page (ops SMITHERY-KURZLINK-1223).

moltrust.ch/smithery sent visitors to our listing on smithery.ai. The listing was
removed and the redirect kept answering 301, to a page that answers 404.

Reads what nginx reads (scripts/nginx_state.py) and takes every
`return 301|302|303|307|308 https://...;` whose target is written out. A target
with a variable in it ($host, $request_uri) has no single address to ask and is
left out. Each target is asked once with GET, redirects followed:

  - 2xx is fine;
  - 404 and 410 are a problem: the page is gone;
  - 401, 403 and 429 say that the site turns this check away, not that the page
    is gone: a HINWEIS line;
  - anything else, no answer included, is asked a second time and is then
    UNREADABLE.

--pending PATH=DATE names a redirect whose change is a manual step on the server:
until that day its missing page is a HINWEIS line and not a problem.

Last line is REDIRECT TARGETS AS EXPECTED, the number of problems, or UNREADABLE.
Exit 0, 1, 2.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import time

import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from scripts import nginx_state  # noqa: E402

GONE = (404, 410)
TURNED_AWAY = (401, 403, 429)
# A comment starts at a # that begins a word; the # of a URL fragment does not.
COMMENT = re.compile(r"(?:^|(?<=[\s;{}]))#[^\n]*", re.M)
TOKEN = re.compile(
    r"\blocation\s+(?:(?:=|~\*?|\^~)\s*)?(?P<path>[^\s{]+)\s*\{"
    r"|\breturn\s+30[12378]\s+[\"']?(?P<url>https?://[^\s;\"']+)[\"']?\s*;")


def redirects(text: str) -> list[tuple[str, str]]:
    """(location, target) of every redirect with a written-out target."""
    out, path = [], "?"
    for m in TOKEN.finditer(COMMENT.sub("", text)):
        if m["path"]:
            path = m["path"]
        elif "$" not in m["url"]:
            out.append((path, m["url"]))
    return out


def ask(url: str) -> int | str:
    """The final status, or the name of the error."""
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=20,
                          headers={"User-Agent": "MolTrust-Selftest/1.0"}) as r:
            return r.status_code
    except httpx.HTTPError as exc:
        return type(exc).__name__


def settled(answer: int | str) -> bool:
    return isinstance(answer, int) and (
        200 <= answer < 300 or answer in GONE or answer in TURNED_AWAY)


def pending(value: str) -> tuple[str, dt.date]:
    path, _, day = value.partition("=")
    return path, dt.date.fromisoformat(day)


def main(argv=None, today: dt.date | None = None, asker=ask, pause: float = 5) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--etc", default=nginx_state.ETC)
    ap.add_argument("--pending", type=pending, action="append", default=[],
                    metavar="PATH=YYYY-MM-DD")
    args = ap.parse_args(argv)
    today = today or dt.datetime.now(dt.timezone.utc).date()
    excused = {path: day for path, day in args.pending if today <= day}

    found: dict[tuple[str, str], None] = {}
    try:
        for name in nginx_state.read_files(args.etc):
            with open(name, encoding="utf-8", errors="replace") as fh:
                found.update(dict.fromkeys(redirects(fh.read())))
    except OSError as exc:
        print(f"UNREADABLE: {exc}")
        return 2
    if not found:
        print(f"UNREADABLE: no redirect with a written-out target under {args.etc}")
        return 2

    problems, unread = [], []
    answers: dict[str, int | str] = {}
    for path, url in found:
        if url not in answers:
            answers[url] = asker(url)
            if not settled(answers[url]):
                time.sleep(pause)
                answers[url] = asker(url)
        answer = answers[url]
        line = f"{path} -> {url}: {answer}"
        if answer in GONE:
            if path in excused:
                print(f"HINWEIS: {line}, the nginx change is open; a problem from the day "
                      f"after {excused[path]}")
            else:
                problems.append(f"{line}, the page is gone")
        elif answer in TURNED_AWAY:
            print(f"HINWEIS: {line}, the site turns this check away, page not judged")
        elif not settled(answer):
            unread.append(f"UNREADABLE: {line}")
    print(f"{len(found)} redirects, {len(answers)} targets asked")
    for line in problems + unread:
        print(line)
    if problems:
        print(f"{len(problems)} problems")
        return 1
    if unread:
        return 2
    print("REDIRECT TARGETS AS EXPECTED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
