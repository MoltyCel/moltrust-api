#!/usr/bin/env python3
"""Every JSON-LD context our credentials name is published (ops DEFEKT-VC-KONTEXT-404-1225).

Asks each address and wants 200 with application/ld+json:

  - the contexts of this API, config/published_contexts.txt;
  - the contexts of MoltGuard. moltguard keeps a copy of each under the path of
    its address, config/contexts/schemas/skill/v1 for
    https://moltrust.ch/schemas/skill/v1. Its CI fails on an address in the code
    without a copy, and tests the credentials against the copies. So here the
    published bytes also have to be those of the copy.

--pending DATE: until that day a moltguard checkout without config/contexts is a
HINWEIS line and not a problem.

An address that gives no answer at all is asked a second time and is then
UNREADABLE. Last line is "gleich N Kontexte loesen auf", the number of problems,
or UNREADABLE. Exit 0, 1, 2.
"""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[1]
SITE = "https://moltrust.ch/"
MEDIA_TYPE = "application/ld+json"


def ask(url: str) -> tuple[int, str, bytes] | None:
    """Status, media type and body, or None without an answer. A redirect is not followed."""
    try:
        r = httpx.get(url, timeout=15, headers={"User-Agent": "MolTrust-Selftest/1.0"})
    except httpx.HTTPError:
        return None
    return r.status_code, r.headers.get("content-type", "").split(";")[0].strip(), r.content


def expected(listed: pathlib.Path, copies: pathlib.Path) -> dict[str, bytes | None]:
    """Address -> the bytes it has to deliver, None where any context will do."""
    lines = (line.strip() for line in listed.read_text().splitlines())
    want: dict[str, bytes | None] = {u: None for u in lines if u and not u.startswith("#")}
    for f in sorted(copies.rglob("*")):
        if f.is_file():
            want[SITE + f.relative_to(copies).as_posix()] = f.read_bytes()
    return want


def main(argv=None, today: dt.date | None = None, asker=ask, pause: float = 5) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list", type=pathlib.Path, default=ROOT / "config" / "published_contexts.txt")
    ap.add_argument("--moltguard", type=pathlib.Path, default=pathlib.Path("/home/moltstack/moltguard"))
    ap.add_argument("--pending", type=dt.date.fromisoformat, metavar="YYYY-MM-DD")
    args = ap.parse_args(argv)
    today = today or dt.datetime.now(dt.timezone.utc).date()

    copies = args.moltguard / "config" / "contexts"
    try:
        next(args.moltguard.iterdir())
        want = expected(args.list, copies)
    except (OSError, StopIteration) as exc:
        print(f"UNREADABLE: {type(exc).__name__} {exc}")
        return 2

    problems, unread = [], []
    if not copies.is_dir():
        line = f"{copies} does not exist, the contexts of MoltGuard are not checked"
        if args.pending and today <= args.pending:
            print(f"HINWEIS: {line}; a problem from the day after {args.pending}")
        else:
            problems.append(line)
    for url, body in want.items():
        answer = asker(url)
        if answer is None:
            time.sleep(pause)
            answer = asker(url)
        if answer is None:
            unread.append(f"UNREADABLE: {url} gives no answer")
            continue
        status, media_type, got = answer
        if (status, media_type) != (200, MEDIA_TYPE):
            problems.append(f"{url}: {status} {media_type}")
        elif body is not None and got != body:
            problems.append(f"{url}: not the file in moltguard config/contexts")
    for line in problems + unread:
        print(line)
    if problems:
        print(f"ABWEICHUNG: {len(problems)} problems")
        return 1
    if unread:
        return 2
    print(f"gleich {len(want)} Kontexte loesen auf")
    return 0


if __name__ == "__main__":
    sys.exit(main())
