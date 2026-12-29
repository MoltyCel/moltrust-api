"""The verdict inside the mail agent: thread, change request, invariant (ops MAIL-AGENT-URTEIL-1228).

The rules alone are tested in tests/test_mail_urteil_1228.py, the four mails of
the order in tests/test_mail_four_cases_1228.py. Everything here is invented and
nothing reaches a network.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from agents import mail_agent as MA
from tests.test_mail_agent import ENV, Imap, roh, scan_pass, zugestellt
from tests.test_mail_four_cases_1228 import FAELLE, SCHLUSS, durchlauf, modell, vorbereiten

KONTO = MA.KONTEN[0]


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    vorbereiten(tmp_path, monkeypatch)
    return tmp_path


def _mail(**kw):
    return MA.zerlegen(zugestellt(roh(**kw)), KONTO, "INBOX", 9)


def test_a_commitment_in_the_mail_that_opened_the_thread_is_read():
    """Lars' first mail of a thread refers to none; only its own Message-ID ties it to the answer."""
    c = Imap(gesendet={3: roh(von="Lars <lars@moltrust.ch>", an="kim@partner.example", refs="",
                              text="Hi Kim,\n\nI will list your marketplace in January.\n\nLars",
                              mid="<lars-1@moltrust.ch>", datum="Mon, 28 Dec 2026 00:55:00 +0000")})
    g = MA.gesendet_lesen(c, MA._jetzt())
    n, = MA.lars_im_faden(c, "INBOX", _mail(refs="<lars-1@moltrust.ch>", mid="<neu@example.org>"), g, KONTO)
    assert n.datum.startswith("2026-12-28") and "I will list your marketplace" in n.text
    assert MA.lars_im_faden(c, "INBOX", _mail(refs="<other@example.org>", mid="<o@example.org>"), g, KONTO) == []


def _neu(vid, aenderung, fall, monkeypatch):
    monkeypatch.setattr(MA, "_kb_laden", dict)
    raw = zugestellt(roh(von=fall["von"], betreff=fall["betreff"], text=fall["text"], mid="<neu@example.org>"))
    return MA.neue_fassung(vid, aenderung, env=ENV, modell=modell(fall), scan=scan_pass,
                           imap=lambda k, pw: Imap(mails={10: raw}), anbieten_fn=lambda x: True)


def test_a_change_ordered_by_lars_drafts_in_spite_of_the_verdict(monkeypatch):
    fall = dict(FAELLE["kampagne"], entwurf="Hi Val,\n\nwe run no campaign." + SCHLUSS)
    durchlauf(fall)
    vid, = MA._lesen_json(MA.VORSCHLAEGE)
    assert _neu(vid, "", fall, monkeypatch) is None                 # nobody ordered it: the verdict holds
    neu = _neu(vid, "Schreib, dass es keine Kampagne gibt.", fall, monkeypatch)
    n = MA._lesen_json(MA.VORSCHLAEGE)[neu]
    assert n["entwurf"] == fall["entwurf"] and n["urteil"]["wert"] == "antworten" and n["urteil"]["unbelegt"]


def test_a_draft_of_commitments_only_becomes_a_check():
    v, karte, _ = durchlauf(dict(FAELLE["partner"], entwurf="Hi Kim,\n\nI will list your marketplace." + SCHLUSS))
    assert v["entwurf"] is None and "Urteil: erst prüfen." in karte and "I will list your marketplace." in karte


def test_the_job_name_counts_only_when_the_master_order_knows_it():
    class Abgleich:
        _auftrag = "## MAIL-VORLAGEN-1227 — Vorlagen\n"
    m = _mail(betreff="Question (MAIL-VORLAGEN-1227)")
    assert MA.eigene_probe(m, Abgleich()) and MA.eigene_probe(m) is None


def test_a_forged_own_address_is_no_test_mail():
    m = _mail(von="Lars <lars@moltrust.ch>", kopf={
        "Authentication-Results": "mx.infomaniak.com; dmarc=fail header.from=moltrust.ch"})
    assert MA.eigene_probe(m) is None and MA.einordnen(m).kategorie != "intern"


@pytest.mark.parametrize("cc,soll", [
    ("sg17@lists.itu.int", True), ("wg@lists.openid.net", True), ("team@example.org", False)])
def test_a_group_of_itu_or_openid_in_cc_counts_as_a_list(cc, soll):
    e = MA.Einordnung("Woche", "Partner", "", "", "en", True, "modell")
    assert MA.an_gremium(_mail(kopf={"Cc": cc}), e) is soll


# ── Invariant c-mail-karte-mit-urteil over the stored records ──

KARG = {"kategorie": "Partner", "prioritaet": "Woche", "empfaenger": "info@moltrust.ch",
        "absender": "a@example.org", "absender_name": "", "betreff": "x", "kurzfassung": "", "begruendung": "",
        "entwurf": None}


@pytest.mark.parametrize("name", ["liste", "partner", "kampagne"])
def test_the_invariant_is_quiet_after_a_run_and_red_for_a_later_card_without_a_verdict(name, capsys):
    durchlauf(FAELLE[name])
    assert MA.main(["--pruefe-urteil"]) == 0
    d = dict(MA._lesen_json(MA.VORSCHLAEGE), **{"b" * 32: dict(KARG, erstellt_at=MA._iso())})
    MA._schreiben_json(MA.VORSCHLAEGE, d)
    capsys.readouterr()
    assert MA.main(["--pruefe-urteil"]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "1"


def test_the_invariant_catches_a_build_that_writes_no_verdict_at_all():
    MA._schreiben_json(MA.VORSCHLAEGE, {"a" * 32: dict(KARG, erstellt_at="2026-12-29T00:00:00+00:00")})
    assert MA.pruefe_urteil() == []
    MA._schreiben_json(MA.VORSCHLAEGE, {"a" * 32: dict(KARG, erstellt_at="2027-01-03T00:00:00+00:00")})
    assert len(MA.pruefe_urteil()) == 1


def test_the_invariant_file_names_the_flag():
    text = (Path(__file__).parent.parent / "docs/invariants/c-mail-karte-mit-urteil.yaml").read_text(encoding="utf-8")
    assert "--pruefe-urteil" in text and "MAIL-AGENT-URTEIL-1228" in text
