"""The verdict inside the mail agent: thread, change request, invariant (ops MAIL-AGENT-URTEIL-1228).

The rules alone are tested in tests/test_mail_urteil_1228.py, the mails of the
order in tests/test_mail_neun_faelle_1230.py. Everything here is invented and
nothing reaches a network.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from agents import mail_agent as MA
from tests.test_mail_agent import ENV, Imap, roh, zugestellt
from tests.test_mail_neun_faelle_1230 import FAELLE, durchlauf, modell, punkt, vorbereiten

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
    return MA.neue_fassung(vid, aenderung, env=ENV, modell=modell(fall),
                           imap=lambda k, pw: Imap(mails={fall["uid"]: raw}), anbieten_fn=lambda x: True)


def test_a_change_ordered_by_lars_brings_points_in_spite_of_the_verdict(monkeypatch):
    fall = dict(FAELLE["info-5142"], punkte=[
        punkt("Eine Kampagne gibt es nicht."), punkt("Rechnungen sind deshalb nicht vorgesehen."),
        punkt("Das Partnerprogramm steht auf der Partnerseite."), punkt("Eine Provision zusagen.", bindet=True)])
    durchlauf(fall)
    vid, = MA._lesen_json(MA.VORSCHLAEGE)
    assert _neu(vid, "", fall, monkeypatch) is None                 # nobody ordered it: the verdict holds
    neu = _neu(vid, "Schreib, dass es keine Kampagne gibt.", fall, monkeypatch)
    d = MA._lesen_json(MA.VORSCHLAEGE)
    assert d[vid]["status"] == "ersetzt" and d[neu]["fassung"] == 2 and d[neu]["entwurf"] is None
    assert len(d[neu]["stichpunkte"]) == 3 and "Provision" in d[neu]["entscheiden"][0]
    assert d[neu]["urteil"]["wert"] == "antworten" and d[neu]["urteil"]["unbelegt"]
    assert MA.pruefe_urteil() == []


def test_points_that_only_commit_become_a_check():
    v, karten, _ = durchlauf(dict(FAELLE["hello-149"], punkte=[punkt("Die Aufnahme in die Liste zusagen."),
                                                               punkt("Ein Gespräch vorschlagen.")]))
    assert v["stichpunkte"] == [] and v["ohne_punkte"] and v["urteil"]["wert"] == "erst prüfen" and v["pruefung"]
    assert "Die Aufnahme in die Liste zusagen." in karten[-1][0].split("Offen für dich")[1]
    assert MA.pruefe_urteil() == []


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
        "entwurf": None, "status": "wartet"}


@pytest.mark.parametrize("name", [n for n in FAELLE if FAELLE[n]["soll"]])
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
    assert "--pruefe-urteil" in text and "MAIL-AGENT-KARTE-1230" in text
