"""Rule (u), echo, in the pre-send scan of mail replies (ops VOICEGATE-ECHO-1221).

21.12.2026: a draft of the mail agent answering a mail with an investor list
passed the scan (`Pflichtscan (voice_gate, reply): PASS`). It handed the sender
back his own mail, announced its own reading without date or result, and
closed with a coda confirming the channel. Lars: naive and purely mechanical.
Rule (u) in ops/sprachregeln.md: what stays is what is new to the recipient,
a decision, a date or a concrete request.

Covered: the draft of 21 December fails, through verarbeiten and through
pflichtscan, and each of its three patterns fails on its own; a missing
incoming mail fails; the quiet case (a reply holding only a decision, a date or
a request passes, also when the request reuses the sender's words); quoted
lines are not judged; German forms; the invariant c-mail-kein-echo with a
finding and a quiet case. The sender's name and his contact lines are left
out. Nothing here reaches a network.
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from agents import voice_gate as VG
from app import notify
from tests.test_mail_agent import LARS, Modell, faden_ruhig, mail, scan_pass

# The incoming mail of 21.12.2026, without the sender's name, links and phone.
EINGANG = """Hi Lars,

Happy to keep this in writing. Here is the short list, based on rounds in
the database over the last 12 months in agent trust, AI governance and agentic
payments:

   1. Collide Capital, New York: led FaceSign's $3.7M seed this month and
   joined Beltic's $7.3M seed (AI agent verification) in September.
   5. Creandum, Stockholm: led the $10M seed of Causa Prima, an agent-to-agent
   network for enterprise finance and payments, and followed in its $20M round.
   6. K Fund, Madrid: invested in both Causa Prima rounds alongside Creandum.

Each profile shows the full portfolio, co-investors and the team to
approach. If any of them looks worth a closer look, I can send a deeper
view in writing.
"""

# The draft as stored on the server (proposal d14ccadb2034, info UID 4817),
# the name in the greeting replaced.
ENTWURF = """Hi Dana,

Thank you for sending the list by mail. It covers agent trust, AI governance and agentic payments, which is the area I asked about.

I will read through the profiles and see how the portfolios sit next to what we are building at MolTrust. After that I will come back to you on which entries a deeper view would help with.

Mail remains the easiest way to reach me, so anything further is welcome in writing.

