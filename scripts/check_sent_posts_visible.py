#!/usr/bin/env python3
"""Is every Moltbook post that was reported as posted still visible?

    python3 scripts/check_sent_posts_visible.py

Ops TAGESPOST-QUALITAET-1227. For the invariant c-sent-post-is-visible. Reads
the released drafts marked as sent in the last WINDOW and asks Moltbook for
each post without a key. A deleted post is not a finding, somebody removed it
on purpose.

The last line is `moltbook posts reported <n>, hidden <m>`. Exit 0 when m is 0,
1 when not, and 2 when a post cannot be read.
"""
from __future__ import annotations

import datetime
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from app import social_drafts  # noqa: E402
from lib import moltbook_visible  # noqa: E402

WINDOW = datetime.timedelta(days=14)
# Before this, "sent" was written for any post with an id; the one of 27.12.2026
# is known and handled (ops MOLTBOOK-AUDITOR-1227).
CHECKED_SINCE = datetime.datetime(2026, 12, 29, tzinfo=datetime.timezone.utc)
PREFIX = "https://www.moltbook.com/post/"


def reported(now: datetime.datetime) -> list[str]:
    """Ids of the new posts reported as posted. A reply has a target post_id."""
    since = max(CHECKED_SINCE, now - WINDOW)
    return [url.removeprefix(PREFIX)
            for r in social_drafts.all_drafts()
            if r.get("status") in (social_drafts.SENT, social_drafts.FAILED)
            and not (r.get("target") or {}).get("post_id")
            and r.get("sent_at") and datetime.datetime.fromisoformat(r["sent_at"]) >= since
            for url in (r.get("results") or {}).get("moltbook") or []
            if url.startswith(PREFIX)]


def main(now: datetime.datetime | None = None) -> int:
    ids = reported(now or datetime.datetime.now(datetime.timezone.utc))
    states = {i: moltbook_visible.state(i) for i in ids}
    unread = sorted(i for i, s in states.items() if s == moltbook_visible.UNREADABLE)
    if unread:
        print("UNREADABLE: " + ", ".join(unread))
        return 2
    hidden = {i: s for i, s in states.items()
              if s not in (moltbook_visible.VISIBLE, moltbook_visible.GONE)}
    for post_id, found in sorted(hidden.items()):
        print(f"FINDING {PREFIX}{post_id} was reported as posted and is {found}")
    print(f"moltbook posts reported {len(ids)}, hidden {len(hidden)}")
    return 1 if hidden else 0


if __name__ == "__main__":
    sys.exit(main())
