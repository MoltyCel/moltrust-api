"""New paid services for agents as a section of the News Scout
(ops DIENSTE-RADAR-1227).

A weekly run outside this repository reads public listings (MCP Registry,
x402 and A2A directories, npm, PyPI), keeps paid services that a company runs
for agents, and writes at most five of them to one JSON file. That file lives
in a private repository the server's GitHub token cannot see, and the token
stays that narrow. The Mac therefore copies the file to the server inbox every
three hours (~/ops-inbox/dienste-radar.json). This module reads it there and
hands the entries to the digest. Nothing is ranked or filtered a second time.

The cache of sent links shows each entry once, so the section appears on the
first day after a run. A file that cannot be read is named in every digest, a
list older than nine days on Tuesdays only; the invariant
c-news-scout-services-inbox checks both every day.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

INBOX = Path.home() / "ops-inbox" / "dienste-radar.json"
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


def parse(text: str) -> tuple[list[dict], datetime]:
    """(items in the order of the file, end of the run). A malformed file raises ValueError."""
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("treffer"), list):
        raise ValueError("no list of services")
    until = datetime.fromisoformat(str(data.get("bis", "")).replace("Z", "+00:00"))
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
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
    return items, until


def read(now: datetime) -> tuple[list[dict], str | None]:
    """(items, error). The error is services:unread:<reason> or services:stale:<date>,
    and then there are no items."""
    try:
        items, until = parse(INBOX.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], "services:unread:Datei fehlt in der Server-Inbox"
    except (OSError, ValueError, TypeError) as e:
        return [], f"services:unread:{type(e).__name__}"
    if now - until > MAX_AGE:
        return [], f"services:stale:{until.date().isoformat()}"
    return items, None


def fetch(now: datetime) -> tuple[list[dict], list[str]]:
    items, error = read(now)
    if error is None or (error.startswith("services:stale:") and now.weekday() != STALE_WEEKDAY):
        return items, []
    return items, [error]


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
