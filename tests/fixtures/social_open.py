"""For tests about how a text is sent, not about whether it may be.

Since ops SOCIAL-FREIGABE-1226 every social writer asks app/social_release.py
first and sends nothing without a release. The tests written before that stub
the network and look at the request; for them the answer is "released":

    from tests.fixtures.social_open import social_writers_open  # noqa: F401  (autouse)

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
    monkeypatch.setattr(social_release, "automatic_off", lambda: None)
