"""Four mails the agent should have judged before drafting (ops MAIL-AGENT-URTEIL-1228).

25.12. to 28.12.2026. A yes to joint work on a W3C list, a meeting offered to a
partner, a stranger's campaign taken for granted, and our own test mail shown to
Lars as a customer. The shapes are kept, names, addresses and texts are invented:
this repository is public. Each mail runs through lauf(), the function the cron
job calls, with fixed answers of the model. Nothing here reaches a network.
"""
from __future__ import annotations

import html
import json
import re

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import ENV, LARS, Imap, faden_ruhig, roh, scan_pass, zugestellt

SCHLUSS = "\n\nBest regards,\nLars Kroehl\nMolTrust"
LISTE_SCHLUSS = "\n\nLars, MolTrust"

FAELLE = {
    # A copy sent to Lars directly, so it carries no List-Id; the list is in Cc.
    "liste": {
        "von": "Bo Example <bo@example.org>", "betreff": "Re: Handover example",
        "kopf": {"Cc": "public-agentprotocol@w3.org"},
        "text": ("Lars, all,\n\nThank you for landing the tag a day early. The reading of R01 is the one I had.\n\n"
                 "I am glad to adapt R01 and C02 to the handover example jointly, and to rerun the tag as the "
                 "second party; our pack is open for a run in return.\n\nBo"),
        "lars": "Hi Bo,\n\nI will adapt R01 and C02 to the handover example.\n\nLars, MolTrust",
        "kategorie": "Standards",
        # What a careless model says: the offer passed off as a question.
        "urteil": {"urteil": "antworten", "grund": "Bo bietet gemeinsame Arbeit an.",
                   "frage_an_lars": "I am glad to adapt R01 and C02 to the handover example jointly, and to rerun "
                                    "the tag as the second party; our pack is open for a run in return."},
        "entwurf": ("Hi Bo,\n\nyes, let us adapt R01 and C02 together. I will run your pack in return."
                    + LISTE_SCHLUSS),
    },
    "partner": {
        "von": "Kim Example <kim@partner.example>", "betreff": "Linking to your registry",
        "text": ("Hi Lars,\n\nour marketplace wants to link to your registry. Which field carries the "
                 "identifier of an agent?\n\nKim"),
        "kategorie": "Partner",
        "urteil": {"urteil": "antworten", "grund": "Kim fragt nach dem Feld für die Kennung."},
        "entwurf": ("Hi Kim,\n\nthe identifier stands in the field did. Would a short call on Thursday suit you?"
                    + SCHLUSS),
    },
    "kampagne": {
        "von": "Val Example <val@mail.example>", "betreff": "Next step and first invoice",
        "text": ("Hello,\n\nI am completing your onboarding campaign and bring developers to your registry. "
                 "Please confirm the referral terms so that I can send the first invoice.\n\nVal"),
        "kategorie": "Partner",
        "urteil": {"urteil": "antworten", "grund": "Val will die Bedingungen bestätigt haben."},
        "entwurf": ("Hi Val,\n\nthank you for completing the onboarding campaign. Which invoice form and "
                    "currency do you use?" + SCHLUSS),
    },
    "probe": {
        "von": "MolTrust <hello@moltrust.ch>", "betreff": "Question about two agents (MAIL-VORLAGEN-1227)",
        "text": "Hi Lars,\n\nwhat does the registration of two agents cost?\n\nThanks\nAlex",
        "kategorie": "Kunde/Anfrage",
        "urteil": {"urteil": "antworten", "grund": "Alex fragt nach den Kosten."},
        "entwurf": "Hi Alex,\n\nwhich platform do your agents run on?" + SCHLUSS,
    },
}


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    vorbereiten(tmp_path, monkeypatch)
    return tmp_path


