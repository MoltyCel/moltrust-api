"""Nothing goes to a social channel without Lars's release of that very text.

Decision Lars, 26.12.2026 (ops SOCIAL-FREIGABE-1226): "kein automatisches
Posten ohne meine Zustimmung". It replaces the standing permission of
08.10.2026 for the digest, the syndication, the weekly proof and the
Ambassador (docs/WORKFLOW.md 0.1).

Every function that writes a post, a thread, a comment or an article to X,
Bluesky, LinkedIn, Moltbook, dev.to or GitHub Discussions asks `refusal()`
right before its request, with the channel and the text it is about to send.
The answer is None only inside `released()`, for the same channel and the same
text. No release, another channel or another text is a refusal, and the
function sends nothing.

`released()` is entered by the handler of a button Lars pressed under a draft
(LinkedIn, Moltbook reply, X reply). The scheduled pipelines have no such
button yet: they ask `automatic_off()` before they draft and stop, with
SILENCE as the declared reason.

What this does not cover: upvotes on Moltbook, which publish no text, and
`/verify`, which answers the arithmetic question under a post already released.
scripts/check_social_release.py lists the writers and fails on one that does
not ask.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import logging

log = logging.getLogger("social_release")

# The declared reason in config/expectations.yaml. A run that stops here writes
# it into its log line and heartbeat.
SILENCE = "social_release_missing"

CHANNELS = ("x", "bluesky", "linkedin", "moltbook", "devto", "github_discussions")


class NotReleased(RuntimeError):
    """For a writer that reports by exception. Nothing has been sent."""


_current: contextvars.ContextVar = contextvars.ContextVar("social_release", default=None)


def digest(channel: str, text: str) -> str:
    """What a release is bound to: the channel and the exact text."""
    return hashlib.sha256(f"{channel}\0{text}".encode()).hexdigest()


def moltbook_text(body: dict) -> str:
    """The published text of a Moltbook request body: title and content."""
    title = body.get("title")
    content = body.get("content") or ""
    return f"{title}\n\n{content}" if title else content


@contextlib.contextmanager
def released(channel: str, texts: list[str], ref: str):
    """Lars released `texts` for `channel`. `ref` names the press or message."""
    if channel not in CHANNELS:
        raise ValueError(f"unknown social channel {channel!r}")
    if not ref:
        raise ValueError("a release without a reference is not a release")
    token = _current.set((ref, frozenset(digest(channel, t) for t in texts)))
    try:
        yield
    finally:
        _current.reset(token)


def refusal(channel: str, text: str) -> str | None:
    """Why `text` may not go to `channel`, or None when Lars released it."""
    current = _current.get()
    if current is None:
        why = f"{SILENCE}: no release by Lars for this {channel} text — nothing sent"
    elif digest(channel, text) not in current[1]:
        why = (f"{SILENCE}: release {current[0]} is for another draft, "
               f"not for this {channel} text — nothing sent")
    else:
        return None
    log.warning(why)
    return why


def automatic_off() -> str | None:
    """Why a scheduled pipeline drafts and posts nothing.

    Asked at the start of a run, so a stopped pipeline costs no model call.
    """
    return (f"{SILENCE}: scheduled posts are off since 26.12.2026 (Lars), "
            f"until each draft can wait for his release")
