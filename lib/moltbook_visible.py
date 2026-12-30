"""Can anybody else see a Moltbook post? (ops TAGESPOST-QUALITAET-1227)

Moltbook gives a new post an id and hides it until a challenge is answered. A
post that fails it keeps the id and stands on the profile, in no listing. So an
id is no proof of anything. This reads the post without a key, as a stranger
does.
"""
from __future__ import annotations

import time

import requests

API = "https://www.moltbook.com/api/v1"
VISIBLE = "visible"
GONE = "gone"              # 404, or deleted
UNREADABLE = "unreadable"  # no answer, so nothing is known


def state(post_id: str) -> str:
    """VISIBLE, GONE, UNREADABLE, "spam", or Moltbook's own verification status."""
    try:
        r = requests.get(f"{API}/posts/{post_id}",
                         headers={"User-Agent": "moltrust-visibility-check"}, timeout=20)
        if r.status_code == 404:
            return GONE
        if r.status_code != 200:
            return UNREADABLE
        body = r.json()
        post = body.get("post") or body
        status = post.get("verification_status")
        if not status:
            return UNREADABLE
        if post.get("is_deleted"):
            return GONE
        if post.get("is_spam"):
            return "spam"
        return VISIBLE if status == "verified" else str(status)
    except (requests.RequestException, ValueError, AttributeError):
        return UNREADABLE


def problem(post_id: str, attempts: int = 3, wait: float = 5.0) -> str | None:
    """None when the post is visible, else the sentence Lars reads."""
    for attempt in range(attempts):
        found = state(post_id)
        if found == VISIBLE:
            return None
        if found == "failed" or attempt == attempts - 1:
            break
        time.sleep(wait)
    if found == UNREADABLE:
        return "Beitrag angelegt, ob er sichtbar ist, ließ sich nicht prüfen"
    return f"Beitrag angelegt, aber nicht sichtbar (Stand bei Moltbook: {found})"
