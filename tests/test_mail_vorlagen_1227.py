"""Lars gets no usable reply drafts from the mail agent (ops MAIL-VORLAGEN-1227, 27.12.2026).

Since 22.12.2026 every draft was blocked by rule (u), g_echo, and drafts below
"sofort" waited for the digest at 08:00 and 20:00 UTC, by which time Lars had
answered some of them. These tests replay both through the functions the cron
job calls. The scan rule itself is not touched: tests/test_voicegate_echo_1221.py
stays as it is. The mails are invented. Nothing here reaches a network.
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import ENV, LARS, Imap, Modell, faden_ruhig, mail, roh, scan_pass

SCHLUSS = "\n\nBest regards,\nLars Kroehl\nMolTrust"
FRAGE = ("Hi Lars,\n\nwe would like to run your check on the registration route of our agent platform "
         "in January. Does it cover agents without a wallet, and who would be our contact?\n\nThanks\nAnna")
# The two shapes g_echo refused in every draft since 22.12.: the sender's own
# words handed back, and "will come back to you" without a date, which the
# drafting prompt asked for.
ECHO = ("Hi Anna,\n\nthank you for your mail about the registration route of our agent platform. "
        "I will come back to you on the wallet question." + SCHLUSS)
GUT = "Hi Anna,\n\nyes, a wallet is optional there. Which week in January suits you?" + SCHLUSS


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {"reporter@example.net": "reporter-a"})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    monkeypatch.delenv(MA.MAIL_TOKEN_VAR, raising=False)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "mail_agent" / "zustand.json").write_text(json.dumps(
        {"info/INBOX": {"uidvalidity": 7, "letzte_uid": 9},
         "rueckblick_erledigt": {"info": {"ts": "x", "anzahl": 0}}}))
    return tmp_path


class Schreiber(Modell):
    """Answers each drafting call with the next text; keeps what it was asked."""

    def __init__(self, *antworten, **kw):
        super().__init__(**kw)
        self.antworten, self.fragen, self.systeme = list(antworten), [], []

    def __call__(self, system, user):
        if system.startswith("You classify"):
            return super().__call__(system, user)
        self.fragen.append(user)
        self.systeme.append(system)
        return {"antwort": self.antworten[min(len(self.fragen), len(self.antworten)) - 1]}


def _verarbeiten(*antworten, kategorie="Partner", scan=scan_pass, **kw):
    modell = Schreiber(*antworten, kategorie=kategorie, prioritaet="Woche")
    v = MA.verarbeiten(mail(text=FRAGE), modell=modell, kb={}, vor=[], scan=scan, **kw)
    return v, modell


def _karte(v):
    gesendet = []
    assert MA.anbieten(v["id"], send=lambda t, **k: gesendet.append((t, k["reply_markup"])) or 7)
    text, markup = gesendet[0]
    return text, [b["callback_data"].split("|")[1] for z in markup["inline_keyboard"] for b in z]


def _lauf(mails, modell=None, **kw):
    angeboten = []
    erg = MA.lauf(env=ENV, kb_laden=dict, scan=scan_pass, sicherheit_fn=lambda v: True,
                  imap=lambda k, pw: Imap(uidnext=max(mails) + 1, mails=mails),
                  modell=modell or Schreiber(GUT, kategorie="Partner", prioritaet="Woche"),
                  anbieten_fn=lambda vid: angeboten.append(vid) or True, edit=lambda mid, t: True,
                  rueckblick_melden_fn=lambda k: True, **kw)
    assert not erg["fehler"], erg["fehler"]
    return angeboten


# ── A blocked draft is written again with the reason ──

def test_a_blocked_draft_is_rewritten_with_the_reason():
    v, modell = _verarbeiten(ECHO, GUT)
    assert v["scan_ok"], v["scan"]
    assert v["entwurf"] == GUT
    assert len(modell.fragen) == 2
    assert "Ankündigung ohne Datum" in modell.fragen[1] and "g_echo" in modell.fragen[1]


def test_the_prompt_does_not_ask_for_what_the_scan_refuses():
    _, modell = _verarbeiten(GUT)
    assert "says Lars will come back" not in modell.systeme[0]


# ── Still blocked: the card says in one sentence what is missing ──

@pytest.mark.parametrize("kategorie", ["Partner", "Kunde/Anfrage"])
def test_a_draft_that_stays_blocked_reaches_lars_with_a_plain_sentence(kategorie):
    v, _ = _verarbeiten(ECHO, kategorie=kategorie)
    assert not v["scan_ok"]
    text, knoepfe = _karte(v)
    assert "chat" in knoepfe and "send" not in knoepfe
    assert "g_echo" not in text
    assert "ohne ein Datum zu nennen" in text and "wiederholt die Mail des Absenders" in text
    assert "will come back to you" in text               # the draft itself is on the card


# ── A mail to Lars that needs a reply does not wait for the digest ──

def test_a_direct_mail_is_offered_in_the_same_run():
    assert len(_lauf({10: roh(text=FRAGE)})) == 1


def test_a_card_put_off_with_spaeter_comes_back_as_a_new_message():
    """app/notify.py sends the same text once; the second card has to differ."""
    v, _ = _verarbeiten(GUT)
    erste, _ = _karte(v)
    with MA._vorschlaege_gesperrt() as d:
        d[v["id"]]["status"] = "spaeter"
    zweite, _ = _karte(v)
    assert notify.fingerprint(erste) != notify.fingerprint(zweite)
