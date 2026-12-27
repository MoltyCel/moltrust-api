#!/usr/bin/env python3
"""News Scout digest items that the NEWS-SCOUT-2 filter should have dropped.

Guard for ops NEWS-SCOUT-2 (Lars 06.12.2026). The digest of 06.12.2026 carried
"Mistaken ICE Agent identity leads to gunfire" under Research, and the digests
of 22.11.-05.12. carried estate agents, foreign agent registries, regulators
and opinion pieces under Competitors. agents/news_scout.py now drops an item
that names an agent without AI in every section, and keeps only KYA and
agent-trust providers in Competitors.

The check reads the newest digest in logs/news_scout.log (with the newest
rotated copy, so a rotation at 04:00 does not leave it empty) and runs every
listed headline through news_scout.non_ai_agent, plus competitors_relevant for
the Competitors section. The digest carries headline and link only, so the
Research filter, which reads the abstract, is not repeated here.

    python3 scripts/news_scout_digest_check.py [--max-age-days 3] [LOG]

It also counts the links that already stood in the digest of the day before
(ops NEWS-SCOUT-BREITE-1220): on 21.12. and 22.12.2026 two items came twice,
because the cache of sent URLs had dropped them.

Prints "news-scout-off-filter=<n> items=<m> digest=<date>
news-scout-repeats=<r>" and one line per item the filter should have dropped
and per repeated item. Without a readable digest younger than
--max-age-days it prints UNREADABLE and exits 2, so a scout that stopped never
reads as a pass.
"""
from __future__ import annotations

import argparse
import html
import os
import re
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_LOG = os.path.expanduser("~/moltstack/logs/news_scout.log")
HEADER = re.compile(r"MolTrust News Scout — (\d{4}-\d{2}-\d{2})")
SECTION = re.compile(r"^\S+ <b>(\w[\w ]*)</b>\s*$")
# Digests before this day were written with the old cache and are not compared.
REPEATS_FROM = "2026-12-24"
ITEM = re.compile(r'^• <a href="([^"]*)">([^<]*)</a>')


def last_digest(lines: list[str]) -> tuple[str, list[tuple[str, dict]]] | None:
    """(date, [(section, item)]) of the last digest in the lines, or None."""
    start = None
    for i, line in enumerate(lines):
        if HEADER.search(line):
            start = i
    if start is None:
        return None
    day = HEADER.search(lines[start]).group(1)
    items: list[tuple[str, dict]] = []
    section = None
    for line in lines[start + 1:]:
        if line.startswith("====="):
            break
        m = SECTION.match(line)
        if m:
            section = m.group(1)
            continue
        m = ITEM.match(line)
        if m and section:
            title = html.unescape(m.group(2))
            source = title.rsplit(" - ", 1)[1] if " - " in title else ""
            items.append((section, {"title": title, "source": source,
                                    "link": html.unescape(m.group(1))}))
    return day, items


def digest_before(lines: list[str], day: str) -> tuple[str, list[tuple[str, dict]]] | None:
    """The newest digest of an earlier day than `day`, or None."""
    starts = [i for i, line in enumerate(lines) if HEADER.search(line)]
    earlier = [i for i in starts if HEADER.search(lines[i]).group(1) < day]
    if not earlier:
        return None
    later = [i for i in starts if i > earlier[-1]]
    return last_digest(lines[:later[0]] if later else lines)


def repeats(items: list[tuple[str, dict]],
            before: tuple[str, list[tuple[str, dict]]] | None) -> list[tuple[str, dict]]:
    """Items whose link the earlier digest already showed."""
    if before is None or before[0] < REPEATS_FROM:
        return []
    old = {item["link"] for _, item in before[1]}
    return [(section, item) for section, item in items if item["link"] in old]


def off_filter(items: list[tuple[str, dict]]) -> list[tuple[str, str, dict]]:
    from agents import news_scout as ns

    bad = []
    for section, item in items:
        if section == ns.GITHUB_TOPIC:
            if not ns.github_relevant(item):
                bad.append(("github", section, item))
            continue
        if section == ns.SERVICES_TOPIC:
            if not ns.services.relevant(item):
                bad.append(("services", section, item))
            continue
        # Deals and DACH carry their own filter and skip the bare-agent rule
        # (ops NEWS-SCOUT-BREITE-1220); the check reads them the same way.
        if ns.non_ai_agent(item, bare_agent=section not in ns.OWN_FILTER_TOPICS):
            bad.append(("non-ai-agent", section, item))
        elif section == ns.COMPETITORS_TOPIC and not ns.competitors_relevant(item):
            bad.append(("competitors", section, item))
        elif section == ns.DEALS_TOPIC and not ns.deals_relevant(item):
            bad.append(("deals", section, item))
        elif section == ns.DACH_TOPIC and not ns.dach_relevant(item):
            bad.append(("dach", section, item))
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-age-days", type=int, default=3)
    ap.add_argument("log", nargs="?", default=DEFAULT_LOG)
    a = ap.parse_args(argv)

    from app.rotated_logs import read_with_previous

    try:
        lines = read_with_previous(a.log, previous=1)
    except OSError:
        print(f"UNREADABLE: kein News-Scout-Log unter {a.log}")
        return 2
    found = last_digest(lines)
    if found is None:
        print("UNREADABLE: kein Digest im News-Scout-Log")
        return 2
    day, items = found
    age = (datetime.now(timezone.utc).date() - date.fromisoformat(day)).days
    if age > a.max_age_days:
        # The expected value is not printed here: scripts/selftest.py keeps
        # stdout and drops the exit code, so "news-scout-off-filter=0" next to a
        # stale digest would read as green.
        print(f"UNREADABLE: letzter Digest vom {day}, {age} Tage alt")
        return 2
    bad = off_filter(items)
    again = repeats(items, digest_before(lines, day))
    print(f"news-scout-off-filter={len(bad)} items={len(items)} digest={day} "
          f"news-scout-repeats={len(again)}")
    for kind, section, item in bad:
        print(f"  {kind} [{section}] {item['title'][:120]}")
    for section, item in again:
        print(f"  repeat [{section}] {item['title'][:120]}")
    return 1 if bad or again else 0


if __name__ == "__main__":
    sys.exit(main())
