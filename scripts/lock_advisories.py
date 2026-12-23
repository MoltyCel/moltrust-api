#!/usr/bin/env python3
"""Pins in requirements.lock that carry a published advisory for too long.

pip-audit (scripts/security_check.sh) reads what is installed in the venv. The
lock pins packages the venv does not have (ops/lockdrift-bekannt.txt, server
column `fehlt`), so nothing looked at those. This script asks OSV about every
pin and counts the advisories of medium or higher severity that have been
public for more than --max-age days.

The project states publicly (bestpractices.dev, project 18494) that no
unpatched vulnerability of medium or higher severity has been public for more
than 60 days. The default of 45 days leaves two weeks to raise the pin.

An advisory without a severity counts: unknown is not low. One without a fixed
release counts as well, and the line says so.

Output: one line per advisory over the limit, then `old=<n>; pins=<n>`. When
OSV or the lock cannot be read: one line starting with UNREADABLE, which
scripts/selftest.py reports as a failed measurement.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

OSV = "https://api.osv.dev/v1"
PIN = re.compile(r"^([A-Za-z0-9._-]+)(\[[^\]]*\])?==([^\s\\;]+)")
BELOW_MEDIUM = {"LOW"}


def read_pins(path: Path) -> list[tuple[str, str]]:
    pins = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = PIN.match(line.strip())
        if match:
            pins.append((match.group(1).lower(), match.group(3)))
    return pins


def _get(path: str, body: dict | None = None) -> dict:
    """One JSON answer from OSV, second try after five seconds."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"{OSV}{path}", data=data, headers={"Content-Type": "application/json"})
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310 - fixed https host
                return json.load(response)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(5)
    raise AssertionError("unreachable")


def fetch(pins: list[tuple[str, str]], get=_get) -> list[tuple[str, str, dict]]:
    """(package, pinned version, advisory) for every advisory that hits a pin."""
    queries = [{"package": {"name": name, "ecosystem": "PyPI"}, "version": version}
               for name, version in pins]
    results = get("/querybatch", {"queries": queries})["results"]
    if len(results) != len(pins):
        raise ValueError(f"{len(results)} results for {len(pins)} pins")
    hits = []
    for (name, version), result in zip(pins, results):
        if result.get("next_page_token"):
            raise ValueError(f"paginated result for {name}")
        for vuln in result.get("vulns") or []:
            hits.append((name, version, get(f"/vulns/{vuln['id']}")))
    return hits


def fixed_in(name: str, advisory: dict) -> str:
    fixes = [event["fixed"]
             for affected in advisory.get("affected") or []
             if (affected.get("package") or {}).get("name", "").lower() == name
             for span in affected.get("ranges") or []
             if span.get("type") == "ECOSYSTEM"
             for event in span.get("events") or [] if "fixed" in event]
    return ", ".join(fixes) or "no fixed release"


def too_old(hits: list[tuple[str, str, dict]], now: datetime, max_age: int) -> list[str]:
    lines = []
    for name, version, advisory in hits:
        if advisory.get("withdrawn"):
            continue
        severity = (advisory.get("database_specific") or {}).get("severity") or "unknown"
        if severity.upper() in BELOW_MEDIUM:
            continue
        published = datetime.fromisoformat(advisory["published"][:19]).replace(tzinfo=timezone.utc)
        age = (now - published).days
        if age > max_age:
            lines.append(f"{name} {version}: {advisory['id']} {severity}, public for {age} days, "
                         f"fixed in {fixed_in(name, advisory)}")
    return lines


def main(argv: list[str] | None = None, get=_get, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", default="requirements.lock", type=Path)
    parser.add_argument("--max-age", default=45, type=int, help="days an advisory may be public")
    args = parser.parse_args(argv)
    try:
        pins = read_pins(args.lock)
        if not pins:
            raise ValueError(f"no pins in {args.lock}")
        lines = too_old(fetch(pins, get), now or datetime.now(timezone.utc), args.max_age)
    except (OSError, ValueError, KeyError) as err:
        print(f"UNREADABLE lock advisories: {type(err).__name__}: {err}")
        return 2
    for line in lines:
        print(line)
    print(f"old={len(lines)}; pins={len(pins)}")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
