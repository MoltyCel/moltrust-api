"""A stored proposal of the mail agent is removed twelve months after it was made
or answered (ops FIX-MAIL-EMPFAENGER-1224).

data/mail_agent/vorschlaege.json holds sender, subject, summary and draft of
every mail to us. No program ever removed one. These tests run the real entry
point (--sammel, twice a day by crontab), with Telegram replaced.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest

from agents import mail_agent as MA
from app import notify

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "send_telegram_message", lambda *a, **k: 1)
    return tmp_path


def ago(days: int) -> str:
    return (NOW - dt.timedelta(days=days)).isoformat(timespec="seconds")


def proposal(days: int, **kw) -> dict:
    return {"mail": f"m{days}", "konto": "info", "uid": days, "message_id": f"<m{days}@example.org>",
            "absender": "anna@example.org", "absender_name": "Anna", "betreff": "Frage",
            "empfaenger": "info@moltrust.ch", "kurzfassung": "Anna fragt nach Preisen.",
            "begruendung": "Anfrage.", "prioritaet": "Woche", "kategorie": "Kunde/Anfrage",
            "entwurf": None, "status": "ohne_vorschlag", "erstellt_at": ago(days), **kw}


def write(**d) -> None:
    MA._schreiben_json(MA.VORSCHLAEGE, d)


def ids() -> set[str]:
    return set(MA._lesen_json(MA.VORSCHLAEGE))


def test_the_digest_run_removes_what_is_older_than_twelve_months():
    write(old=proposal(400), young=proposal(300))
    assert MA.main(["--sammel"]) == 0
    assert ids() == {"young"}
    with open(MA._pfad(MA.VORSCHLAEGE), encoding="utf-8") as fh:
        assert "m400@example.org" not in fh.read()
