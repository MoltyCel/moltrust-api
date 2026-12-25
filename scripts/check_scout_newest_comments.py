"""The prompt of the content scout carries the newest comment of a long thread.

Until 2026-12-24 the scout asked GitHub for the newest five comments with
parameters the endpoint does not have, got the oldest five, and cut the end of
the text on top. Nothing failed, and the lead read like any other.

This check builds the prompt for one real thread the way the scout does and
looks for the newest comment in it. It finds that comment on its own: every page
of the listing, highest ID. The thread is ours, has six comments, and with the
issue is longer than the prompt shows, so both the order and the cut are measured.

Output: one line per finding, then the count as the last line.
UNREADABLE when the token or the thread cannot be read, or when the thread is
too short to measure anything — never 0.
"""
from __future__ import annotations

import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import gh  # noqa: E402
from workers.content_scout import prompts, pull  # noqa: E402

THREAD = "MoltyCel/moltrust-api#8"
PROBE_CHARS = 200


class Unlesbar(Exception):
    pass


def all_comments(thread: str) -> list[dict]:
    repo, number = thread.split("#")
    url, params = f"https://api.github.com/repos/{repo}/issues/{number}/comments", {"per_page": 100}
    out = []
    while url:
        r = httpx.get(url, params=params, timeout=30.0,
                      headers={"Accept": "application/vnd.github+json",
                               "User-Agent": "MolTrust-ScoutCommentCheck/1.0",
                               "Authorization": f"Bearer {gh.token()}"})
        if r.status_code != 200:
            raise Unlesbar(f"{thread}: HTTP {r.status_code}")
        out += r.json()
        url, params = r.links.get("next", {}).get("url"), None
    return out


def scout_prompt(thread: str) -> str:
    repo, number = thread.split("#")
    url = f"https://github.com/{repo}/issues/{number}"
    return prompts.point_user("discovery", url, "", pull.pull_discovery(url, gh.token()), thread)


def findings(thread: str = THREAD, comments_fn=all_comments, prompt_fn=scout_prompt) -> list[str]:
    comments = comments_fn(thread)
    if len(comments) <= pull.COMMENTS_SHOWN:
        raise Unlesbar(f"{thread}: {len(comments)} Kommentare, zum Messen braucht es "
                       f"mehr als {pull.COMMENTS_SHOWN}")
    newest = max(comments, key=lambda c: c["id"])
    probe = (newest.get("body") or "").strip()[:PROBE_CHARS]
    if not probe:
        raise Unlesbar(f"{thread}: der neueste Kommentar ist leer")
    prompt = prompt_fn(thread)
    if "comments could not be read" in prompt:
        raise Unlesbar(f"{thread}: der Scout konnte die Kommentare nicht lesen")
    if probe in prompt:
        return []
    return [f"{thread}: der neueste von {len(comments)} Kommentaren "
            f"({newest.get('created_at')}) fehlt im Prompt des Scouts"]


def main() -> int:
    if not gh.token():
        print(f"UNREADABLE: {gh.NAME} fehlt")
        return 2
    try:
        found = findings()
    except (Unlesbar, httpx.HTTPError, ValueError, KeyError) as e:
        print(f"UNREADABLE: {type(e).__name__}: {e}")
        return 2
    for line in found:
        print(line)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
