"""The mail copy of a form is deleted after twelve months, and nothing else is
(ops FIX-FORMULAR-KOPIEN-1223)."""
from __future__ import annotations

import datetime as dt
import pathlib
from email.header import Header

import pytest

from agents import form_mail_retention as F
from app import contact
from scripts import check_form_mail_retention as CHECK
from tests.test_form_mail_copy_expires import Mailbox

NOW = dt.datetime(2027, 12, 24, 3, 30, tzinfo=dt.timezone.utc)
ENV = {"MAIL_INFO_APP_PASSWORD": "not-real"}
OWN = "MolTrust Reseller <info@moltrust.ch>"
OLD, YOUNG = dt.date(2026, 12, 23), dt.date(2026, 12, 24)


def subject(text: str) -> str:
    return str(Header(text, "utf-8"))


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    return tmp_path


def box():
    return Mailbox({
        "INBOX": {
            1: (OLD, OWN, subject("Reseller application: Müller & Söhne")),
            2: (YOUNG, OWN, subject("Reseller application: Jung AG")),
            3: (OLD, OWN, subject("[MolTrust Contact] Partner - Erika Muster")),
            4: (OLD, OWN, "MolTrust Daily Stats"),
            5: (OLD, "Erika <erika@example.org>", "Re: Reseller application: Muster GmbH"),
            6: (OLD, "Erika <erika@example.org>", "Reseller application: Muster GmbH"),
        },
        "Sent": {7: (OLD, "Lars Kroehl <info@moltrust.ch>", "Re: Reseller application: Muster GmbH")},
        "Alte Anfragen": {8: (OLD, OWN, "Reseller application: Muster GmbH")},
    })


def go(b, **kw):
    return F.run(**{"loeschen": True, "env": ENV, "imap": lambda k, pw: b, "now": NOW, **kw})


def test_only_form_mails_past_twelve_months_go(state):
    b = box()
    doc = go(b)
    assert (doc["ok"], doc["folders"], doc["due"], doc["deleted"], doc["left"]) == (True, 3, 3, 3, 0)
    assert set(b.folders["INBOX"]) == {2, 4, 5, 6}
    assert set(b.folders["Sent"]) == {7}
    assert b.folders["Alte Anfragen"] == {}


def test_without_the_switch_nothing_is_deleted(state):
    b = box()
    doc = go(b, loeschen=False)
    assert doc["due"] == doc["left"] == 3 and doc["deleted"] == 0
    assert b.marked == set() and len(b.folders["INBOX"]) == 6
    assert not pathlib.Path(F.status_path()).exists()


def test_the_status_carries_no_name_or_subject(state):
    go(box())
    text = pathlib.Path(F.status_path()).read_text(encoding="utf-8")
    assert "Muster" not in text and "Reseller" not in text


@pytest.mark.parametrize("today,erwartet", [
    (dt.date(2027, 12, 24), dt.date(2026, 12, 24)),
    (dt.date(2028, 2, 29), dt.date(2027, 2, 28)),
    (dt.date(2027, 1, 1), dt.date(2026, 1, 1)),
])
def test_cutoff(today, erwartet):
    assert F.cutoff(today) == erwartet


def check(now=NOW):
    return CHECK.findings(F.status_path(), now)


def test_the_check_is_quiet_after_a_good_pass(state):
    go(box())
    assert check() == []
    assert check(NOW + dt.timedelta(hours=49)) == []


def test_the_check_names_a_missing_a_late_and_a_failed_pass(state):
    assert check() == ["form mail retention has not run yet"]
    go(box())
    assert "more than 50 h ago" in check(NOW + dt.timedelta(hours=51))[0]
    go(box(), env={})
    assert "MAIL_INFO_APP_PASSWORD not set" in check()[0]


def test_a_server_without_uidplus_is_an_error_before_anything_is_due(state):
    b = Mailbox({"INBOX": {}}, capabilities=("IMAP4REV1",))
    assert go(b)["ok"] is False
    assert "UIDPLUS" in check()[0]


def test_a_mail_that_stays_is_a_finding(state, monkeypatch):
    b = box()
    echt = b.uid
    monkeypatch.setattr(b, "uid", lambda cmd, *a: ("OK", [b""]) if cmd == "EXPUNGE" else echt(cmd, *a))
    assert go(b)["left"] == 3
    assert check() == ["3 form mail(s) past the limit still in the mailbox"]


def test_a_lost_connection_is_recorded_and_does_not_stop_the_job(state):
    def boom(konto, pw):
        raise OSError("mail.example unreachable")
    doc = go(None, imap=boom)
    assert doc["ok"] is False and doc["error"] == "OSError"


def test_the_period_is_the_one_of_the_database():
    from agents import retention_cleanup
    assert F.MONTHS == retention_cleanup.CONTACT_RETENTION_MONTHS == 12


def test_both_forms_mail_the_mailbox_this_step_reads():
    from app import reseller
    assert contact.CONTACT_RECIPIENT == reseller.RESELLER_APPLY_MAIL_TO == F.konto().login


def test_without_the_variable_the_password_comes_from_the_secrets_file(state, monkeypatch):
    """The cron line of the daily job does not have to load the secrets file."""
    from app import notify
    secrets = state / "secrets"
    secrets.write_text("MAIL_INFO_APP_PASSWORD='from-the-file'\n", encoding="utf-8")
    monkeypatch.delenv("MAIL_INFO_APP_PASSWORD", raising=False)
    monkeypatch.setenv("MOLTRUST_SECRETS_FILE", str(secrets))
    monkeypatch.setattr(notify, "_ENV_CACHE", {})
    b, seen = box(), []
    doc = go(b, env=None, imap=lambda k, pw: seen.append(pw) or b)
    assert doc["ok"] is True and seen == ["from-the-file"]
