"""New paid services for agents as a section of the News Scout
(ops DIENSTE-RADAR-1227).

A weekly run outside this repository reads public listings (MCP Registry,
x402 and A2A directories, npm, PyPI), keeps paid services that a company runs
for agents, and writes at most five of them to one JSON file in the private
operations repository. This module reads that file through GitHub's contents
API (https://docs.github.com/en/rest/repos/contents, media type
application/vnd.github.raw+json, read 27.12.2026) and hands the entries to the
digest. Nothing is ranked or filtered here a second time.

The cache of sent links shows each entry once, so the section appears on the
first day after a run. A file that cannot be read, or that is older than a
week, is returned as an error next to the items and never as an empty list.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import httpx

URL = ("https://api.github.com/repos/MoltyCel/moltrust-security/contents/"
       "ops/dienste-radar/woche.json")
MAX_ITEMS = 5
# One weekly run may start late; after nine days one has been missed.
MAX_AGE = timedelta(days=9)
# A missed run is named once a week, not in every daily digest.
STALE_WEEKDAY = 1  # Tuesday

_FIELDS = ("dienst", "betreiber", "preis", "pruefung", "bezug", "link", "quelle", "neu_am")
_LINK = re.compile(r"^https?://[^\s\"'<>]+$")


def relevant(item: dict) -> bool:
    """An entry the digest can show: a title and a plain web link."""
    return bool((item.get("title") or "").strip()) and bool(_LINK.match(item.get("link", "")))


def parse(text: str, now: datetime) -> tuple[list[dict], str | None]:
    """(items in the order of the file, error). A malformed file raises ValueError."""
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("treffer"), list):
        raise ValueError("no list of services")
    until = datetime.fromisoformat(str(data.get("bis", "")).replace("Z", "+00:00"))
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    if now - until > MAX_AGE:
        stale = f"services:stale:{until.date().isoformat()}"
        return [], stale if now.weekday() == STALE_WEEKDAY else None
    items = []
    for entry in data["treffer"][:MAX_ITEMS]:
        if not isinstance(entry, dict) or not all(entry.get(k) for k in _FIELDS):
            raise ValueError("service entry without a required field")
        item = {"title": str(entry["dienst"]), "link": str(entry["link"]), "published": "",
                "summary": "", "source": str(entry["quelle"]), "service": entry,
                "service_total": data.get("treffer_gesamt")}
        if not relevant(item):
            raise ValueError("service entry without a web link")
        items.append(item)
    return items, None


def fetch(token: str, now: datetime, user_agent: str) -> tuple[list[dict], list[str]]:
    if not token:
        return [], ["services:unread:no token"]
    try:
        resp = httpx.get(URL, timeout=20.0, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": user_agent})
    except httpx.HTTPError as e:
        return [], [f"services:unread:{type(e).__name__}"]
    if resp.status_code != 200:
        return [], [f"services:unread:HTTP {resp.status_code}"]
    try:
        items, error = parse(resp.text, now)
    except (ValueError, TypeError) as e:
        return [], [f"services:unread:{type(e).__name__}"]
    return items, [error] if error else []


def lines(item: dict) -> list[str]:
    """Facts under the title, unescaped."""
    s = item["service"]
    return [f"  Betreiber: {s['betreiber']} · Land: {s.get('land') or 'nicht genannt'} · Preis: {s['preis']}",
            f"  Prüft Aufrufer heute: {s['pruefung']} · Passt zu: {s['bezug']}"
            f" · Quelle: {s['quelle']}, neu am {s['neu_am']}"]


def notice(errors: list[str]) -> str | None:
    """One line for the digest if the list was not read or a run was missed."""
    for error in errors:
        if error.startswith("services:stale:"):
            return f"Dienste-Radar: letzter Lauf vom {error.rsplit(':', 1)[1]}, seitdem keiner"
        if error.startswith("services:unread:"):
            return f"Dienste-Radar: Liste nicht gelesen ({error.split(':', 2)[2]})"
    return None
