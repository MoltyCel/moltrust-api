"""Mail agent: no reply drafts for noreply senders (ops MAIL-NOREPLY-1, 18.12.2026).

Occasion: a Fiverr notice from <noreply@e.fiverr.com> got a reply draft to that
address. Such mail is reported with its summary and the platform domain, no
draft, no scan. Nothing here reaches a network.
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import ENV, Modell, faden_ruhig, mail

FIVERR = dict(von="Fiverr <noreply@e.fiverr.com>", an="lars@moltrust.ch",
              betreff="You’ve got new messages from Plein Haus",
              text="Hi, you have new messages from Plein Haus. Reply on Fiverr to keep "
                   "the conversation going.")


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: "4242")
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)  # own tests: test_mail_abgleich.py
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.mark.parametrize("adr", [
    "noreply@e.fiverr.com", "NoReply@Fiverr.com", "no-reply@mail.example.org",
    "no_reply@a.b.example.net", "donotreply@x.example", "Do-Not-Reply@sub.x.example",
    "DONOTREPLY@X.EXAMPLE", "noreply+abc@x.example", "billing-noreply@x.example",
    "123+user@users.noreply.github.com"])
def test_noreply_local_parts_any_case_any_subdomain(adr):
    assert MA.ist_noreply(adr)


@pytest.mark.parametrize("adr", [
    "anna@example.org", "notifications@github.com", "replyto@x.example",
    "norepair@x.example", "pianoreply@x.example", "", "noreply"])
def test_ordinary_addresses_are_not_noreply(adr):
    assert not MA.ist_noreply(adr)


def test_platform_is_the_domain_without_subdomain():
    assert MA.plattform("noreply@e.fiverr.com") == "fiverr.com"
    assert MA.plattform("noreply@github.com") == "github.com"
    assert MA.plattform("no-reply@mail.shop.co.uk") == "shop.co.uk"


def test_fiverr_case_of_18_12_gets_summary_and_platform_but_no_draft():
    modell = Modell(kategorie="Kunde/Anfrage", prioritaet="heute", noetig=True)
    v = MA.verarbeiten(mail(**FIVERR), modell=modell, kb={}, vor=[])
    assert v["entwurf"] is None and v["scan"] is None and not v["scan_ok"]
    assert not any(a.startswith("You list what") for a in modell.aufrufe)
    assert v["kurzfassung"] == "Will einen Testzugang."      # summary as before
    assert v["noreply"] == "fiverr.com"
    assert "fiverr.com" in v["hinweis"] and "noreply@e.fiverr.com" in v["hinweis"]
    assert v["status"] == "ohne_vorschlag"
    zeile = MA._zeilen(MA.EINORDNUNG)[-1]
    assert zeile["noreply"] is True
    # The digest names the platform.
    gesendet = []
    MA.sammeln(send=lambda t, **k: gesendet.append(t) or 1, anbieten_fn=lambda v: True)
    assert "noreply, Plattform fiverr.com" in gesendet[0]
    assert MA.pruefe_noreply() == []


def test_github_notification_with_noreply_reply_to_gets_no_draft():
    m = mail(von="GitHub <notifications@github.com>", betreff="[MoltyCel/x] New issue (#5)",
             text="Someone opened an issue. Reply to this email directly or view it on GitHub.",
             kopf={"Reply-To": "MoltyCel/x <noreply@github.com>"})
    assert MA.reply_to(m) == ["noreply@github.com"]
    assert MA.noreply_adresse(m) == "noreply@github.com"     # Reply-To before From
    v = MA.verarbeiten(m, modell=Modell(noetig=True), kb={}, vor=[])
    assert v["entwurf"] is None and v["stichpunkte"] == []
    assert v["noreply"] == "github.com" and v["reply_to"] == "noreply@github.com"


def test_noreply_from_with_personal_reply_to_still_gets_no_draft():
    # _antwort_mail writes to From; a draft would reach the noreply address.
    m = mail(von="Form <no-reply@forms.example>", kopf={"Reply-To": "anna@example.org"})
    v = MA.verarbeiten(m, modell=Modell(), kb={}, vor=[])
    assert v["entwurf"] is None and v["noreply"] == "forms.example"


def test_ordinary_sender_still_gets_a_card_with_points():
    v = MA.verarbeiten(mail(), modell=Modell(), kb={}, vor=[])
    assert v["stichpunkte"] and v["noreply"] is None and v["status"] == "wartet"
    assert MA.pruefe_noreply() == []


def test_urgent_noreply_mail_is_offered_without_draft_and_without_edit_button():
    v = MA.verarbeiten(mail(**FIVERR), modell=Modell(prioritaet="sofort"), kb={}, vor=[])
    assert v["status"] == "wartet" and v["entwurf"] is None
    markups = []
    assert MA.anbieten(v["id"], send=lambda t, **k: markups.append(k["reply_markup"]) or 5)
    knoepfe = [b["callback_data"] for z in markups[0]["inline_keyboard"] for b in z]
    assert not any("|send|" in k or k.startswith(MA.PREFIX + "send") for k in knoepfe)
    assert not any(k.startswith(MA.PREFIX + "edit") for k in knoepfe)
    assert MA.neue_fassung(v["id"], "bitte antworten", env=ENV, modell=Modell()) is None


def test_send_to_noreply_is_refused_even_with_a_draft():
    v = MA.verarbeiten(mail(), modell=Modell(), kb={}, vor=[])
    with MA._vorschlaege_gesperrt() as d:
        d[v["id"]].update({"status": "offen", "absender": "noreply@e.fiverr.com"})
    with pytest.raises(MA.VersandVerweigert, match="noreply"):
        MA.senden(v["id"], "f1", smtp=lambda *a: None, ablegen=lambda *a: "Sent", env=ENV,
                  freigeschaltet=True)


def test_invariant_finds_points_or_a_send_to_noreply(root):
    v = MA.verarbeiten(mail(), modell=Modell(), kb={}, vor=[])
    with MA._vorschlaege_gesperrt() as d:
        d[v["id"]]["reply_to"] = "noreply@github.com"
        # A proposal from before the fix (no "reply_to" key) is not judged.
        d["alt"] = {"absender": "noreply@e.fiverr.com", "entwurf": "Hi"}
    (root / "data" / "mail_agent" / "versand.jsonl").write_text(
        json.dumps({"message_id": "<m1>", "empfaenger": "no-reply@x.example"}) + "\n")
    befunde = MA.pruefe_noreply()
    assert len(befunde) == 2
    assert MA.main(["--pruefe-noreply"]) == 1
