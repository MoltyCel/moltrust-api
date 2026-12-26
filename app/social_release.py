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

`released()` is entered where a decision by Lars arrives: app/social_drafts.py
for a draft he answered with its number, and the handlers of the buttons under
a LinkedIn draft, a Moltbook reply and an X reply. The programs themselves only
file drafts (`social_drafts.offer`), with SILENCE as the declared reason for a
channel that stays quiet.

What this does not cover: upvotes on Moltbook, which publish no text, and
`/verify`, which answers the arithmetic question under a post already released.
scripts/check_social_release.py lists the writers and fails on one that does
not ask.
"""
from __future__ import annotations

import contextlib
import contextvars
import datetime
import hashlib
import logging

log = logging.getLogger("social_release")

# The declared reason in config/expectations.yaml. A run that stops here writes
# it into its log line and heartbeat.
SILENCE = "social_release_missing"

# A draft without an answer is void after this many days.
TTL_DAYS = 7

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


MARK = 8     # characters of digest() a button carries; Telegram allows 64 bytes in all


def mark(channel: str, text: str) -> str:
    """What a button carries so that it can only release the text above it."""
    return digest(channel, text)[:MARK]


def from_lars(sender: dict | None, chat: dict | None) -> bool:
    """The private chat the drafts go to: chat id equals his user id, no bot."""
    from app import notify
    sender, chat = sender or {}, chat or {}
    lars = str(notify.chat_id_for(notify.STATS) or "").strip()
    return (bool(lars) and not sender.get("is_bot")
            and str(sender.get("id", "")) == lars and str(chat.get("id", "")) == lars)


def button_refusal(cq: dict, channel: str, text: str, carried: str,
                   offered_at: str | None) -> str | None:
    """Why a pressed button is no release of `text`, or None.

    A draft can be replaced by a new version while the old message with its
    button is still in the chat; until 26.12.2026 that button posted the new
    text. A button without a mark is from before that day.
    """
    if not from_lars(cq.get("from"), (cq.get("message") or {}).get("chat")):
        return "der Knopf wurde nicht von Lars in seinem Chat gedrückt"
    if carried != mark(channel, text):
        return "der Knopf gehört zu einer anderen Fassung"
    try:
        age = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(offered_at)
    except (TypeError, ValueError):
        return "das Datum des Entwurfs ist nicht lesbar"
    if age > datetime.timedelta(days=TTL_DAYS):
        return f"verfallen, älter als {TTL_DAYS} Tage"
    return None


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
