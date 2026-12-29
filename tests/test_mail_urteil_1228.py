"""The rules of the verdict before a draft (ops MAIL-AGENT-URTEIL-1228, docs/mail-urteil.md).

Each rule (a) to (f) has a case that triggers it (…_red) and one that does not
(…_green). Names, addresses and texts are invented; the four mails of the order
are rebuilt in shape only. The model is a fake with fixed answers, so what is
tested is what the code does with them. Nothing here reaches a network.
"""
from __future__ import annotations

import pytest

from agents import mail_urteil as U

SCHLUSS = "Best regards,\nLars Kroehl\nMolTrust"
LARS = [U.Nachricht("2026-12-22T09:00:00+00:00", "Hi Bo,\n\nI will adapt R01 and C02 to the handover example. "
                                                 "The tag follows on 29 December.\n\nLars, MolTrust")]


class Modell:
    def __init__(self, urteil=None, belege=(), zusagen=()):
        self.d = {U.SYSTEM_BELEG: {"belege": list(belege)}, U.SYSTEM_ZUSAGEN: {"zusagen": list(zusagen)}}
        self.urteil, self.fragen = urteil, []

    def __call__(self, system, user):
        self.fragen.append((system, user))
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
    text, raus = U.zusagen_trennen(f"Hi Bo,\n\nR01 is in the fixture class. {satz}\n\n{SCHLUSS}", [], Modell(),
                                   schluss=SCHLUSS)
    assert raus == [satz]
    assert satz not in text and "R01 is in the fixture class." in text and text.endswith(SCHLUSS)


@pytest.mark.parametrize("satz,beleg", [
    ("I will adapt R01 and C02 to the handover example.", ""),                                   # word for word
    ("I will change R01 and C02 for the handover example.", "I will adapt R01 and C02 to the handover example."),
])
def test_b_commitment_green(satz, beleg):
    entwurf = f"Hi Bo,\n\n{satz}\n\n{SCHLUSS}"
    text, raus = U.zusagen_trennen(entwurf, LARS, Modell(zusagen=[{"satz": satz, "beleg": beleg}]), schluss=SCHLUSS)
    assert raus == [] and text == entwurf


def test_b_evidence_is_checked_not_believed():
    satz = "I will adapt R01 and C02 by 5 January."
    for beleg in ("I will adapt R01 and C02 by 5 January.",             # not in Lars' text
                  "I will adapt R01 and C02 to the handover example."):  # there, without the date
        _, raus = U.zusagen_trennen(f"Hi Bo,\n\n{satz}", LARS, Modell(zusagen=[{"satz": satz, "beleg": beleg}]))
        assert raus == [satz]


def test_b_the_model_finds_what_the_patterns_miss():
    satz = "Consider the review done from our side."
    assert not U.ist_zusage(satz)
    _, raus = U.zusagen_trennen(f"Hi Bo,\n\nR01 is public. {satz}", [], Modell(zusagen=[{"satz": satz, "beleg": ""}]))
    assert raus == [satz]


def test_b_quoted_text_in_the_mail_is_no_evidence():
    lars = [U.Nachricht("2026-12-22", "Noted.\n\n> I will run your pack.")]
    assert U.zusagen_trennen("Hi Bo,\n\nI will run your pack.", lars, Modell())[1] == ["I will run your pack."]


def test_b_a_change_ordered_by_lars_counts_as_his_word():
    text, raus = U.zusagen_trennen("Hi Bo,\n\nI will send the file.", [], Modell(), auftrag="Schreib: I will send the file.")
    assert raus == [] and "send the file" in text


def test_b_nothing_of_substance_left_means_no_draft():
    text, raus = U.zusagen_trennen(f"Hi Bo,\n\nThank you for the mail. I will run it.\n\n{SCHLUSS}", [], Modell(),
                                   schluss=SCHLUSS)
    assert text == "" and raus == ["I will run it."]


@pytest.mark.parametrize("satz", [
    "A wallet is optional there.", "The tag v1.10.0 was published on 28 December.",
    "Which endpoint did you call?", "The registration route returns 409 for a known name.",
])
def test_b_facts_and_questions_bind_nobody(satz):
    assert not U.ist_zusage(satz)


def test_b_an_announcement_without_a_date_is_left_to_the_scan():
    satz = "I will come back to you on the wallet question."
    assert U.zusagen_trennen(f"Hi Bo,\n\n{satz}", [], Modell()) == (f"Hi Bo,\n\n{satz}", [])
    for bindet in ("I will come back to you on 12 January.", "I will come back to you and we will pay the invoice."):
        assert U.zusagen_trennen(f"Hi Bo,\n\n{bindet}", [], Modell())[1] == [bindet]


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
    assert U.ist_termin(satz)
    lars = [U.Nachricht("2026-12-20", satz)]                # not even when Lars wrote it before
    text, raus = U.zusagen_trennen(f"Hi Bo,\n\nA wallet is optional. {satz}", lars, Modell())
    assert raus == [satz] and satz not in text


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


# ── The card and the invariant ──

def _v(**kw):
    return dict({"kategorie": "Partner", "erstellt_at": "2026-12-30T10:00:00+00:00", "entwurf": None,
                 "urteil": U.fest(U.PRUEFEN, "Grund.")}, **kw)


def test_the_card_line_names_what_lars_decides():
    v = _v(urteil=U.Urteil(U.ANTWORTEN, "Grund.", zusagen=["22.12. „a“"], abweichung=["b"]).als_dict(),
           entscheidung=["I will run it."])
    assert U.karten_zeile(v) == "Urteil: antworten. Grund."
    zusatz = U.karten_zusatz(v)
    assert "Entscheidung Lars" in zusatz and "I will run it." in zusatz and "22.12." in zusatz
    assert U.karten_zusatz(_v()) == ""


AB = "2026-12-30T00:00:00+00:00"


@pytest.mark.parametrize("v,wort", [
    (_v(urteil=None), "ohne Urteilszeile"), (_v(urteil={"wert": "ja", "grund": "x"}), "ohne Urteilszeile"),
    (_v(kategorie="Standards", urteil={"wert": "antworten", "grund": ""}), "ohne Urteilszeile"),
    (_v(entwurf="Hi"), "trotz Urteil"),
    (_v(entwurf="Would a call on Monday suit you?", urteil=U.fest(U.ANTWORTEN, "x")), "Gespräch"),
])
def test_invariant_red(v, wort):
    befunde = U.pruefe({"a" * 32: v}, U.karten_zeile, AB)
    assert len(befunde) == 1 and wort in befunde[0]


def test_invariant_red_when_the_card_drops_the_line():
    assert "ohne Urteilszeile" in U.pruefe({"a" * 32: _v()}, lambda v: "Kurz: ...", AB)[0]


def test_invariant_quiet_cases():
    d = {"a": _v(), "b": _v(urteil=U.fest(U.ANTWORTEN, "x"), entwurf="A wallet is optional."),
         "c": _v(urteil=None, erstellt_at="2026-12-29T10:00:00+00:00"),      # made before the rule
         "d": _v(urteil=None, kategorie="Rechnung"), "e": _v(urteil=None, probe="ok")}
    assert U.pruefe(d, U.karten_zeile, AB) == []


def test_the_rule_text_covers_every_rule_and_value():
    from pathlib import Path
    text = (Path(__file__).parent.parent / "docs" / "mail-urteil.md").read_text(encoding="utf-8")
    assert all(f"## ({b}) " in text for b in "abcdef") and all(f"`{w}`" in text for w in U.WERTE)
