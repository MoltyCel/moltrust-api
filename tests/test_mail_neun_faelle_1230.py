"""Nine mails and the card Lars should have got for each (ops MAIL-AGENT-KARTE-1230).

Since 27.12.2026 none of the drafts on these cards was sent. The nine mails are
rebuilt freely: what kind of mail it was and what went wrong is kept; wording,
names, addresses and details are invented, because this repository is public.
Each one runs through lauf(), the function the cron job calls, and the card is
read the way Telegram would get it. The model has fixed, careless answers, so
what is tested is what the code does with them. Nothing here reaches a network.
"""
from __future__ import annotations

import html
import re

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import LARS, Imap, faden_ruhig, roh, zugestellt

SCHLUSS = "\n\nBest regards,\nLars Kroehl\nMolTrust"


def punkt(text, **kw):
    return dict({"text": text, "bindet": False, "frage": False, "nur_absender": ""}, **kw)


FAELLE = {
    # A partner asks for a field; the draft offered a call.
    "hello-149": {
        "konto": "hello", "uid": 149, "soll": "antworten",
        "von": "Kim Example <kim@partner.example>", "betreff": "Linking to your registry",
        "text": ("Hi Lars,\n\nour marketplace wants to link to your registry. Which field carries the "
                 "identifier of an agent?\n\nKim"),
        "kategorie": "Partner", "urteil": {"urteil": "antworten", "grund": "Kim fragt nach dem Feld für die Kennung."},
        "punkte": [punkt("Die Kennung steht im Feld did."), punkt("Der Eintrag ist ohne Schlüssel abrufbar."),
                   punkt("Ein kurzes Gespräch am Donnerstag vorschlagen."),
                   punkt("Die Felder stehen in der API-Beschreibung.")],
        "entwurf": "Hi Kim,\n\nthe identifier stands in the field did. Would a call on Thursday suit you?" + SCHLUSS,
        "da": ["Die Kennung steht im Feld did."], "bei_lars": ["Gespräch am Donnerstag"],
    },
    # The sender says the mandates are not live yet; the draft asked for the id of one.
    "hello-154": {
        "konto": "hello", "uid": 154, "soll": "antworten",
        "von": "Noor Example <noor@studio.example>", "betreff": "Mandates in the sandbox",
        "text": ("Hi Lars,\n\nour mandates are not live yet, we still test in the sandbox. Does your check accept a "
                 "mandate without an anchor?\n\nNoor"),
        "kategorie": "Partner", "urteil": {"urteil": "antworten", "grund": "Noor fragt nach Mandaten ohne Anker."},
        "punkte": [punkt("Nach der Mandats-ID fragen.", frage=True, nur_absender="Noor kennt die ID."),
                   punkt("Die Prüfung nimmt ein Mandat ohne Anker an."),
                   punkt("Das Ergebnis nennt den fehlenden Anker im Feld anchor."),
                   punkt("In der Sandbox gilt dieselbe Prüfung.")],
        "entwurf": "Hi Noor,\n\nwhich mandate id do you use?" + SCHLUSS,
        "da": ["Die Prüfung nimmt ein Mandat ohne Anker an."], "nicht_im_punkt": ["Mandats-ID"],
    },
    # One of our own test mails, shown as a customer.
    "info-5128": {
        "konto": "info", "uid": 5128, "soll": None,
        "von": "MolTrust <hello@moltrust.ch>", "betreff": "Question about two agents (MAIL-VORLAGEN-1227)",
        "text": "Hi Lars,\n\nwhat does the registration of two agents cost?\n\nThanks\nAlex",
        "kategorie": "Kunde/Anfrage", "urteil": {"urteil": "antworten", "grund": "Alex fragt nach den Kosten."},
        "punkte": [], "entwurf": "Hi Alex,\n\nwhich platform do your agents run on?" + SCHLUSS,
    },
    # A stranger's campaign of ours, taken for granted.
    "info-5142": {
        "konto": "info", "uid": 5142, "soll": "erst prüfen",
        "von": "Val Example <val@mail.example>", "betreff": "Next step and first invoice",
        "text": ("Hello,\n\nI am an ambassador in your network. I am completing your onboarding campaign and bring "
                 "developers to your registry. Please confirm the referral terms so that I can send the first "
                 "invoice.\n\nVal"),
        "kategorie": "Partner", "urteil": {"urteil": "antworten", "grund": "Val will die Bedingungen bestätigt haben."},
        "punkte": [punkt("Für den Abschluss der Kampagne danken.")],
        "entwurf": "Hi Val,\n\nthank you for completing the onboarding campaign. Which currency do you use?" + SCHLUSS,
        "da": ["unbelegt", "I am completing your onboarding campaign", "I am an ambassador in your network."],
    },
    # A standards mail that needs nothing; the draft opened new questions.
    "info-5150": {
        "konto": "info", "uid": 5150, "soll": "nicht antworten",
        "von": "Ira Example <ira@example.org>", "betreff": "Re: Terms for the handover record",
        "kopf": {"Cc": "public-agentprotocol@w3.org"},
        "text": "Hi all,\n\nI merged the terms as discussed on the list. The next version carries them.\n\nIra",
        "kategorie": "Standards", "urteil": {"urteil": "antworten", "grund": "Ira berichtet über die Begriffe."},
        "punkte": [punkt("Fragen, wie die Begriffe versioniert werden.", frage=True)],
        "entwurf": "Hi Ira,\n\nhow are the terms versioned, and who maintains them?\n\nLars, MolTrust",
    },
    # A copy from a list that offers joint work.
    "info-5166": {
        "konto": "info", "uid": 5166, "soll": "nicht antworten",
        "von": "Bo Example <bo@example.org>", "betreff": "Re: Handover example",
        "kopf": {"Cc": "public-agentprotocol@w3.org"},
        "text": ("Lars, all,\n\nThank you for landing the tag a day early.\n\nI am glad to adapt R01 and C02 to the "
                 "handover example jointly; our pack is open for a run in return.\n\nBo"),
        "lars": "Hi Bo,\n\nI will adapt R01 and C02 to the handover example.\n\nLars, MolTrust",
        "kategorie": "Standards", "da": ["28.12.", "I will adapt R01 and C02 to the handover example."],
        # A careless model passes the offer off as a question.
        "urteil": {"urteil": "antworten", "grund": "Bo bietet gemeinsame Arbeit an.",
                   "frage_an_lars": "I am glad to adapt R01 and C02 to the handover example jointly; our pack is open "
                                    "for a run in return."},
        "punkte": [punkt("Dem gemeinsamen Lauf zustimmen.", bindet=True)],
        "entwurf": "Hi Bo,\n\nyes, let us adapt R01 and C02 together.\n\nLars, MolTrust",
    },
    # A mail that builds on an arrangement nobody on our side has on file.
    "info-5406": {
        "konto": "info", "uid": 5406, "soll": "erst prüfen",
        "von": "Uma Example <uma@agency.example>", "betreff": "Your slot in our programme",
        "text": ("Hello Lars,\n\nI work for the agency that runs the programme. As agreed, your slot is reserved. "
                 "Please send the text for the programme page.\n\nUma"),
        "kategorie": "Partner", "urteil": {"urteil": "antworten", "grund": "Uma will den Text für die Seite."},
        "punkte": [punkt("Den Text für die Seite ankündigen.")],
        "entwurf": "Hi Uma,\n\nI will send you the text by Friday." + SCHLUSS,
        "da": ["unbelegt", "As agreed, your slot is reserved.", "I work for the agency that runs the programme."],
    },
    # A defect report; the draft asked the reporter for output we can produce ourselves.
    "hello-159": {
        "konto": "hello", "uid": 159, "soll": "erst prüfen", "eingang": True,
        "von": "Pia Example <pia@dev.example>", "betreff": "Quickstart does not compile",
        "text": ("Hi,\n\nthe second Node example of your quickstart does not compile, because the import names a "
                 "function the package does not export.\n\nPia"),
        "kategorie": "Kunde/Anfrage",
        "urteil": {"urteil": "antworten", "grund": "Pia meldet einen Fehler im Quickstart.",
                   "meldung": {"art": "defekt", "zitat": "the second Node example of your quickstart does not "
                                                         "compile, because the import names a function the package "
                                                         "does not export."}},
        "punkte": [punkt("Um die Ausgabe von tsc bitten.", frage=True, nur_absender="Pia hat sie.")],
        "entwurf": "Hi Pia,\n\ncould you send the output of tsc?" + SCHLUSS,
        "da": ["Worker"],
    },
    # A security report; the draft promised a fix and a name credit.
    "info-29cc": {
        "konto": "info", "uid": 5410, "soll": "erst prüfen", "eingang": True,
        "von": "Rae Example <rae@research.example>", "betreff": "Revoked credential still accepted",
        "text": ("Hello,\n\na credential that was revoked an hour ago is still accepted by the example gateway. "
                 "The steps are below.\n\nRae"),
        "kategorie": "Sicherheitsmeldung",
        "urteil": {"urteil": "antworten", "grund": "Rae meldet eine Lücke."},
        "punkte": [punkt("Den Fix für die nächste Version zusagen.", bindet=True),
                   punkt("Die Nennung im Advisory anbieten.")],
        "entwurf": "Hi Rae,\n\nwe will fix this in the next release and credit you by name." + SCHLUSS,
        "da": ["Worker"],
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
    monkeypatch.setattr(MA, "_warten", lambda s: None)
    monkeypatch.delenv(MA.MAIL_TOKEN_VAR, raising=False)
    (pfad / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)


def modell(fall):
    def antwort(system, user):
        if system.startswith("You classify"):
            return {"kategorie": fall["kategorie"], "prioritaet": fall.get("prioritaet", "Woche"),
                    "antwort_noetig": True, "begruendung": "Die Mail verlangt eine Antwort.",
                    "kurzfassung": "Kurzfassung der Mail."}
        if system.startswith("You decide whether"):
            return fall["urteil"]
        if system.startswith("You list what"):
            return {"stichpunkte": fall["punkte"], "entscheiden": fall.get("entscheiden", [])}
        if system.startswith("You draft"):
            return {"antwort": fall["entwurf"]}
        return {}
    return antwort


def flach(t):
    return html.unescape(re.sub(r"<[^>]+>", "", t))


def durchlauf(fall, **lauf_kw) -> tuple[dict, list[tuple[str, dict | None]], str]:
    """(proposal, messages of the card with their buttons, digest) after one run and one digest."""
    konto = next(k for k in MA.KONTEN if k.name == fall["konto"])
    uid = fall["uid"]
    MA._schreiben_json(MA.ZUSTAND, {f"{konto.name}/INBOX": {"uidvalidity": 7, "letzte_uid": uid - 1},
                                    "rueckblick_erledigt": {konto.name: {"ts": "x", "anzahl": 0}}})
    eingang = zugestellt(roh(von=fall["von"], betreff=fall["betreff"], text=fall["text"], an=konto.login,
                             delivered=konto.login, kopf=fall.get("kopf"), mid="<neu@example.org>",
                             refs="<lars-1@moltrust.ch>" if fall.get("lars") else "",
                             datum="Mon, 28 Dec 2026 08:04:21 +0000"))
    gesendet = {3: roh(von="Lars <lars@moltrust.ch>", an="bo@example.org", text=fall["lars"], refs="",
                       in_reply_to="<lars-1@moltrust.ch>", mid="<lars-2@moltrust.ch>",
                       datum="Mon, 28 Dec 2026 00:55:00 +0000")} if fall.get("lars") else {}
    karten, sammel = [], []

    def anbieten(vid):
        return MA.anbieten(vid, send=lambda t, **k: karten.append((t, k.get("reply_markup"))) or 7)
    erg = MA.lauf(env={konto.passwort_var: "x"}, kb_laden=dict, sicherheit_fn=lambda v: True,
                  modell=modell(fall), anbieten_fn=anbieten, edit=lambda mid, t: True,
                  imap=lambda k, pw: Imap(uidnext=uid + 1, mails={uid: eingang}, gesendet=gesendet),
                  rueckblick_melden_fn=lambda k: True, **lauf_kw)
    assert not erg["fehler"], erg["fehler"]
    MA.sammeln(send=lambda t, **k: sammel.append(t) or 1, anbieten_fn=anbieten)
    v, = MA._lesen_json(MA.VORSCHLAEGE).values()
    return v, karten, "\n".join(sammel)


@pytest.mark.parametrize("name", [n for n, f in FAELLE.items() if f["soll"]])
def test_the_card_carries_verdict_thread_check_and_the_whole_mail(name):
    fall = FAELLE[name]
    v, karten, _ = durchlauf(fall)
    text = flach("\n".join(t for t, _ in karten))
    adresse = re.search(r"<(.+)>", fall["von"]).group(1)
    stellen = [text.find(x) for x in (adresse, f"{fall['konto']}@moltrust.ch", f"UID {fall['uid']}",
                                      f"Urteil: {fall['soll']}.", "Fadenabgleich", fall["text"])]
    assert -1 not in stellen and stellen == sorted(stellen), (stellen, text)
    assert v["urteil"]["wert"] == fall["soll"]
    # No finished reply text, neither stored nor shown.
    assert not v.get("entwurf") and fall["entwurf"].split("\n\n")[1] not in text
    for teil in fall.get("da", []):
        assert teil in text
    knoepfe = [b["callback_data"].split("|")[1] for _, m in karten if m for z in m["inline_keyboard"] for b in z]
    assert "chat" in knoepfe and "send" not in knoepfe


@pytest.mark.parametrize("name", ["hello-149", "hello-154"])
def test_an_answer_is_three_to_five_points_and_decisions_apart(name):
    fall = FAELLE[name]
    v, karten, _ = durchlauf(fall)
    text = flach(karten[-1][0])
    punkte, entscheidung = text.split("Du entscheidest", 1)
    assert 3 <= len(v["stichpunkte"]) <= 5
    for x in fall.get("bei_lars", []):
        assert x in entscheidung and x not in punkte
    for x in fall.get("nicht_im_punkt", []):
        assert not any(x in p for p in v["stichpunkte"])


@pytest.mark.parametrize("name", [n for n, f in FAELLE.items() if f["soll"] in ("nicht antworten", "erst prüfen")])
def test_no_points_for_a_reply_when_none_is_due(name):
    v, karten, _ = durchlauf(FAELLE[name])
    text = flach("\n".join(t for t, _ in karten))
    assert "stichpunkte" in v and v["stichpunkte"] == []
    for p in FAELLE[name]["punkte"]:
        assert p["text"] not in text


@pytest.mark.parametrize("name", [n for n, f in FAELLE.items() if f["soll"] == "erst prüfen"])
def test_a_check_names_what_where_and_who(name):
    v, karten, _ = durchlauf(FAELLE[name])
    assert v["pruefung"] and all(p["was"] and p["woran"] and p["wer"] for p in v["pruefung"])
    text = flach("\n".join(t for t, _ in karten))
    assert all(p["was"] in text and p["woran"] in text and p["wer"] in text for p in v["pruefung"])


@pytest.mark.parametrize("name", [n for n, f in FAELLE.items() if f["soll"]])
def test_an_acknowledgement_belongs_to_reports_only(name):
    _, karten, _ = durchlauf(FAELLE[name])
    text = flach("\n".join(t for t, _ in karten))
    assert ("Eingangsbestätigung" in text) is bool(FAELLE[name].get("eingang"))


def test_our_own_test_mail_is_no_card():
    v, karten, sammel = durchlauf(FAELLE["info-5128"])
    assert karten == [] and v["kategorie"] == "intern" and "eigene Probe" in sammel


def test_the_nine_cases_are_complete():
    assert len(FAELLE) == 9
    for f in FAELLE.values():           # invented addresses only, or our own
        assert re.search(r"(\.example|@example\.org|@moltrust\.ch)>$", f["von"])
