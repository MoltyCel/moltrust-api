"""A button under an old version of a draft must not post the new one.

A LinkedIn draft can be rewritten after feedback while the first message, with
its button, stays in the chat. Until ops SOCIAL-FREIGABE-1226 that button
posted whatever text the draft held by then.
"""
import datetime

from agents import linkedin_post as lp
from agents import reply_radar as rr
from app import notify

LARS = 4711


def test_the_button_under_version_one_does_not_post_version_two(monkeypatch, tmp_path):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda channel: str(LARS))
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    lp.save_pending({"k1": {"text": "version 2", "title": "T", "drafted_at": now, "offered_at": now}})
    posted = []
    monkeypatch.setattr(lp, "post_share", lambda text, image=None: posted.append(text) or {
        "urn": "u", "url": "u", "author": "a", "visibility": "PUBLIC", "image": image})
    monkeypatch.setattr(lp, "record", lambda *a: None)
    monkeypatch.setattr(rr, "edit_message", lambda chat, message, text: None)
    press = {"from": {"id": LARS}, "message": {"chat": {"id": LARS}, "message_id": 2}}

    # The button as it was sent under version 1.
    rr.handle_linkedin(press, "li|post|k1", dry_run=False)

    assert posted == []
