"""The rules of the verdict (ops MAIL-AGENT-URTEIL-1228, MAIL-AGENT-KARTE-1230, docs/mail-urteil.md).

Each rule (a) to (h) has a case that triggers it (…_red) and one that does not
(…_green). Names, addresses and texts are invented; the four mails of the order
are rebuilt in shape only. The model is a fake with fixed answers, so what is
tested is what the code does with them. Nothing here reaches a network.
"""
from __future__ import annotations

import pytest

from agents import mail_urteil as U

LARS = [U.Nachricht("2026-12-22T09:00:00+00:00", "Hi Bo,\n\nI will adapt R01 and C02 to the handover example. "
                                                 "The tag follows on 29 December.\n\nLars, MolTrust")]


class Modell:
    def __init__(self, urteil=None, belege=()):
        self.d, self.urteil = {U.SYSTEM_BELEG: {"belege": list(belege)}}, urteil

    def __call__(self, system, user):
        return self.d.get(system, self.urteil)


def urteil(text, antwort=None, *, liste=False, lars=(), quellen=None, belege=(), betreff="Hello"):
    d = {"urteil": "antworten", "grund": "Der Absender fragt etwas.", **(antwort or {})}
    return U.urteilen(text, betreff, liste=liste, lars=list(lars), quellen=quellen or {}, modell=Modell(d, belege))


# ── The value ──

def test_every_verdict_is_one_of_the_four_values_with_a_reason():
    for wert in U.WERTE:
        u = urteil("Where do I find the schema?", {"urteil": wert})
        assert u["wert"] == wert and u["grund"]
    with pytest.raises(ValueError):
        U.fest("vielleicht", "x")


@pytest.mark.parametrize("antwort", [None, {}, {"urteil": "ja", "grund": "x"}, {"urteil": "antworten"}, ["antworten"]])
def test_a_missing_or_unreadable_judgement_never_means_answer(antwort):
    u = U.urteilen("Where is the schema?", "Hello", liste=False, lars=[], quellen={}, modell=lambda s, t: antwort)
    assert u["wert"] == U.PRUEFEN
    assert U.urteilen("Where?", "Hello", liste=False, lars=[], quellen={}, modell=None)["wert"] == U.PRUEFEN


# ── (a) List mail ──

@pytest.mark.parametrize("text,antwort", [
    ("Thank you for the tag. I agree with your reading.", {}),
    ("Lars, could you join a call on Tuesday?", {"frage_an_lars": "Lars, could you join a call on Tuesday?"}),
    ("I am glad to run your vectors jointly if you like.",
     {"frage_an_lars": "I am glad to run your vectors jointly if you like."}),
    ("Thank you for the tag.", {"frage_an_lars": "Lars, which clause do you mean?"}),           # invented quote
    ("Section 5 stays open.", {"offener_punkt": {"art": "normativ", "zitat": "Section 5 stays open.", "neu": ""}}),
    ("The fixture is open. It has a new case.",
     {"offener_punkt": {"art": "test", "zitat": "The fixture is open.", "neu": "It has a new case."}}),
])
def test_a_list_mail_red(text, antwort):
    assert urteil(text, antwort, liste=True)["wert"] == U.NICHT


@pytest.mark.parametrize("text,antwort,grund", [
    ("Lars, which clause of the draft covers a revoked parent?",
     {"frage_an_lars": "Lars, which clause of the draft covers a revoked parent?"}, "gefragt"),
    ("The scope text leaves delegation open. I propose to limit it to one hop.",
     {"offener_punkt": {"art": "scope", "zitat": "The scope text leaves delegation open.",
                        "neu": "I propose to limit it to one hop."}}, "Scope-Punkt"),
])
def test_a_list_mail_green(text, antwort, grund):
    u = urteil(text, antwort, liste=True)
    assert u["wert"] == U.ANTWORTEN and grund in u["grund"]


# ── (b) Commitments ──

