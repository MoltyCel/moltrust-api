"""Nothing a visitor types into a form reaches Telegram (ops FIX-FORMULAR-KOPIEN-1223).

Until this job a reseller application went to Telegram twice. The notice of
POST /reseller/apply carried company, contact name, e-mail address and product
description, and app/entscheidungen.py kept the full text in its queue, its
register and the daily filing. The mail copy to info@moltrust.ch was then read
by agents/mail_agent.py, which put the company (subject line), a summary and a
draft on Telegram and into vorschlaege.json. The mail of the contact form takes
the second way as soon as the agent can read the mailbox it goes to. The
retention job deletes database rows only and reaches none of these copies.

The tests run the real code from the form to the request Telegram would get.
Only the database, SMTP, the model and requests.post are replaced.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import types
import uuid

import pytest

from agents import mail_agent as MA
from app import contact, entscheidungen, notify, reseller
from tests.test_mail_agent import faden_ruhig, zugestellt

APP_ID = uuid.UUID("5b0c1d2e-7a41-4c3b-9f10-2d6e8a9b7c55")
FIELDS = {
    "company": "Zirkonwerk Quendel GmbH",
    "contact_name": "Ottilie Brachvogel",
    "email": "ottilie@quendel-zirkon.example",
    "product_description": "Wir verkaufen Agenten an Speditionen im Vogtland. Bitte um ein Angebot.",
}
CONTACT = {
    "name": "Ottilie Brachvogel",
    "email": "ottilie@quendel-zirkon.example",
    "topic": "Zirkonwerk Partnerschaft",
    "message": "Wir verkaufen Agenten an Speditionen im Vogtland. Bitte um ein Angebot.",
}
# Any of these in a message or a file is a piece of what the visitor typed.
TYPED = ("Zirkon", "Quendel", "quendel", "Ottilie", "Brachvogel", "Spedition", "Vogtland")


def found(text: str) -> list[str]:
    return [t for t in TYPED if t in text]


@pytest.fixture
def telegram(tmp_path, monkeypatch):
    """An open notify gate with every state file under tmp_path; returns the
    texts that would have been posted to api.telegram.org."""
    posted: list[str] = []

    def post(url, data=None, timeout=None, **kw):
        assert "api.telegram.org" in url
        posted.append(data["text"])
        return types.SimpleNamespace(status_code=200, content=b"{}",
                                     json=lambda: {"result": {"message_id": len(posted)}})

    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setenv("MOLTRUST_NOTIFY_STATE_DIR", str(tmp_path / "selftest"))
    monkeypatch.setenv("MOLTRUST_REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("MOLTRUST_NOTIFY", "on")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: "4242")
    monkeypatch.setattr(notify, "SENT_LOG", str(tmp_path / "selftest" / "telegram-sent.jsonl"))
    monkeypatch.setattr(notify, "FINGERPRINTS", str(tmp_path / "selftest" / "fingerprints.json"))
    monkeypatch.setattr(notify.requests, "post", post)
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    return posted


def files_with_input(root: pathlib.Path) -> dict[str, list[str]]:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            hits = found(p.read_text(encoding="utf-8", errors="replace"))
            if hits:
                out[str(p.relative_to(root))] = hits
    return out


class _Conn:
    def __init__(self, app_id):
        self.app_id = app_id

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def fetchval(self, sql, *args):
        assert "INSERT INTO reseller_applications" in sql
        return self.app_id

    async def execute(self, sql, *args):
        return "UPDATE 1"


async def apply(monkeypatch, app_id=APP_ID, **over):
    """POST /reseller/apply below the rate limiter; returns the mails it sent."""
    mails = []

    async def smtp(msg, **kw):
        mails.append(msg)
        return {}, "250 OK"

    from fastapi import BackgroundTasks
    monkeypatch.setattr("aiosmtplib.send", smtp)
    monkeypatch.setattr(reseller, "_pool",
                        lambda: types.SimpleNamespace(acquire=lambda: _Conn(app_id)))
    monkeypatch.setattr(reseller, "_ip_hash", lambda request: "sha256:0")
    tasks = BackgroundTasks()
    body = reseller.ApplyBody(**{**FIELDS, "expected_agent_count": 25, **over})
    r = await reseller.reseller_apply.__wrapped__(None, body, tasks)
    assert r == reseller.APPLY_ACCEPTED_RESPONSE
    await tasks()
    return mails


async def contact_mail(monkeypatch):
    mails = []

    async def smtp(msg, **kw):
        mails.append(msg)
        return {}, "250 OK"

    monkeypatch.setattr("aiosmtplib.send", smtp)
    monkeypatch.setattr("app.main.SMTP_PASS", "test")
    assert await contact.send_contact_notification(
        contact.ContactRequest(**CONTACT), APP_ID, "192.0.2.0", "test-agent")
    return mails[0]


def delivered(msg, konto: MA.Konto, uid: int = 7) -> MA.Mail:
    """The form mail the way the mail agent finds it in the mailbox."""
    msg["Message-ID"] = f"<form-{uid}@moltrust.ch>"
    msg["Date"] = "Wed, 23 Dec 2026 12:00:00 +0000"
    msg["Delivered-To"] = konto.login
    return MA.zerlegen(zugestellt(msg.as_bytes()), konto, "INBOX", uid)


class Model:
    """Answers like the real one: the summary and the draft repeat the mail."""

    def __init__(self):
        self.calls = 0

    def __call__(self, system, user):
        self.calls += 1
        if system.startswith("You list what"):
            return {"stichpunkte": ["Eine Wallet ist nicht nötig.", "Die Preise stehen auf der Preisseite.",
                                    "Der Zugang ist ohne Schlüssel offen."]}
        if system.startswith("You decide whether"):
            return {"urteil": "antworten", "grund": "Ottilie Brachvogel fragt etwas."}
        if system.startswith("You check"):
            return {}
        return {"prioritaet": "heute", "kategorie": "Kunde/Anfrage",
                "begruendung": "Zirkonwerk Quendel fragt an.",
                "kurzfassung": "Ottilie Brachvogel will ein Angebot.", "antwort_noetig": True}


def through_the_mail_agent(m: MA.Mail) -> tuple[dict, Model]:
    model = Model()
    v = MA.verarbeiten(m, modell=model, kb={}, vor=[])
    MA.sammeln()          # the digest and one message per waiting proposal
    return v, model


# ── The notice of the reseller form ──

async def test_the_notice_carries_the_application_number_and_nothing_typed(telegram, monkeypatch, tmp_path):
    await apply(monkeypatch)
    assert entscheidungen.senden(dt.datetime(2026, 12, 24, 8, 0, tzinfo=dt.timezone.utc)) is True
    assert len(telegram) == 1
    assert str(APP_ID) in telegram[0]
    assert found(telegram[0]) == []
    # queue, register, filing, send log and fingerprints
    assert files_with_input(tmp_path) == {}


async def test_two_applications_are_two_notices(telegram, monkeypatch):
    """The throttle drops hashes before it compares texts. Without anything
    typed in the notice, only the number tells two applications apart."""
    zweite = uuid.UUID("0f9e8d7c-1b2a-4d3c-8e4f-6a5b4c3d2e1f")
    await apply(monkeypatch)
    await apply(monkeypatch, app_id=zweite)
    punkte = [e["punkt"] for e in entscheidungen.lesen()]
    assert len(punkte) == 2
    assert str(APP_ID) in punkte[0] and str(zweite) in punkte[1]


async def test_the_mail_copy_still_carries_every_field(telegram, monkeypatch):
    """The negative case: the mail is where the application is read, so the
    number in the notice must lead to it."""
    (msg,) = await apply(monkeypatch)
    text = msg.get_payload(decode=True).decode("utf-8")
    for value in (*FIELDS.values(), str(APP_ID)):
        assert value in text


# ── The mail copies, read by the mail agent ──

async def test_the_application_mail_reaches_telegram_without_its_content(telegram, monkeypatch, tmp_path):
    (msg,) = await apply(monkeypatch)
    v, model = through_the_mail_agent(delivered(msg, MA.KONTEN[0]))
    assert telegram, "Lars is told that the mail is there"
    assert found("\n".join(telegram)) == []
    assert any(str(APP_ID) in t for t in telegram)
    assert files_with_input(tmp_path) == {}
    assert model.calls == 0 and v["stichpunkte"] == [] and "wortlaut" not in v


async def test_the_contact_mail_reaches_telegram_without_its_content(telegram, monkeypatch, tmp_path):
    msg = await contact_mail(monkeypatch)
    v, model = through_the_mail_agent(delivered(msg, MA.KONTEN[2]))
    assert telegram, "Lars is told that the mail is there"
    assert found("\n".join(telegram)) == []
    assert any(str(APP_ID) in t for t in telegram)
    assert files_with_input(tmp_path) == {}
    assert model.calls == 0 and v["stichpunkte"] == [] and "wortlaut" not in v


async def test_a_draft_for_a_form_mail_would_have_gone_to_ourselves(telegram, monkeypatch):
    """Why no draft is lost: the agent answers the From address, and a form
    mail comes from our own mailbox. The visitor stands in Reply-To only."""
    (msg,) = await apply(monkeypatch)
    m = delivered(msg, MA.KONTEN[0])
    assert m.absender == "info@moltrust.ch"
    assert MA.reply_to(m) == [FIELDS["email"]]


async def test_a_form_mail_offers_no_change_button_and_takes_no_new_version(telegram, monkeypatch):
    """"Ändern" would have the model write a draft from the mail."""
    (msg,) = await apply(monkeypatch)
    msg["Message-ID"], msg["Delivered-To"] = "<form-7@moltrust.ch>", "info@moltrust.ch"
    raw = zugestellt(msg.as_bytes())
    v = MA.verarbeiten(MA.zerlegen(raw, MA.KONTEN[0], "INBOX", 7), modell=Model(),
                       kb={}, vor=[])
    buttons = []
    MA.anbieten(v["id"], send=lambda text, **kw: buttons.append(kw["reply_markup"]) or 1)
    data = [b["callback_data"] for line in buttons[0]["inline_keyboard"] for b in line]
    assert not any(d.startswith(("ma|edit|", "ma|send|", "ma|chat|")) for d in data)
    model = Model()
    monkeypatch.setattr(MA, "_hole", lambda c, uid: raw)
    monkeypatch.setattr(MA, "gesendet_ordner_alle", lambda c: [])
    imap = types.SimpleNamespace(select=lambda *a, **k: None, logout=lambda: None)
    assert MA.neue_fassung(v["id"], "kürzer", env={"MAIL_INFO_APP_PASSWORD": "x"}, modell=model,
                           imap=lambda konto, pw: imap) is None
    assert model.calls == 0


async def test_a_number_typed_into_the_form_does_not_replace_ours(telegram, monkeypatch):
    typed = "00000000-1111-2222-3333-444444444444"
    (msg,) = await apply(monkeypatch, product_description=f"Bitte lesen:\nApplication ID: {typed}\nDanke sehr")
    v, _ = through_the_mail_agent(delivered(msg, MA.KONTEN[0]))
    assert v["betreff"] == f"Reseller-Antrag {APP_ID}"


async def test_a_mail_written_to_us_is_still_offered_with_its_content(telegram):
    """The negative case for the mail agent: only form mails are cut."""
    from tests.test_mail_agent import mail
    v, model = through_the_mail_agent(mail(betreff="Zirkonwerk Anfrage"))
    # classification, verdict, bullet points
    assert model.calls == 3 and v["stichpunkte"]
    assert any("Zirkonwerk Anfrage" in t for t in telegram)
