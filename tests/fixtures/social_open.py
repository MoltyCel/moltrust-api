"""For tests about how a text is sent, not about whether it may be.

Since ops SOCIAL-FREIGABE-1226 every social writer asks app/social_release.py
first and sends nothing without a release. The tests written before that stub
the network and look at the request; for them the answer is "released":

    from tests.fixtures.social_open import social_writers_open  # noqa: F401  (autouse)

The programs themselves only put drafts before Lars. A test about what the
Ambassador writes under a comment also imports `drafts_released_at_once`: each
draft goes straight through the real publisher to the stubbed network.

Whether a text may go is tested in tests/test_social_*.py, which never import
this. An explicit line per file and no global fixture, so that a new test runs
against the real rule unless it says otherwise.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def social_writers_open(monkeypatch):
    from app import social_release
    monkeypatch.setattr(social_release, "refusal", lambda channel, text: None)
    monkeypatch.setattr(social_release, "button_refusal", lambda *a: None)
    monkeypatch.setattr(social_release, "from_lars", lambda sender, chat: True)


@pytest.fixture(autouse=True)
def drafts_released_at_once(monkeypatch):
    from app import social_drafts
    offered = []

    def offer(source, channels, parts, *, headline, title="", target=None, image=None,
              context="", after=None, now=None):
        record = {"source": source, "channels": channels, "parts": parts, "title": title,
                  "target": target or {}, "headline": headline, "context": context}
        offered.append(record)
        if (target or {}).get("post_id"):
            social_drafts._agents_on_path()
            import ambassador
            monkeypatch.setattr(ambassador, "init_keys", lambda: None)
        try:
            urls = [u for c in channels for u in social_drafts.PUBLISHERS[c](record)]
        except social_drafts.NotPosted:
            return None
        return f"{len(offered):010X}" if urls else None

    monkeypatch.setattr(social_drafts, "offer", offer)
    return offered