@pytest.mark.parametrize("satz", [
    "Yes, let us do the joint run.", "I will send you the numbers.", "We can run your pack in return.",
    "You will receive the report on 12 January.", "We pay a commission for that.",
    "Lars will send you the file.", "Lars schickt Ihnen die Datei.",
    "Ich schicke Ihnen den Zugang.", "Den Zugang richten wir bis Freitag ein.", "Gerne starten wir gemeinsam.",
])
def test_b_commitment_red(satz):
    assert U.ist_zusage(satz)


@pytest.mark.parametrize("satz", [
    "A wallet is optional there.", "The tag v1.10.0 was published on 28 December.",
    "Which endpoint did you call?", "The registration route returns 409 for a known name.",
])
def test_b_facts_and_questions_bind_nobody(satz):
    assert not U.ist_zusage(satz)


# ── (c) Earlier commitments ──

def test_c_commitment_named_and_changed_offer_red():
    offer = "I am glad to adapt R01 and C02 to the handover example jointly."
    u = urteil(offer, {"urteil": "nicht antworten"}, liste=True, lars=LARS)
    assert any("22.12." in z and "adapt R01 and C02" in z for z in u["zusagen"])
    assert any("29 December" in z for z in u["zusagen"])
    assert len(u["abweichung"]) == 1 and "22.12." in u["abweichung"][0]


def test_c_the_model_names_the_change_and_both_quotes_are_checked():
    offer, zusage = "Please leave C02 out.", "I will adapt R01 and C02 to the handover example."
    a = {"angebot": offer, "zusage": zusage, "satz": "C02 soll entfallen."}
    assert "C02 soll entfallen." in urteil(offer, {"abweichung": [a]}, lars=LARS)["abweichung"][0]
    assert urteil(offer, {"abweichung": [dict(a, zusage="I will drop C02 entirely.")]}, lars=LARS)["abweichung"] == []


def test_c_unrelated_mail_green():
    u = urteil("Where do I find the schema?", lars=LARS)
    assert len(u["zusagen"]) == 2 and u["abweichung"] == []
    assert urteil("Where do I find the schema?")["zusagen"] == []


# ── (d) No meetings ──

@pytest.mark.parametrize("satz", [
    "Would a short call on Thursday suit you?", "Which week in January suits you?", "Let's hop on Zoom.",
    "Are you available next week?", "Wann passt Ihnen ein Gespräch?", "Gern vereinbaren wir einen Termin.",
])
def test_d_meeting_red(satz):
    assert U.ist_termin(satz) and U.ist_zusage(satz)


@pytest.mark.parametrize("satz", [
    "I take part in writing, not in calls.", "One API call returns the score.", "Call the endpoint with your key.",
    "The records meet the requirement.", "Das geht schriftlich, ohne Gespräch.", "The job terminates after an hour.",
])
def test_d_meeting_green(satz):
    assert not U.ist_termin(satz)


# ── (e) Claims about MolTrust ──

@pytest.mark.parametrize("text", [
    "I am completing your onboarding campaign and want to invoice the first part.",
    "As agreed, the first payment is due.", "You promised us a listing.",
    "Wie vereinbart sende ich die Rechnung.", "Ihre Partnerkampagne läuft bis März.",
])
def test_e_claim_without_a_source_red(text):
    u = urteil(text, quellen={"https://moltrust.ch/x": "MolTrust checks agents. Registration needs no wallet."})
    assert u["wert"] == U.PRUEFEN and u["unbelegt"] and "keiner eigenen Quelle" in u["grund"]


def test_e_claim_with_a_source_green():
    seite = {"https://moltrust.ch/partners/": "Our referral model pays partners per introduced customer. Contact us."}
    satz = "Your referral model pays partners per introduced customer."
    beleg = [{"nr": 0, "zitat": "Our referral model pays partners per introduced customer."}]
    assert urteil(satz, quellen=seite, belege=beleg)["wert"] == U.ANTWORTEN
    assert urteil(satz, quellen=seite)["wert"] == U.PRUEFEN                                  # the model saw no proof
    assert urteil(satz, quellen=seite, belege=[{"nr": 0, "zitat": "Yes, per customer."}])["wert"] == U.PRUEFEN