Best regards,
Lars Kroehl
MolTrust"""

SCHLUSS = "\n\nBest regards,\nLars Kroehl\nMolTrust"
GUT = {"geprueft": True, "juenger": 0, "kopfzeile": "k", "juengste_datum": "d",
       "juengste_absender": "a", "archiv": "x"}


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    return tmp_path


def liste_mail():
    return mail(von="Dana <dana@example.com>", an="info@moltrust.ch",
                betreff="Re: Investor list x MolTrust", text=EINGANG, delivered="info@moltrust.ch")


def _antwort(koerper: str) -> str:
    return f"Hi Dana,\n\n{koerper}{SCHLUSS}"


def _scan(entwurf: str, eingang: str | None = EINGANG):
    return MA.pflichtscan(MA.scan_text(entwurf, "info@moltrust.ch"), scan=scan_pass, faden=GUT,
                          entwurf=entwurf, ziel=["dana@example.com"], empfaenger="info@moltrust.ch",
                          eingang=eingang)


# ── The draft of 21 December fails ──

def test_verarbeiten_blocks_the_draft_of_21_december():
    v = MA.verarbeiten(liste_mail(), modell=Modell(kategorie="Partner", antwort=ENTWURF),
                       kb={}, vor=[], scan=scan_pass)
    assert v["entwurf"] == ENTWURF
    assert not v["scan_ok"], v["scan"]
    assert "g_echo" in v["scan"]


def test_pflichtscan_names_all_three_patterns_of_the_draft():
    ok, zeile = _scan(ENTWURF)
    assert not ok and VG.ECHO_REGEL in zeile
    assert "agent trust ai governance and agentic payments" in zeile
    assert "Ankündigung ohne Datum" in zeile and "Kanal-Koda" in zeile
    ergebnis, grund = VG.echo_pruefen(MA.scan_text(ENTWURF, "info@moltrust.ch"), EINGANG)
    assert ergebnis == "fail"
    assert grund.count("Echo der eingehenden Mail") == 1
    assert grund.count("Ankündigung ohne Datum") == 2
    assert grund.count("Kanal-Koda") == 1


@pytest.mark.parametrize("satz", [
    "It covers agent trust, AI governance and agentic payments, which is the area I asked about.",
    "I will read through the profiles and see how the portfolios sit next to what we build.",
    "After that I will come back to you on which entries a deeper view would help with.",
    "Mail remains the easiest way to reach me, so anything further is welcome in writing.",
    "Feel free to reach out if anything is unclear.",
    "We'll look into the list and get back to you.",
])
def test_each_pattern_fails_on_its_own(satz):
    assert VG.echo_pruefen(satz, EINGANG)[0] == "fail", satz


def test_the_stored_verdict_names_the_rule_and_holds_no_incoming_text():
    v = MA.verarbeiten(liste_mail(), modell=Modell(kategorie="Partner", antwort=ENTWURF),
                       kb={}, vor=[], scan=scan_pass)
    assert v["echo"]["ergebnis"] == "fail"
    assert len(v["echo"]["eingang_sha256"]) == 64
    assert "Each profile shows" not in json.dumps(v["echo"])


def test_a_missing_incoming_mail_fails():
    assert VG.echo_pruefen("We take Creandum first.", None)[0] == "fail"
    assert VG.echo_pruefen("We take Creandum first.", "  ")[0] == "fail"
    ok, zeile = _scan(_antwort("We take Creandum first."), eingang=None)
    assert not ok and VG.ECHO_REGEL in zeile and "eingehende Mail fehlt" in zeile


# ── The quiet case: a decision, a date or a request passes ──

@pytest.mark.parametrize("koerper", [
    # a decision
    "Thank you for the list. Creandum and K Fund are the two we will approach first.",
    # a date
    "I am in Munich on 14 January and can meet the Causa Prima team there.",
    "I will come back to you on which entries need a deeper view by 8 January.",
    # a request, also when it reuses the sender's own words
    "Could you send a deeper view in writing on Creandum and K Fund?",
    "Please send the co-investors of the Causa Prima seed.",
])
def test_quiet_case_decision_date_or_request_passes(koerper):
    entwurf = _antwort(koerper)
    ergebnis, grund = VG.echo_pruefen(MA.scan_text(entwurf, "info@moltrust.ch"), EINGANG)
    assert ergebnis == "pass", grund
    ok, zeile = _scan(entwurf)
    assert ok and VG.ECHO_REGEL not in zeile, zeile


def test_quiet_case_through_verarbeiten():
    antwort = _antwort("Could you send a deeper view in writing on Creandum and K Fund?")
    v = MA.verarbeiten(liste_mail(), modell=Modell(kategorie="Partner", antwort=antwort),
                       kb={}, vor=[], scan=scan_pass)
    assert v["scan_ok"], v["scan"]
    assert v["echo"]["ergebnis"] == "pass"


def test_quoted_lines_are_not_judged():
    entwurf = ("Hi Dana,\n\n> rounds in the database over the last 12 months in agent trust, "
               "AI governance and agentic payments\n\nWe take Creandum first." + SCHLUSS)
    assert VG.echo_pruefen(MA.scan_text(entwurf, "info@moltrust.ch"), EINGANG)[0] == "pass"


def test_three_shared_words_are_not_an_echo():
    # "agentic payments" and "the full portfolio" are short runs, not a handed-back sentence.
    assert VG.echo_pruefen("We look for funds in agentic payments with the full portfolio named.",
                           EINGANG)[0] == "pass"


def test_german_forms():
    eingang = "Hallo Lars, anbei die Liste der Fonds für Agentenvertrauen und Zahlungen."
    for satz in ("Ich werde die Liste in Ruhe durchsehen und mich dann melden.",
                 "Per Mail erreichbar bin ich wie immer.",
                 "Ich melde mich danach wieder."):
        assert VG.echo_pruefen(satz, eingang)[0] == "fail", satz
    for satz in ("Wir sprechen zuerst mit Creandum.",
                 "Ich melde mich bis 8. Januar mit einer Auswahl.",
                 "Könnten Sie die Mitinvestoren nennen?"):
        assert VG.echo_pruefen(satz, eingang)[0] == "pass", satz


# ── Invariant c-mail-kein-echo ──

def _ablegen(root, d):
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps(d), encoding="utf-8")


def test_invariant_finds_a_passed_draft_with_a_failed_or_missing_verdict(root):
    _ablegen(root, {
        "a" * 32: {"entwurf": ENTWURF, "status": "wartet", "scan_ok": True, "empfaenger": "info@moltrust.ch",
                   "echo": {"ergebnis": "fail", "grund": "x", "eingang_sha256": "0" * 64}},
        "b" * 32: {"entwurf": ENTWURF, "status": "wartet", "scan_ok": True, "empfaenger": "info@moltrust.ch",
                   "echo": {"ergebnis": "pass", "grund": "", "eingang_sha256": "0" * 64}},
    })
    befunde = MA.pruefe_echo()
    assert len(befunde) == 2
    assert befunde[0].startswith("Vorschlag aaaaaaaaaaaa") and "Regel (u) fail" in befunde[0]
    assert befunde[1].startswith("Vorschlag bbbbbbbbbbbb") and "Kanal-Koda" in befunde[1]
    assert MA.main(["--pruefe-echo"]) == 1


def test_invariant_quiet_case(root):
    gut = _antwort("Could you send a deeper view in writing on Creandum and K Fund?")
    _ablegen(root, {
        # blocked drafts, withdrawn drafts and records from before the rule are not findings
        "c" * 32: {"entwurf": ENTWURF, "status": "wartet", "scan_ok": False,
                   "echo": {"ergebnis": "fail"}},
        "d" * 32: {"entwurf": ENTWURF, "status": "zurueckgezogen", "scan_ok": True,
                   "echo": {"ergebnis": "fail"}},
        "e" * 32: {"entwurf": ENTWURF, "status": "wartet", "scan_ok": True},
        "f" * 32: {"entwurf": gut, "status": "wartet", "scan_ok": True, "empfaenger": "info@moltrust.ch",
                   "echo": {"ergebnis": "pass", "grund": "", "eingang_sha256": "0" * 64}},
    })
    assert MA.pruefe_echo() == []
    assert MA.main(["--pruefe-echo"]) == 0
