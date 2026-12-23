"""Mail agent: the signature form follows the target address (ops MAILAGENT-SIGNATUR-1221).

21.12.2026: a draft in the thread "Call for review on ICON Draft Charter
Proposal", to bill.wu@huawei.com with icon@ietf.org in Cc, ended with "Best
regards, Lars Kroehl, MolTrust". In IETF and W3C groups Lars signs "Lars,
MolTrust" (ops/sprachregeln.md, 2026-12-17). The form came from the List-Id of
the mail answered, and a copy that reaches Lars directly carries none.

Covered: the ICON case (form and scan), the case outside, a forced mismatch
in both directions, the group list as configuration (new lists, an added
address without code change, an unreadable file blocks), negative cases for
the address match, and the invariant c-mail-signatur-nach-ziel with a finding
and a quiet case. Nothing here reaches a network.
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import LARS, Modell, faden_ruhig, mail, scan_pass

LARS_ID = MA.IDENTITAETEN["lars@moltrust.ch"]
GRUPPE = "Hi Qin,\n\nThank you for updating Deliverable 2.\n\nLars, MolTrust"
AUSSEN = "Hi Qin,\n\nThank you for updating Deliverable 2.\n\nBest regards,\nLars Kroehl\nMolTrust"


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


def icon_mail():
    """As measured 21.12.2026 (info UID 4787): from a person, the group in Cc, no List-Id."""
    return mail(von="Qin Wu <bill.wu@huawei.com>", an="lars@moltrust.ch",
                betreff="RE: ICON Re: Call for review on ICON Draft Charter Proposal",
                kopf={"Cc": "icon@ietf.org, Danyang <danyang@example.cn>"},
                text="Lars, we updated Deliverable 2. Do you view the boundary with AUDIT differently?")


def anna_mail():
    return mail(von="Anna Muster <anna@example.org>", an="lars@moltrust.ch")


# ── The form follows the target addresses ──

def test_icon_case_targets_include_the_group_in_cc_and_get_the_group_form():
    m = icon_mail()
    assert not MA.standard_liste(m) and MA.listenpost(m) is None   # the old rule saw no group
    assert MA.ziel_adressen(m) == ["bill.wu@huawei.com", "icon@ietf.org", "danyang@example.cn"]
    assert MA._schluss(m, LARS_ID) == "Lars, MolTrust"


def test_mail_outside_the_groups_gets_best_regards_and_the_name_block():
    m = anna_mail()
    assert MA.ziel_adressen(m) == ["anna@example.org"]       # our own address left out
    assert MA._schluss(m, LARS_ID) == "Best regards,\nLars Kroehl\nMolTrust"
    kri = MA.IDENTITAETEN["kersten.kroehl@cryptokri.ch"]
    assert MA._schluss(m, kri) == "Best regards,\nLars Kersten Kroehl\nCryptoKRI GmbH"


def test_draft_prompt_names_the_form_of_the_target():
    gesehen = []

    def modell(system, user):
        gesehen.append(system)
        return {"antwort": GRUPPE}
    e = MA.Einordnung("Woche", "Standards", "x", "y", "en", True, "modell")
    assert MA.entwerfen(icon_mail(), e, modell) == GRUPPE
    assert "End the reply with exactly these lines:\nLars, MolTrust\n" in gesehen[0]
    assert "Best regards," not in gesehen[0]
    MA.entwerfen(anna_mail(), e, modell)
    assert "End the reply with exactly these lines:\nBest regards,\nLars Kroehl\nMolTrust\n" in gesehen[1]


# ── The pre-send scan fails a form that does not fit ──

def _scan(entwurf, m):
    gut = {"geprueft": True, "juenger": 0, "kopfzeile": "k", "juengste_datum": "d",
           "juengste_absender": "a", "archiv": "x"}
    return MA.pflichtscan(MA.scan_text(entwurf, m.empfaenger), scan=scan_pass, faden=gut,
                          entwurf=entwurf, ziel=MA.ziel_adressen(m), empfaenger=m.empfaenger,
                          eingang=m.text)


def test_scan_fails_the_icon_draft_of_21_december_and_passes_the_group_form():
    ok, zeile = _scan(AUSSEN, icon_mail())
    assert not ok and MA.SIGNATUR_REGEL in zeile and "icon@ietf.org" in zeile
    ok, zeile = _scan(GRUPPE, icon_mail())
    assert ok and MA.SIGNATUR_REGEL not in zeile


def test_scan_fails_the_group_form_outside_the_groups_and_passes_best_regards():
    ok, zeile = _scan(GRUPPE, anna_mail())
    assert not ok and MA.SIGNATUR_REGEL in zeile
    ok, zeile = _scan(AUSSEN, anna_mail())
    assert ok and MA.SIGNATUR_REGEL not in zeile


def test_scan_fails_a_closing_above_the_group_signature():
    for gruss in ("Best regards,", "Cheers", "Viele Grüße", "Thanks,"):
        ok, zeile = _scan(f"Hi Qin,\n\nThe text moves.\n\n{gruss}\nLars, MolTrust", icon_mail())
        assert not ok and "Grußformel" in zeile, gruss
    # A sentence that opens with a thank-you is body text, not a closing.
    ok, zeile = _scan("Hi Qin,\n\nThank you for updating Deliverable 2.\nLars, MolTrust", icon_mail())
    assert ok, zeile


def test_scan_fails_without_draft_or_targets():
    assert MA.signatur_pruefen(None, ["anna@example.org"], "lars@moltrust.ch")[0] == "fail"
    assert MA.signatur_pruefen(AUSSEN, [], "lars@moltrust.ch")[0] == "fail"
    ok, zeile = MA.pflichtscan("Text", scan=scan_pass, faden=None)
    assert not ok and MA.SIGNATUR_REGEL in zeile


def test_verarbeiten_stores_targets_and_blocks_the_wrong_form():
    v = MA.verarbeiten(icon_mail(), modell=Modell(kategorie="Standards", antwort=AUSSEN),
                       kb={}, vor=[], scan=scan_pass)
    assert v["ziel"][:2] == ["bill.wu@huawei.com", "icon@ietf.org"]
    assert v["entwurf"] == AUSSEN and not v["scan_ok"] and MA.SIGNATUR_REGEL in v["scan"]
    v = MA.verarbeiten(icon_mail(), modell=Modell(kategorie="Standards", antwort=GRUPPE),
                       kb={}, vor=[], scan=scan_pass)
    assert v["scan_ok"], v["scan"]


# ── The group list is configuration ──

def test_new_lists_of_21_december_are_group_addresses():
    adressen, _ = MA.gruppen_laden()
    for a in ("dawn@ietf.org", "web-bot-auth@ietf.org", "public-agent-conformance@w3.org",
              "public-adacg@w3.org", "icon@ietf.org"):
        assert a in adressen and MA.ist_gruppenadresse(a)
    assert MA.ist_gruppenadresse("Public-Agent-Conformance@W3.org")


def test_address_match_leaves_people_and_lookalikes_alone():
    for a in ("bill.wu@huawei.com", "team@w3.org", "notpublic-x@w3.org", "icon@ietf.org.evil.com",
              "icon@notietf.org", "x@dmarc.ietf.org", ""):
        assert not MA.ist_gruppenadresse(a), a


def test_an_added_address_counts_without_code_change(tmp_path, monkeypatch):
    pfad = tmp_path / "gruppen.json"
    pfad.write_text(json.dumps({"adressen": ["spec-wg@example.org"], "muster": []}))
    monkeypatch.setattr(MA, "GRUPPEN_KONFIG", str(pfad))
    m = mail(von="Bea <bea@example.com>", kopf={"Cc": "spec-wg@example.org"})
    assert MA._schluss(m, LARS_ID) == "Lars, MolTrust"
    pfad.write_text(json.dumps({"adressen": ["other@example.org"], "muster": []}))
    assert MA._schluss(m, LARS_ID) == "Best regards,\nLars Kroehl\nMolTrust"


@pytest.mark.parametrize("inhalt", [None, "{kaputt", json.dumps({"adressen": [], "muster": []}),
                                    json.dumps({"adressen": ["a@ietf.org"]})])
def test_unreadable_group_list_blocks_draft_and_scan(tmp_path, monkeypatch, inhalt):
    pfad = tmp_path / "gruppen.json"
    if inhalt is not None:
        pfad.write_text(inhalt)
    monkeypatch.setattr(MA, "GRUPPEN_KONFIG", str(pfad))
    e = MA.Einordnung("heute", "Kunde/Anfrage", "x", "y", "en", True, "modell")
    assert MA.entwerfen(anna_mail(), e, Modell(antwort=AUSSEN)) is None
    ok, zeile = _scan(AUSSEN, anna_mail())
    assert not ok and MA.SIGNATUR_REGEL in zeile
    assert MA.pruefe_signatur()[0].startswith("Gruppenliste")


# ── Invariant c-mail-signatur-nach-ziel ──

def _speichern(d):
    with MA._vorschlaege_gesperrt() as dd:
        dd.update(d)


def test_invariant_is_quiet_in_normal_operation():
    _speichern({
        "a" * 32: {"ziel": ["icon@ietf.org"], "entwurf": GRUPPE, "empfaenger": "lars@moltrust.ch"},
        "b" * 32: {"ziel": ["anna@example.org"], "entwurf": AUSSEN, "empfaenger": "lars@moltrust.ch"},
        "c" * 32: {"entwurf": AUSSEN.replace("Best regards,\n", "")},         # before the fix
        "d" * 32: {"ziel": ["anna@example.org"], "entwurf": None},             # no draft
        "e" * 32: {"ziel": ["icon@ietf.org"], "entwurf": AUSSEN, "status": "ersetzt",
                   "empfaenger": "lars@moltrust.ch"},                          # replaced version
    })
    assert MA.pruefe_signatur() == []
    assert MA.main(["--pruefe-signatur"]) == 0


def test_invariant_finds_the_wrong_form_in_both_directions():
    _speichern({
        "f" * 32: {"ziel": ["bill.wu@huawei.com", "icon@ietf.org"], "entwurf": AUSSEN,
                   "empfaenger": "lars@moltrust.ch"},
        "g" * 32: {"ziel": ["anna@example.org"], "entwurf": GRUPPE, "empfaenger": "lars@moltrust.ch"},
    })
    befunde = MA.pruefe_signatur()
    assert len(befunde) == 2 and "icon@ietf.org" in befunde[0] and "anna@example.org" in befunde[1]
    assert MA.main(["--pruefe-signatur"]) == 1