@pytest.mark.parametrize("text", [
    "Do you have a referral programme?", "There is no campaign on your site.", "Haben Sie ein Partnerprogramm?",
    "Where do I find the schema?",
])
def test_e_a_question_or_a_negation_is_no_claim_green(text):
    assert urteil(text)["wert"] == U.ANTWORTEN


# ── (f) Our own test mails ──

EIGENE = frozenset({"hello@moltrust.ch"})
JOBS = "## MAIL-VORLAGEN-1227 — Vorlagen\n"


def test_f_own_test_red():
    assert U.eigene_probe("Hello@moltrust.ch", "Question about two agents", EIGENE)
    assert U.eigene_probe("a@example.org", "Question (MAIL-VORLAGEN-1227)", EIGENE, JOBS)


@pytest.mark.parametrize("betreff", [
    "Question about two agents", "Re: Question (MAIL-VORLAGEN-1227)", "ACME-ORDER-1105 is late",
    "CVE-2026-1228 in your API", "FG-TIDA WG2 summary", "ISO-1228",
])
def test_f_own_test_green(betreff):
    assert U.eigene_probe("a@example.org", betreff, EIGENE, JOBS) is None


# ── (g) What the sender says about himself, and the checks ──

@pytest.mark.parametrize("satz", [
    "I am an ambassador in your network.", "We work for the agency that runs the fair.",
    "I write on behalf of the organisers.", "Ich bin Prüfer bei einer Behörde.",
])
def test_g_self_description_red(satz):
    assert urteil(f"Hello.\n\n{satz}\n\nWhere is the schema?")["angaben"] == [satz]


@pytest.mark.parametrize("satz", ["I am not sure which field is meant.", "The agents run on two hosts.", "Where do I start?"])
def test_g_self_description_green(satz):
    assert urteil(satz)["angaben"] == []


def test_g_a_check_names_what_where_and_who():
    ok = {"was": "Gibt es die Seite?", "woran": "moltrust.ch", "wer": "mail-agent"}
    u = urteil("Your page is gone.", {"urteil": "erst prüfen", "pruefung": [
        ok, dict(ok, wer="Lars"), dict(ok, woran=""), "Gibt es die Seite?"]})
    assert u["pruefung"] == [dict(ok, wer=U.PRUEFER["mail-agent"])]
    # A model that names no check still leaves one on the card; no other verdict carries any.
    assert urteil("Your page is gone.", {"urteil": "erst prüfen"})["pruefung"][0]["wer"] == U.PRUEFER["chat"]
    assert urteil("Where is the schema?", {"pruefung": [ok]})["pruefung"] == []


# ── (h) Reports ──

def test_h_a_defect_report_is_checked_first_red():
    satz = "The second example of your quickstart does not compile."
    u = urteil(satz, {"meldung": {"art": "defekt", "zitat": satz}})
    assert u["wert"] == U.PRUEFEN and u["meldung"] == U.DEFEKT and u["pruefung"][0]["wer"] == U.PRUEFER["worker"]
    # An invented quote is no report.
    assert urteil(satz, {"meldung": {"art": "defekt", "zitat": "The server is down."}})["meldung"] == ""


def test_h_a_thank_you_in_a_security_thread_green():
    def u(wert):
        return U.urteilen("Thank you, confirmed.", "Re: Report", liste=False, lars=[], quellen={}, sicherheit=True,
                          modell=Modell({"urteil": wert, "grund": "Dank."}))
    assert u(U.KENNTNIS)["meldung"] == "" and u(U.KENNTNIS)["wert"] == U.KENNTNIS
    assert u(U.ANTWORTEN)["meldung"] == U.SICHERHEIT and u(U.ANTWORTEN)["wert"] == U.PRUEFEN


# ── The rule text ──


def test_the_rule_text_covers_every_rule_and_value():
    from pathlib import Path
    text = (Path(__file__).parent.parent / "docs" / "mail-urteil.md").read_text(encoding="utf-8")
    assert all(f"## ({b}) " in text for b in "abcdefgh") and all(f"`{w}`" in text for w in U.WERTE)
