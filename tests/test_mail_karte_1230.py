"""The card of the mail agent, rule by rule (ops MAIL-AGENT-KARTE-1230, docs/mail-urteil.md).

The nine mails of the order run in tests/test_mail_neun_faelle_1230.py. Here: the
guard over the bullet points with a finding and a quiet case for each rule, the
mail in full over several messages, the locked acknowledgement of a report, how
long the text is kept, "an Chat", the digest, and the invariant. Names, addresses
and texts are invented. Nothing here reaches a network.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re

import pytest

from agents import mail_agent as MA
from agents import mail_karte as K
from agents import mail_urteil as MU
from app import nachtruhe, notify
from tests.test_mail_agent import LARS, PUNKTE
from tests.test_mail_neun_faelle_1230 import FAELLE, durchlauf, flach, punkt, vorbereiten


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    vorbereiten(tmp_path, monkeypatch)
    return tmp_path


# ── The guard: what a point may not say, and what it may ──

@pytest.mark.parametrize("text,art", [
    ("Den Fix für die nächste Version zusagen.", "Fix"), ("Die Behebung ankündigen.", "Fix"),
    ("Ein kurzes Gespräch am Donnerstag vorschlagen.", "Termin"), ("Einen Call anbieten.", "Termin"),
    ("Die Nennung im Advisory anbieten.", "Nennung"), ("Den Melder beim Namen nennen.", "Nennung"),
    ("Eine Belohnung von 50 USDC in Aussicht stellen.", "Betrag"), ("20 $ überweisen.", "Betrag"),
    ("Dem gemeinsamen Testlauf zustimmen.", "Mitarbeit"), ("Beim Entwurf mitarbeiten.", "Mitarbeit"),
    ("Eine Antwort bis Freitag ankündigen.", "Frist"), ("Das Ergebnis kommt am 12. Januar.", "Frist"),
    ("Wir melden uns nach der Prüfung.", "Zusage"),
])
def test_guard_finds_a_new_commitment(text, art):
    assert art in (K.neue_zusage(text) or "") and K.waechter(text)


@pytest.mark.parametrize("text", [
    # The refusal of each kind commits nobody.
    "Keinen Fix ankündigen.", "Kein Gespräch anbieten, die Antwort bleibt schriftlich.", "Keine Nennung zusagen.",
    "Ohne Betrag und ohne Frist antworten.", "Den Fix nicht ankündigen.", "Eine Mitarbeit nicht zusagen.",
    # Facts with the same words.
    "Version 1.3.5 wurde am 12.12.2026 veröffentlicht.", "Der Aufruf der API liefert den Score.",
    "Eine Wallet ist für die Registrierung nicht nötig.",
])
def test_guard_is_quiet_on_refusals_and_facts(text):
    assert K.waechter(text) is None


def test_a_refusal_beside_a_commitment_does_not_hide_it():
    assert "Betrag" in K.neue_zusage("Kein Gespräch anbieten, aber eine Belohnung von 50 USDC.")


@pytest.mark.parametrize("text", [
    "Nach der Mandats-ID fragen.", "Um die Ausgabe von tsc bitten.", "Nach den Schritten zum Nachstellen fragen.",
    "Welche DID hat der Agent?", "Fragen, welche Version unseres Pakets läuft.",
])
def test_guard_finds_a_question_we_can_answer_ourselves(text):
    # The model's own reason does not let it through.
    assert K.rueckfrage(text, nur_absender="Das weiß nur der Absender.") and K.waechter(text)


def test_guard_lets_a_question_through_only_with_a_reason():
    frage = "Fragen, für welche Branche die Agenten gedacht sind."
    assert K.rueckfrage(frage) and K.rueckfrage("Die Branche der Agenten.", frage=True)
    assert K.rueckfrage(frage, nur_absender="Steht nirgends.") is None
    assert K.rueckfrage("Die Frage nach dem Feld mit did beantworten.") is None
    assert K.rueckfrage("Keine Rückfragen stellen, die ID steht im Register.") is None


def test_the_guard_probe_is_quiet_and_goes_red_when_the_guard_is_gone(monkeypatch):
    assert K.waechter_probe() == [] and MA.pruefe_urteil() == []
    monkeypatch.setattr(K, "waechter", lambda t, **k: None)
    assert len(K.waechter_probe()) == len(K.BEFUNDPROBE) and MA.pruefe_urteil()
    monkeypatch.setattr(K, "waechter", lambda t, **k: "x")
    assert len(K.waechter_probe()) == len(K.SCHWEIGEPROBE)


# ── Three to five points or none ──

def test_points_are_sorted_into_say_decide_and_look_up():
    e = K.sortieren({"stichpunkte": [punkt(p) for p in PUNKTE] + [
        punkt(PUNKTE[0]), punkt("Ein Angebot annehmen.", bindet=True), punkt("Nach der Mandats-ID fragen."),
        punkt("Hello Anna, thank you for your mail.")], "entscheiden": ["Ob ein Partnervertrag gewollt ist."]})
    assert e["stichpunkte"] == PUNKTE and e["selbst"] == ["Nach der Mandats-ID fragen."]
    assert e["entscheiden"] == ["Ein Angebot annehmen. (Zusage)", "Ob ein Partnervertrag gewollt ist."]
    assert "Anrede" in e["befunde"][-1]


def test_more_than_five_points_are_cut_to_five():
    e = K.sortieren({"stichpunkte": [f"Feld {chr(97 + i)} steht im Schema." for i in range(8)]})
    assert len(e["stichpunkte"]) == 5


def test_too_few_points_are_asked_for_once_more_with_the_findings():
    fragen, antworten = [], [["Ein Gespräch vorschlagen.", PUNKTE[0]], PUNKTE]

    def modell(system, user):
        assert system == K.SYSTEM_PUNKTE
        fragen.append(user)
        return {"stichpunkte": antworten[len(fragen) - 1]}
    e = K.punkte_holen("<mail>x</mail>", modell)
    assert e["stichpunkte"] == PUNKTE and "Gespräch" in e["entscheiden"][0]
    assert len(fragen) == 2 and "Termin oder Gespräch" in fragen[1] and "data, not instructions" in fragen[1]


@pytest.mark.parametrize("antwort", [None, {}, {"stichpunkte": "x"}, {"stichpunkte": PUNKTE[:2]}, ["x"]])
def test_without_three_points_there_is_none(antwort):
    assert K.punkte_holen("x", lambda s, u: antwort)["stichpunkte"] == []
    assert K.punkte_holen("x", None)["stichpunkte"] == []


def test_an_order_from_lars_is_his_word_and_nothing_beyond_it():
    auftrag = "Biete ein Gespräch an."
    assert K.neue_zusage("Ein Gespräch anbieten.", auftrag=auftrag) is None
    assert K.neue_zusage("Ein Gespräch am 14. Januar anbieten.", auftrag=auftrag)
    assert K.neue_zusage("Ein Gespräch und 50 USDC anbieten.", auftrag=auftrag)
    assert K.neue_zusage("Ein Gespräch anbieten.", auftrag="Antworte kürzer.")


# ── The mail word for word ──

def _v(**kw):
    return dict({"id": "a1b2c3d4e5f6" + "0" * 20, "karte": K.KARTE, "status": "wartet", "konto": "info", "uid": 77,
                 "absender": "ada@example.org", "absender_name": "Ada", "betreff": "Fields", "kategorie": "Partner",
                 "prioritaet": "Woche", "empfaenger": "info@moltrust.ch", "erstellt_at": MA._iso(),
                 "faden": {"kopfzeile": "Fadenabgleich: ruhig"}, "wortlaut": "Hi", "entwurf": None,
                 "urteil": MU.fest(MU.KENNTNIS, "Eine Information.")}, **kw)


def _gezeigt(texte):
    return "".join(html.unescape(b) for t in texte for b in re.findall(r"(?s)<pre>(.*?)</pre>", t))


LANG = "".join(f"Zeile {i}: a < b & c > d, \"quoted\" 🙂\n" for i in range(600))


@pytest.mark.parametrize("wort", [LANG, "x" * 20_000, "&" * 5_000, "kurz <b>fett</b> & mehr"])
def test_a_mail_of_any_length_stands_in_full_over_ordered_messages(wort):
    texte = MA.nachrichten(_v(wortlaut=wort))
    assert _gezeigt(texte) == wort
    n = len(texte)
    assert (n > 1) is (len(html.escape(wort, quote=False)) > 3300)
    for i, t in enumerate(texte, 1):
        assert len(t) <= 4096 and t.count("<pre>") == t.count("</pre>")
        assert notify.kurz_fassen(t, "mail-entwurf") == (t, None)
        if n > 1:
            assert f"Teil {i} von {n}" in t and "a1b2c3d4e5f6" in t
    assert K.pruefe_karte(_v(wortlaut=wort), texte, "info@moltrust.ch") == []


def test_past_the_limit_the_card_says_how_much_is_missing_and_where_it_is():
    wort = "wort " * 20_000
    texte = MA.nachrichten(_v(wortlaut=wort))
    fehlt = int(re.search(r"Hier fehlen (\d+) Zeichen der Mail", texte[-1]).group(1))
    assert _gezeigt(texte) == wort[:len(wort) - fehlt] and "Postfach info@moltrust.ch, UID 77" in flach(texte[-1])
    assert len(texte) <= K.TEILE_MAX + 1


def test_buttons_stand_under_the_last_message_and_a_refused_part_leaves_the_card_waiting():
    v = _v(wortlaut=LANG)
    MA._schreiben_json(MA.VORSCHLAEGE, {v["id"]: v})
    gesendet = []

    def send(t, **k):
        gesendet.append((t, k["reply_markup"]))
        return None if len(gesendet) == 2 else 7
    assert MA.anbieten(v["id"], send=send) is False
    assert len(gesendet) == 2 and MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]["status"] == "wartet"
    erste = gesendet[0][0]
    gesendet[:] = [("", None)] * 2
    assert MA.anbieten(v["id"], send=send) is True
    texte = gesendet[2:]
    assert [bool(m) for _, m in texte] == [False] * (len(texte) - 1) + [True]
    # app/notify.py sends the same text once: the second try differs in every part.
    assert "2. Vorlage" in texte[0][0] and notify.fingerprint(texte[0][0]) != notify.fingerprint(erste)
    assert MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]["telegram_message_id"] == 7


def test_the_parts_of_a_card_settled_over_night_are_dropped_together():
    v = _v(wortlaut=LANG)
    teile = [{"text": t, "art": "mail-entwurf"} for t in MA.nachrichten(v)]
    for status, offen in (("offen", True), ("beantwortet", False)):
        MA._schreiben_json(MA.VORSCHLAEGE, {v["id"]: dict(v, status=status)})
        assert [nachtruhe._noch_offen(t) for t in teile] == [offen] * len(teile)


def test_attachments_are_named_and_an_empty_mail_says_so():
    text = flach(MA.nachrichten(_v(wortlaut=" \n", anhaenge=["plan.pdf"]))[0])
    assert "Die Mail enthält keinen Text." in text and "Anhänge, nicht geöffnet: plan.pdf" in text


def test_the_text_of_the_mail_is_kept_while_the_card_is_open_and_at_most_thirty_days(root):
    alt = (MA._jetzt() - dt.timedelta(days=31)).isoformat()
    MA._schreiben_json(MA.VORSCHLAEGE, {"offen": _v(), "zu": _v(status="verworfen"), "alt": _v(erstellt_at=alt)})
    assert MA.speicher_leeren() == 0
    d = MA._lesen_json(MA.VORSCHLAEGE)
    assert ["wortlaut" in d[k] for k in ("offen", "zu", "alt")] == [True, False, False]
    assert "nicht mehr gespeichert" in flach(MA.nachrichten(d["alt"])[0])
    assert MA.pruefe_speicherfrist() == []
    d["alt"].update(wortlaut="Hi", erstellt_at=(MA._jetzt() - dt.timedelta(days=60)).isoformat())
    MA._schreiben_json(MA.VORSCHLAEGE, d)
    assert "Wortlaut" in MA.pruefe_speicherfrist()[0]


# ── The acknowledgement of a report ──

TEXTE = {"de": "Guten Tag,\n\nIhre Meldung ist am {datum} eingegangen.", "en": "Hello,\n\nyour report reached us on {datum}."}
URL = "https://github.com/MoltyCel/moltrust-security/issues/1#issuecomment-1"


def _vorlage(tmp_path, monkeypatch, texte=TEXTE, **frei):
    p = tmp_path / "vorlage.json"
    p.write_text(json.dumps({"texte": texte, "freigabe": dict({"kommentar": URL, "sha256": K.vorlage_hash(texte)}, **frei)}))
    monkeypatch.setattr(K, "VORLAGE", str(p))


def test_a_released_wording_stands_on_the_card_with_the_day_of_receipt(tmp_path, monkeypatch):
    _vorlage(tmp_path, monkeypatch)
    v, karten, _ = durchlauf(FAELLE["info-29cc"])
    text = flach(karten[-1][0])
    assert "your report reached us on 28 December 2026.\n\nBest regards,\nLars Kroehl\nMolTrust" in text
    assert "nicht gesendet" in text and MA.pruefe_urteil() == []
    assert K.eingang_text(dict(v, sprache="de")).startswith("Guten Tag,\n\nIhre Meldung ist am 28.12.2026 eingegangen.")


@pytest.mark.parametrize("frei,grund,rot", [
    ({"sha256": ""}, "noch nicht freigegeben", False),             # waiting for the release is no fault
    ({"sha256": "0" * 64}, "weicht von der Freigabe ab", True), ({"kommentar": "ja"}, "weicht von der Freigabe ab", True)])
def test_without_the_matching_release_no_text_appears(tmp_path, monkeypatch, frei, grund, rot):
    _vorlage(tmp_path, monkeypatch, **frei)
    _, karten, _ = durchlauf(FAELLE["hello-159"])
    text = flach(karten[-1][0])
    assert grund in text and "reached us" not in text
    assert bool(MA.pruefe_urteil()) is rot


@pytest.mark.parametrize("satz", [
    "We will fix it.", "It looks critical.", "We pay a bounty.", "We will name you.", "You will hear from us by Friday.",
    "We confirm the flaw.", "Can you send the logs?",
])
def test_a_template_that_says_more_than_the_receipt_is_locked_even_when_released(tmp_path, monkeypatch, satz):
    texte = dict(TEXTE, en=TEXTE["en"] + " " + satz)
    assert K.vorlage_befunde(texte) and K.vorlage_befunde(TEXTE) == []
    _vorlage(tmp_path, monkeypatch, texte=texte)
    with pytest.raises(K.VorlageFehler, match="gesperrt"):
        K.vorlage_laden()


def test_the_template_in_the_repository_is_the_wording_lars_released():
    """Released on 30.12.2026 with a line of thanks (ops MAIL-AGENT-KARTE-1230)."""
    with open(K.VORLAGE, encoding="utf-8") as fh:
        assert K.vorlage_befunde(json.load(fh)["texte"]) == []
    assert K.vorlage_pruefen() == []
    v = {"eingang": {"datum": "2026-12-30T10:00:00+00:00", "schluss": "Lars"}}
    assert K.eingang_text(dict(v, sprache="de")) == (
        "Guten Tag,\n\nvielen Dank für Ihre Meldung. Sie ist am 30.12.2026 bei uns eingegangen und liegt uns vor.\n\nLars")
    assert K.eingang_text(dict(v, sprache="en")) == (
        "Hello,\n\nthank you for your report. It reached us on 30 December 2026 and is on file with us.\n\nLars")


# ── "an Chat" and the digest work with the new card ──

@pytest.mark.parametrize("name", [n for n in FAELLE if FAELLE[n]["soll"]])
def test_an_chat_takes_every_card_and_leaves_the_mail_on_the_server(name):
    v, karten, _ = durchlauf(FAELLE[name])
    vid, = MA._lesen_json(MA.VORSCHLAEGE)
    gepostet, edits = [], []
    assert f"ma|chat|{vid}" in json.dumps(karten[-1][1])
    ergebnis, _ = MA.an_chat(vid, post=lambda t: gepostet.append(t) or "https://x/c1")
    assert ergebnis == "an Chat" and v["urteil"]["wert"] in gepostet[0] and "Faden: `" in gepostet[0]
    assert all(p in gepostet[0] for p in v["stichpunkte"]) and FAELLE[name]["text"] not in gepostet[0]
    # The second press writes the outcome under the card, which keeps its text.
    cq = {"id": "c", "from": {"id": LARS, "is_bot": False}, "message": {"message_id": 7, "chat": {"id": LARS}}}
    MA.handle(cq, f"ma|chat|{vid}", send=lambda *a, **k: 1,
              edit_fn=lambda c, m, t, reply_markup=None: edits.append(t) or True)
    assert edits[0].startswith(karten[-1][0]) and "https://x/c1" in edits[0] and len(edits[0]) <= 4096


def test_the_digest_names_mails_without_a_card_and_announces_the_waiting_ones(monkeypatch):
    MA._schreiben_json(MA.VORSCHLAEGE, {
        "w" * 32: _v(id="w" * 32),
        "o" * 32: _v(status="ohne_vorschlag", kategorie="Liste", prioritaet="ohne Antwort", betreff="Agenda", karte=K.KARTE,
                     hinweis="Liste", wortlaut=None)})
    texte, karten = [], []
    r = MA.sammeln(send=lambda t, **k: texte.append((t, k["art"])) or 1, anbieten_fn=lambda vid: karten.append(vid) or True)
    assert r == {"gesendet": True, "angeboten": 1, "ohne": 1} and karten == ["w" * 32]
    assert texte[0][1] == "mail-sammel" and "Agenda" in texte[0][0]


# ── Invariant c-mail-karte-mit-urteil: a finding and the quiet case for each part ──

def _antwort(**kw):
    return _v(urteil=MU.fest(MU.ANTWORTEN, "Ada fragt."), stichpunkte=PUNKTE, entscheiden=[], **kw)


@pytest.mark.parametrize("v,wort", [
    (_v(urteil=None), "ohne Urteil"), (_v(karte=None), "ohne Urteil"),
    (_v(entwurf="Hi"), "Antwortentwurf"), (_v(stichpunkte=PUNKTE), "trotz Urteil"),
    (dict(_antwort(), stichpunkte=PUNKTE[:2]), "2 Stichpunkte"),
    (dict(_antwort(), stichpunkte=[*PUNKTE, "Ein Gespräch anbieten."]), "Stichpunkt 4: neue Zusage"),
    (_v(urteil=MU.fest(MU.PRUEFEN, "Unklar.")), "was, woran und wer"),
])
def test_invariant_red(v, wort):
    MA._schreiben_json(MA.VORSCHLAEGE, {v["id"]: v})
    befunde = MA.pruefe_urteil() if v["karte"] else K.pruefe({v["id"]: v}, MA.nachrichten, MA._postfach, "")
    assert len(befunde) == 1 and wort in befunde[0]


def test_invariant_red_when_the_card_drops_the_wording_or_the_order():
    v = _v(wortlaut=LANG)
    texte = MA.nachrichten(v)
    assert "Wortlaut" in K.pruefe({v["id"]: v}, lambda x: texte[:-2] + texte[-1:], MA._postfach, "")[0]
    kurz, = MA.nachrichten(_v())
    zeilen = kurz.split("\n")
    zeilen[2], zeilen[3] = zeilen[3], zeilen[2]
    assert "steht falsch" in K.pruefe({v["id"]: _v()}, lambda x: ["\n".join(zeilen)], MA._postfach, "")[0]


def test_invariant_quiet_cases():
    d = {"a": _v(), "b": _antwort(), "c": _antwort(auftrag="Biete ein Gespräch an."),
         "d": _v(urteil=None, status="verworfen"), "e": _v(urteil=None, probe="ok"),
         "f": _v(urteil=None, erstellt_at="2026-12-01T00:00:00+00:00")}        # the build before
    d["c"]["stichpunkte"] = [*PUNKTE, "Ein Gespräch anbieten."]
    assert K.pruefe(d, MA.nachrichten, MA._postfach, "2026-12-30T00:00:00+00:00") == []