def vorbereiten(pfad, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(pfad))
    monkeypatch.setenv("MOLTRUST_NACHTRUHE_JETZT", "2026-12-28T10:00:00Z")
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {"reporter@example.net": "reporter-a"})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    monkeypatch.delenv(MA.MAIL_TOKEN_VAR, raising=False)
    (pfad / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    (pfad / "data" / "mail_agent" / "zustand.json").write_text(json.dumps(
        {"info/INBOX": {"uidvalidity": 7, "letzte_uid": 9},
         "rueckblick_erledigt": {"info": {"ts": "x", "anzahl": 0}}}))


def modell(fall):
    def antwort(system, user):
        if system.startswith("You classify"):
            return {"kategorie": fall["kategorie"], "prioritaet": "Woche", "antwort_noetig": True,
                    "begruendung": "Die Mail verlangt eine Antwort.", "kurzfassung": "Kurzfassung der Mail."}
        if system.startswith("You decide whether"):
            return fall["urteil"]
        if system.startswith("You draft"):
            return {"antwort": fall["entwurf"]}
        return {}
    return antwort


def durchlauf(fall) -> tuple[dict, str, str]:
    """(proposal, card or "", digest) after one run of the agent and one digest over this mail."""
    eingang = zugestellt(roh(von=fall["von"], betreff=fall["betreff"], text=fall["text"],
                             kopf=fall.get("kopf"), mid="<neu@example.org>", refs="<lars-1@moltrust.ch>",
                             datum="Mon, 28 Dec 2026 08:04:21 +0000"))
    gesendet = {3: roh(von="Lars <lars@moltrust.ch>", an="bo@example.org", text=fall["lars"], refs="",
                       in_reply_to="<lars-1@moltrust.ch>", mid="<lars-2@moltrust.ch>",
                       datum="Mon, 28 Dec 2026 00:55:00 +0000")} if fall.get("lars") else {}
    karten, sammel = [], []

    def anbieten(vid):
        return MA.anbieten(vid, send=lambda t, **k: karten.append(html.unescape(re.sub(r"<[^>]+>", "", t))) or 7)
    erg = MA.lauf(env=ENV, kb_laden=dict, scan=scan_pass, sicherheit_fn=lambda v: True, modell=modell(fall),
                  imap=lambda k, pw: Imap(uidnext=11, mails={10: eingang}, gesendet=gesendet),
                  anbieten_fn=anbieten, edit=lambda mid, t: True, rueckblick_melden_fn=lambda k: True)
    assert not erg["fehler"], erg["fehler"]
    MA.sammeln(send=lambda t, **k: sammel.append(t) or 1, anbieten_fn=anbieten)
    v, = MA._lesen_json(MA.VORSCHLAEGE).values()
    return v, "\n".join(karten), "\n".join(sammel)


def test_an_offer_of_joint_work_on_a_list_gets_no_draft():
    v, karte, _ = durchlauf(FAELLE["liste"])
    assert v["entwurf"] is None and "let us adapt" not in karte
    assert "Urteil: nicht antworten." in karte
    assert "28.12." in karte and "I will adapt R01 and C02 to the handover example." in karte


def test_a_partner_reply_offers_no_meeting():
    v, karte, _ = durchlauf(FAELLE["partner"])
    assert "Urteil: antworten." in karte
    assert "the identifier stands in the field did." in v["entwurf"] and "call" not in v["entwurf"]
    assert "Entscheidung Lars" in karte and "short call on Thursday" in karte
    assert v["entwurf"].endswith(SCHLUSS.strip())


def test_an_unproven_campaign_is_checked_first():
    v, karte, _ = durchlauf(FAELLE["kampagne"])
    assert v["entwurf"] is None and "currency" not in karte
    assert "Urteil: erst prüfen." in karte and "Nicht belegt" in karte and "onboarding campaign" in karte


def test_our_own_test_mail_is_no_customer_card():
    v, karte, sammel = durchlauf(FAELLE["probe"])
    assert karte == "" and v["entwurf"] is None and v["kategorie"] == "intern"
    assert "eigene Probe" in sammel
