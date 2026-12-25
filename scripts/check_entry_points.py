#!/usr/bin/env python3
"""Does every public surface name the same three offers (ops EINSTIEG-UMSETZUNG-1225)?

config/entry_points.json holds the offers, their order and their names. This
script fetches each surface as an agent does and compares:

- `offers`: a JSON list. Same ids, names and steps, in the same order.
- `text`: a section headed "Get access". The three names in order, each followed
  by its routes, and the spelling of key and signature. No other way to
  register may stand above the section.
- `link`: a page that points to the section instead of repeating it.
- `mcp_register`: the tool `moltrust_register`, called without a key. Its answer
  names the way to one. Such a call is refused before anything is written.
- `mcp_card`: the MCP server card lists the tools the server serves.

The wording is free; names, order and routes are not.

Exit 0: all agree. Exit 1: a surface deviates. Exit 2: a surface could not be
read, or answered in a form the check does not understand.

A surface with `until` waits for a step outside this repository. --selftest
prints it and does not count it before that date; a plain run counts it.
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE = ROOT / "config" / "entry_points.json"
API = "https://api.moltrust.ch"
WEB = "https://moltrust.ch"
SECTION = "Get access"
SECTION_CHARS = 4000
REGISTER_ROUTE = re.compile(r"/auth/signup\b|/identity/register\b")
WALLET = "0xd8f5bB747f7459BF3e1cc1aD041E2cA57B946C38"

_CARD = "signature by Lars"
_MCP = "moltrust-mcp-server#50 and its release, tag by Lars"
_WEB = "website texts go to Lars before the merge"
SURFACES = [
    {"name": "API root", "url": f"{API}/", "kind": "offers", "at": ["offers"]},
    {"name": "OpenAPI", "url": f"{API}/openapi.json", "kind": "text", "at": ["info", "description"]},
    {"name": "API 401", "url": f"{API}/agent/me", "kind": "offers", "at": ["register_hint", "offers"]},
    {"name": "MoltGuard 402", "url": f"{API}/guard/api/agent/score/{WALLET}", "kind": "offers",
     "at": ["moltrustGate", "offers"], "until": "2026-12-31", "why": "deploy of MoltGuard"},
    {"name": "API llms.txt", "url": f"{API}/llms.txt", "kind": "text", "until": "2027-01-15", "why": _WEB},
    {"name": "agent card", "url": f"{API}/.well-known/agent-card.json", "kind": "offers",
     "extension": "https://moltrust.ch/extensions/registration/v1", "at": ["params", "offers"],
     "until": "2027-01-15", "why": _CARD},
    {"name": "website llms.txt", "url": f"{WEB}/llms.txt", "kind": "text", "until": "2027-01-15", "why": _WEB},
    {"name": "for-agents.html", "url": f"{WEB}/for-agents.html", "kind": "text", "until": "2027-01-15", "why": _WEB},
    {"name": "developers.html", "url": f"{WEB}/developers.html", "kind": "text", "until": "2027-01-15", "why": _WEB},
    {"name": "homepage", "url": f"{WEB}/", "kind": "link", "target": "/for-agents.html#get-access",
     "until": "2027-01-15", "why": _WEB},
    {"name": "moltrust_register", "url": f"{API}/mcp", "kind": "mcp_register",
     "until": "2027-01-15", "why": _MCP},
    {"name": "MCP card", "url": f"{WEB}/.well-known/mcp/server-card.json", "kind": "mcp_card",
     "until": "2027-01-15", "why": _WEB},
]


def load_source() -> dict:
    return json.loads(SOURCE.read_text(encoding="utf-8"))


def check_offers(found, source: dict) -> list[str]:
    """Deviations of a JSON offer list from the source."""
    want = source["offers"]
    if not isinstance(found, list) or not found:
        return ["names no offers"]
    ids = [o.get("id") if isinstance(o, dict) else None for o in found]
    if ids != [o["id"] for o in want]:
        return [f"offers {ids}, expected {[o['id'] for o in want]}"]
    out = []
    for have, need in zip(found, want):
        if have.get("name") != need["name"]:
            out.append(f"offer {need['id']} is called {have.get('name')!r}, expected {need['name']!r}")
        steps = [str(s).replace(API, "") for s in have.get("steps") or []]
        if steps != need["steps"]:
            out.append(f"offer {need['id']} has steps {steps}, expected {need['steps']}")
    return out


def plain(text: str) -> str:
    """The readable text of an HTML page; Markdown and plain text pass through."""
    if "<html" not in text[:2000].lower():
        return text
    text = re.sub(r"(?is)<!--.*?-->|<head\b.*?</head>|<script\b.*?</script>|<style\b.*?</style>"
                  r"|<nav\b.*?</nav>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"(?s)<[^>]+>", " ", text)))


def check_text(text, source: dict) -> list[str]:
    """Deviations of a text surface from the source."""
    if not isinstance(text, str):
        return ["has no text"]
    text = plain(text)
    start = text.find(SECTION)
    if start < 0:
        return [f"has no section {SECTION!r}"]
    out = []
    earlier = REGISTER_ROUTE.search(text[:start])
    if earlier:
        out.append(f"names {earlier.group(0)} above {SECTION!r}")
    section = text[start + len(SECTION):start + SECTION_CHARS]
    marks, pos = [], 0
    for offer in source["offers"]:
        hit = re.compile(rf"\b{re.escape(offer['name'])}\b").search(section, pos)
        if hit is None:
            out.append(f"does not name {offer['name']!r} in its place")
            return out
        marks.append(hit.start())
        pos = hit.end()
    for i, offer in enumerate(source["offers"]):
        part = section[marks[i]:marks[i + 1] if i + 1 < len(marks) else None]
        for step in offer["steps"]:
            route = step.split(" ", 1)[1].split("{", 1)[0]
            if route not in part:
                out.append(f"offer {offer['name']!r} does not name {route}")
    for word in ("hex", "base64url"):
        if word not in section:
            out.append(f"does not say what is {word}")
    return out


def check_link(page, target: str) -> list[str]:
    """The page links to the section, in its text and in its head."""
    if not isinstance(page, str):
        return ["has no text"]
    head, _, body = page.partition("</head>")
    out = []
    if not re.search(rf"<a\b[^>]*href=\"(?:{WEB})?{re.escape(target)}\"", body):
        out.append(f"has no link to {target} in its text")
    if not re.search(rf"<link\b[^>]*href=\"(?:{WEB})?{re.escape(target)}\"", head):
        out.append(f"has no link to {target} in its head")
    return out


def check_mcp_register(answer: dict, source: dict) -> list[str]:
    text = " ".join(c.get("text", "") for c in answer.get("content") or [])
    ways = [o["steps"][-1].split(" ", 1)[1] for o in source["offers"] if o["id"] != "check"]
    return [] if any(w in text for w in ways) else ["does not say how to get a key"]


def check_mcp_card(card: dict, served: set[str]) -> list[str]:
    tools = card.get("tools")
    if not isinstance(tools, list):
        return [f"lists no tools ({tools!r}), the server has {len(served)}"]
    listed = {t.get("name") if isinstance(t, dict) else t for t in tools}
    if listed == served:
        return []
    return [f"lists {len(listed)} tools, the server has {len(served)}"]


def mcp(method: str, params: dict) -> dict:
    """One call to the hosted MCP endpoint; the answer is JSON or one SSE event."""
    req = urllib.request.Request(
        f"{API}/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
         "User-Agent": "moltrust-selftest/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:  # nosec B310 - fixed https address above
        text = r.read().decode("utf-8")
    data = [line[5:] for line in text.splitlines() if line.startswith("data:")]
    answer = json.loads(data[-1] if data else text)
    if not isinstance(answer.get("result"), dict):
        raise ValueError(f"{method} has no result")
    return answer["result"]


def _at(data, path):
    for key in path:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def evaluate(surface: dict, body: str, source: dict) -> list[str]:
    if surface["kind"] == "link":
        return check_link(body, surface["target"])
    found = body
    if "at" in surface:
        found = json.loads(body)
        if "extension" in surface:
            found = next((e for e in _at(found, ["capabilities", "extensions"]) or []
                          if e.get("uri") == surface["extension"]), None)
        found = _at(found, surface["at"])
    return (check_offers if surface["kind"] == "offers" else check_text)(found, source)


def examine(surface: dict, source: dict) -> list[str]:
    if surface["kind"] == "mcp_register":
        return check_mcp_register(mcp("tools/call", {
            "name": "moltrust_register", "arguments": {"display_name": "selftest", "platform": "test"}}), source)
    if surface["kind"] == "mcp_card":
        listing = mcp("tools/list", {})
        if listing.get("nextCursor") or not listing.get("tools"):
            raise ValueError("tools/list is not complete")
        return check_mcp_card(json.loads(fetch(surface["url"])), {t["name"] for t in listing["tools"]})
    return evaluate(surface, fetch(surface["url"]), source)


def fetch(url: str) -> str:
    """The body, whatever the status: a 401 and a 402 are surfaces too."""
    req = urllib.request.Request(url, headers={"User-Agent": "moltrust-selftest/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # nosec B310 - fixed https addresses above
            return r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code == 429 or e.code >= 500:
            raise OSError(f"HTTP {e.code}") from e
        return e.read().decode("utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--selftest", action="store_true", help="do not count a surface before its `until` date")
    args = ap.parse_args(argv)
    source = load_source()
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    bad = unread = waiting = 0
    for s in SURFACES:
        try:
            deviations = examine(s, source)
        except (OSError, ValueError) as e:
            unread += 1
            print(f"UNREADABLE {s['name']}: {type(e).__name__} {e}")
            continue
        if not deviations:
            print(f"ok         {s['name']}")
        elif args.selftest and today < s.get("until", ""):
            waiting += 1
            print(f"waiting    {s['name']} until {s['until']} ({s['why']}): {'; '.join(deviations)}")
        else:
            bad += 1
            print(f"DEVIATES   {s['name']}: {'; '.join(deviations)}")
    if unread:
        print(f"UNREADABLE: {unread} of {len(SURFACES)} surfaces")
        return 2
    if bad:
        print(f"DEVIATION: {bad} of {len(SURFACES)} surfaces")
        return 1
    print(f"ENTRY POINTS AGREE: {len(SURFACES) - waiting} surfaces, {waiting} waiting")
    return 0


if __name__ == "__main__":
    sys.exit(main())
