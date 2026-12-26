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


@pytest.mark.parametrize("today,limit", [
    (dt.datetime(2027, 12, 25, 8, 0, tzinfo=dt.timezone.utc), "2026-12-25T08:00:00+00:00"),
    (dt.datetime(2028, 2, 29, 8, 0, tzinfo=dt.timezone.utc), "2027-02-28T08:00:00+00:00"),
    (dt.datetime(2027, 1, 1, 0, 0, tzinfo=dt.timezone.utc), "2026-01-01T00:00:00+00:00"),
])
def test_the_limit_is_the_same_day_a_year_earlier(today, limit):
    assert MA.speicher_grenze(today) == limit


def test_the_period_starts_again_with_a_reply():
    write(answered=proposal(400, status="gesendet", gesendet_at=ago(300)),
          unanswered=proposal(400, status="offen"))
    assert MA.speicher_leeren(NOW) == 1
    assert ids() == {"answered"}


def test_what_cannot_be_judged_stays_and_is_reported():
    write(untimed=proposal(400, erstellt_at=None), stuck=proposal(400, status="sendet"))
    assert MA.speicher_leeren(NOW) == 0
    findings = MA.pruefe_speicherfrist(NOW)
    assert len(findings) == 2
    assert any("ohne Zeit" in f for f in findings) and any("Status sendet" in f for f in findings)


def test_the_check_is_quiet_in_normal_operation_and_names_no_sender():
    assert MA.pruefe_speicherfrist(NOW) == []                 # no store yet
    write(young=proposal(300), just_due=proposal(366))
    assert MA.pruefe_speicherfrist(NOW) == []
    write(late=proposal(370))
    (finding,) = MA.pruefe_speicherfrist(NOW)
    assert "anna" not in finding.lower() and "Frage" not in finding


def test_an_unreadable_store_is_a_finding():
    write(young=proposal(1))
    with open(MA._pfad(MA.VORSCHLAEGE), "w", encoding="utf-8") as fh:
        fh.write("{")
    assert MA.pruefe_speicherfrist(NOW) == ["vorschlaege.json nicht lesbar: JSONDecodeError"]


def test_the_check_ends_on_a_bare_count(capsys):
    write(late=proposal(400))
    assert MA.main(["--pruefe-speicherfrist"]) == 1
    assert capsys.readouterr().out.strip().splitlines()[-1] == "1"


def sent(vid: str, days: int) -> dict:
    return {"ts": ago(days), "freigabe_id": f"tg-cq:{vid}", "vorschlag": vid, "message_id": f"<{vid}@moltrust.ch>"}


def test_the_send_checks_stay_quiet_after_the_removal():
    write(old=proposal(400, status="gesendet", gesendet_at=ago(399)))
    MA._anhaengen(MA.FREIGABEN, {"ts": ago(399), "freigabe_id": "tg-cq:old", "vorschlag": "old"})
    MA._anhaengen(MA.VERSAND, sent("old", 399))
    assert MA.speicher_leeren(NOW) == 1
    assert MA.pruefe_versand() == [] and MA.pruefe_chatweg() == []


def test_a_recent_send_without_its_proposal_is_still_a_finding():
    MA._anhaengen(MA.VERSAND, sent("lost", 30))
    assert len(MA.pruefe_chatweg()) == 1


def test_the_store_file_can_be_read_after_the_removal():
    write(old=proposal(400))
    MA.speicher_leeren(NOW)
    with open(MA._pfad(MA.VORSCHLAEGE), encoding="utf-8") as fh:
        assert json.load(fh) == {}
