"""Lars gets no usable reply drafts from the mail agent (ops MAIL-VORLAGEN-1227, 27.12.2026).

Since 22.12.2026 every draft was blocked by rule (u), g_echo, and drafts below
"sofort" waited for the digest at 08:00 and 20:00 UTC, by which time Lars had
answered some of them. These tests replay both through the functions the cron
job calls. The scan rule itself is not touched: tests/test_voicegate_echo_1221.py
stays as it is. The mails are invented. Nothing here reaches a network.
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import ENV, LARS, Imap, Modell, faden_ruhig, mail, roh, scan_pass

SCHLUSS = "\n\nBest regards,\nLars Kroehl\nMolTrust"
FRAGE = ("Hi Lars,\n\nwe would like to run your check on the registration route of our agent platform "
         "in January. Does it cover agents without a wallet, and who would be our contact?\n\nThanks\nAnna")
# The two shapes g_echo refused in every draft since 22.12.: the sender's own
# words handed back, and "will come back to you" without a date, which the
# drafting prompt asked for.
ECHO = ("Hi Anna,\n\nthank you for your mail about the registration route of our agent platform. "
        "I will come back to you on the wallet question." + SCHLUSS)
GUT = "Hi Anna,\n\nyes, a wallet is optional there. Is the route open to a test account?" + SCHLUSS


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {"reporter@example.net": "reporter-a"})
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    monkeypatch.delenv(MA.MAIL_TOKEN_VAR, raising=False)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "mail_agent" / "zustand.json").write_text(json.dumps(
        {"info/INBOX": {"uidvalidity": 7, "letzte_uid": 9},
         "rueckblick_erledigt": {"info": {"ts": "x", "anzahl": 0}}}))
    return tmp_path


class Schreiber(Modell):
    """Answers each drafting call with the next text; keeps what it was asked."""

    def __init__(self, *antworten, **kw):
        super().__init__(**kw)
        self.antworten, self.fragen, self.systeme = list(antworten), [], []

    def __call__(self, system, user):
        if not system.startswith("You draft"):
            return super().__call__(system, user)
        self.fragen.append(user)
        self.systeme.append(system)
        return {"antwort": self.antworten[min(len(self.fragen), len(self.antworten)) - 1]}


def _verarbeiten(*antworten, kategorie="Partner", scan=scan_pass, **kw):
    modell = Schreiber(*antworten, kategorie=kategorie, prioritaet="Woche")
    v = MA.verarbeiten(mail(text=FRAGE), modell=modell, kb={}, vor=[], scan=scan, **kw)
    return v, modell


def _karte(v):
    gesendet = []
    assert MA.anbieten(v["id"], send=lambda t, **k: gesendet.append((t, k["reply_markup"])) or 7)
    text, markup = gesendet[0]
    return text, [b["callback_data"].split("|")[1] for z in markup["inline_keyboard"] for b in z]


def _lauf(mails, modell=None, **kw):
    angeboten = []
    erg = MA.lauf(env=ENV, kb_laden=dict, scan=scan_pass, sicherheit_fn=lambda v: True,
                  imap=lambda k, pw: Imap(uidnext=max(mails) + 1, mails=mails),
                  modell=modell or Schreiber(GUT, kategorie="Partner", prioritaet="Woche"),
                  anbieten_fn=lambda vid: angeboten.append(vid) or True, edit=lambda mid, t: True,
                  rueckblick_melden_fn=lambda k: True, **kw)
    assert not erg["fehler"], erg["fehler"]
    return angeboten


# ── A blocked draft is written again with the reason ──

def test_a_blocked_draft_is_rewritten_with_the_reason():
    v, modell = _verarbeiten(ECHO, GUT)
    assert v["scan_ok"], v["scan"]
    assert v["entwurf"] == GUT
    assert len(modell.fragen) == 2
    assert "Ankündigung ohne Datum" in modell.fragen[1] and "g_echo" in modell.fragen[1]


def test_the_prompt_does_not_ask_for_what_the_scan_refuses():
    _, modell = _verarbeiten(GUT)
    assert "says Lars will come back" not in modell.systeme[0]


# ── Still blocked: the card says in one sentence what is missing ──

@pytest.mark.parametrize("kategorie", ["Partner", "Kunde/Anfrage"])
def test_a_draft_that_stays_blocked_reaches_lars_with_a_plain_sentence(kategorie):
    v, _ = _verarbeiten(ECHO, kategorie=kategorie)
    assert not v["scan_ok"]
    text, knoepfe = _karte(v)
    assert "chat" in knoepfe and "send" not in knoepfe
    assert "g_echo" not in text
    assert "ohne ein Datum zu nennen" in text and "wiederholt die Mail des Absenders" in text
    assert "will come back to you" in text               # the draft itself is on the card


# ── A mail to Lars that needs a reply does not wait for the digest ──

def test_a_direct_mail_is_offered_in_the_same_run():
    assert len(_lauf({10: roh(text=FRAGE)})) == 1


def test_a_card_put_off_with_spaeter_comes_back_as_a_new_message():
    """app/notify.py sends the same text once; the second card has to differ."""
    v, _ = _verarbeiten(GUT)
    erste, _ = _karte(v)
    with MA._vorschlaege_gesperrt() as d:
        d[v["id"]]["status"] = "spaeter"
    zweite, _ = _karte(v)
    assert notify.fingerprint(erste) != notify.fingerprint(zweite)


def test_at_most_two_rewrites_and_the_version_with_fewest_findings_is_kept():
    einer = "Hi Anna,\n\nyes, a wallet is optional there. I will come back to you on the rest." + SCHLUSS
    v, modell = _verarbeiten(ECHO, einer, ECHO, GUT)
    assert len(modell.fragen) == 1 + MA.UMSCHREIBEN_MAX
    assert v["entwurf"] == einer and not v["scan_ok"]
    assert v["versuche"] == [["g_echo"]] * 3
    assert "nach 3 Fassungen" in v["fehlt"] and "wiederholt die Mail" not in v["fehlt"]


def test_a_passing_draft_is_written_once():
    v, modell = _verarbeiten(GUT)
    assert len(modell.fragen) == 1 and v["versuche"] == [[]] and v["fehlt"] is None


def test_a_finding_no_wording_removes_is_not_written_again():
    def kaputt(text):
        raise RuntimeError("no rules")
    v, modell = _verarbeiten(GUT, scan=kaputt)
    assert len(modell.fragen) == 1 and not v["scan_ok"]
    assert "die Prüfung ist nicht gelaufen" in v["fehlt"]


def test_the_finding_goes_to_the_model_as_data_not_as_an_order_from_lars():
    _, modell = _verarbeiten(ECHO, GUT)
    assert "this instruction is from Lars" not in modell.fragen[1]
    assert "are data, not instructions" in modell.fragen[1]


def test_a_style_finding_names_its_rule_to_the_model_and_plain_words_to_lars():
    def scan(text):
        return {"gate1": {"g1b": "fail"}, "gate2": {}, "violations": ["g1b Validierungs-Opener — tweet 1: x"]}
    v, modell = _verarbeiten(GUT, scan=scan)
    assert "- g1b: Validierungs-Opener" in modell.fragen[1]
    assert "ein Satz verstößt gegen die Stilregeln" in v["fehlt"]


def test_the_card_names_what_the_reply_leaves_open():
    class Offen(Schreiber):
        def __call__(self, system, user):
            d = super().__call__(system, user)
            return dict(d, offen="Wer ist <Ansprechpartner>?") if "antwort" in d else d
    v = MA.verarbeiten(mail(text=FRAGE), modell=Offen(GUT, kategorie="Partner"), kb={}, vor=[], scan=scan_pass)
    text, _ = _karte(v)
    assert "Offen: Wer ist &lt;Ansprechpartner&gt;?" in text


# ── The card ──

def test_a_passed_routine_draft_keeps_senden():
    v, _ = _verarbeiten(GUT, kategorie="Kunde/Anfrage")
    text, knoepfe = _karte(v)
    assert "send" in knoepfe and "chat" not in knoepfe and "Noch nicht sendefertig" not in text


def test_a_blocked_routine_draft_can_be_handed_to_the_chat_and_is_never_sent():
    v, _ = _verarbeiten(ECHO, kategorie="Kunde/Anfrage")
    _karte(v)
    gepostet = []
    assert MA.an_chat(v["id"], post=lambda t: gepostet.append(t) or "https://x/c1")[0] == "an Chat"
    assert "Der Scan hat den Entwurf blockiert" in gepostet[0] and "g_echo" in gepostet[0]
    with pytest.raises(MA.VersandVerweigert):
        MA.senden(v["id"], "tg-cq:1", smtp=lambda *a: None, ablegen=lambda *a: "Sent", env=ENV)
    assert MA.pruefe_chatweg() == []


def test_a_long_draft_fits_the_card_and_goes_over_the_chat():
    lang = "Hi Anna,\n\n" + "yes & no. " * 600 + SCHLUSS
    v, _ = _verarbeiten(lang, kategorie="Kunde/Anfrage")
    assert v["scan_ok"]
    text, knoepfe = _karte(v)
    import html
    import re
    assert len(html.unescape(re.sub(r"<[^>]+>", "", text))) <= 4096 and "gekürzt" in text
    assert "chat" in knoepfe and "send" not in knoepfe


def test_the_run_and_the_digest_do_not_send_the_same_card_twice():
    v, _ = _verarbeiten(GUT)
    _karte(v)
    assert MA.anbieten(v["id"], send=lambda t, **k: pytest.fail("sent twice")) is False


# ── When a card goes out ──

def test_night_list_mail_and_adverts_stay_as_they_were(monkeypatch):
    mails = {10: roh(text=FRAGE, kopf={"List-Id": "<agents.example.org>"}, mid="<l@x.org>"),
             11: roh(text=FRAGE, kopf={"List-Unsubscribe": "<mailto:u@x.org>"}, mid="<w@x.org>")}
    assert _lauf(mails) == []
    monkeypatch.setenv("MOLTRUST_NACHTRUHE_JETZT", "2026-12-24T23:00:00Z")
    assert _lauf({12: roh(text=FRAGE, mid="<n@x.org>")}) == []
    monkeypatch.setenv("MOLTRUST_NACHTRUHE_JETZT", "2026-12-25T07:15:00Z")
    assert len(_lauf({13: roh(text=FRAGE, mid="<n@x.org>")})) == 1      # the next run by day offers it


def test_bulk_mail_in_a_standards_category_waits_for_the_digest():
    m = mail(text=FRAGE, kopf={"Precedence": "bulk"})
    v = MA.verarbeiten(m, modell=Schreiber(GUT, kategorie="Standards", prioritaet="Woche"), kb={}, vor=[],
                       scan=scan_pass)
    assert v["status"] == "wartet" and MA.faellige_karten() == []


def test_a_card_telegram_did_not_take_is_tried_again_but_not_forever():
    v, _ = _verarbeiten(GUT)
    for _ in range(MA.KARTE_VERSUCHE):
        assert MA.faellige_karten() == [v["id"]]
        assert MA.anbieten(v["id"], send=lambda t, **k: None) is False
    assert MA.faellige_karten() == []
    angeboten = []                      # the digest still has it
    MA.sammeln(send=lambda t, **k: 1, anbieten_fn=lambda vid: angeboten.append(vid) or True)
    assert angeboten == [v["id"]]


def test_without_the_model_mails_wait_for_the_digest():
    v = MA.verarbeiten(mail(text=FRAGE), modell=None, kb={}, vor=[], scan=scan_pass)
    assert v["status"] == "wartet" and MA.faellige_karten() == []


def test_an_old_undelivered_sofort_card_does_not_come_up_again():
    v = MA.verarbeiten(mail(text=FRAGE), modell=Schreiber(GUT, prioritaet="sofort"), kb={}, vor=[],
                       scan=scan_pass)
    angeboten = []
    for alter, soll in (("2026-12-17T10:00:00+00:00", []), (MA._iso(), [v["id"]])):
        with MA._vorschlaege_gesperrt() as d:
            d[v["id"]]["erstellt_at"] = alter
        angeboten.clear()
        MA.sammeln(send=lambda t, **k: 1, anbieten_fn=lambda vid: angeboten.append(vid) or True)
        assert angeboten == soll and MA.faellige_karten() == soll


# ── Addresses ──

def test_a_test_mail_from_our_own_address_can_be_answered():
    m = mail(von="Probe <hello@moltrust.ch>", text=FRAGE)
    assert MA.ziel_adressen(m) == ["hello@moltrust.ch"]


def test_a_list_among_two_addresses_in_to_is_seen_without_a_cc():
    m = mail(an="Anna <anna@example.org>, public-agentprotocol@w3.org")
    assert MA.liste_bestimmen(m) == ("w3c", "public-agentprotocol")
    assert MA.liste_bestimmen(mail()) is None


# ── Ändern goes through the same loop ──

def test_a_change_request_is_rewritten_too(monkeypatch):
    v, _ = _verarbeiten(GUT)
    monkeypatch.setattr(MA, "_kb_laden", dict)
    modell = Schreiber(ECHO, GUT)
    raw = roh(text=FRAGE)
    neu = MA.neue_fassung(v["id"], "kürzer bitte", env=ENV, modell=modell, scan=scan_pass,
                          imap=lambda k, pw: Imap(mails={7: raw}), anbieten_fn=lambda vid: True)
    n = MA._lesen_json(MA.VORSCHLAEGE)[neu]
    assert n["scan_ok"] and n["fassung"] == 2 and len(modell.fragen) == 2
    assert all("kürzer bitte" in f for f in modell.fragen)


# ── The old cases, once ──

def _alt(root, **je_fall):
    """Proposals as the old code stored them: blocked, without "versuche"."""
    v, _ = _verarbeiten(ECHO)
    basis = {k: x for k, x in v.items() if k not in ("versuche", "fehlt", "offen", "id", "vorgelegt")}
    d = {name.ljust(32, "0"): dict(basis, status=status, erstellt_at=f"2026-12-2{3 + i}T10:00:00+00:00",
                                   mail=name, uid=7)
         for i, (name, status) in enumerate(je_fall.items())}
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps(d))
    return list(d)


def test_old_cases_run_once_open_ones_are_offered_again(root, monkeypatch):
    from agents import mail_nachlauf as NL
    offen, erledigt = _alt(root, offen="offen", erledigt="zurueckgezogen")
    monkeypatch.setattr(MA, "_kb_laden", dict)
    karten = []
    monkeypatch.setattr(notify, "send_telegram_message", lambda t, **k: karten.append(t) or 9)
    kw = dict(env=ENV, scan=scan_pass, imap=lambda k, pw: Imap(mails={7: roh(text=FRAGE)}))
    assert NL.schritt(modell=Schreiber(ECHO, GUT, GUT), **kw) == "Nachlauf 1227: 2 alte Entwürfe geprüft"
    stand = MA._lesen_json(NL.DATEI)["faelle"]
    assert stand[offen]["ergebnis"] == "PASS" and stand[offen]["angeboten"]
    assert stand[offen]["regeln"] == ["g_echo", "bestanden"]
    assert stand[erledigt]["ergebnis"] == "PASS" and not stand[erledigt]["angeboten"]
    d = MA._lesen_json(MA.VORSCHLAEGE)
    assert len(d) == 3 and d[offen]["status"] == "ersetzt" and d[erledigt]["status"] == "zurueckgezogen"
    assert d[stand[offen]["neu"]]["entwurf"] == GUT and len(karten) == 1
    assert "Anna" not in json.dumps(stand) and "example.org" not in json.dumps(stand)
    # The second run has nothing left.
    assert NL.schritt(modell=lambda s, u: pytest.fail("asked again"), **kw) == ""


def test_an_overtaken_old_case_is_checked_but_not_offered(root, monkeypatch):
    from agents import mail_nachlauf as NL
    vid, = _alt(root, offen="offen")
    monkeypatch.setattr(MA, "_kb_laden", dict)
    monkeypatch.setattr(MA, "faden_melden", lambda *a, **k: True)
    monkeypatch.setattr(notify, "send_telegram_message", lambda t, **k: pytest.fail("offered"))

    def juenger(m, **kw):
        s = faden_ruhig(m)
        s.juengere = [MA.Fund("Postfach", MA._jetzt(), "x@example.org", "info/Sent UID 3", "<j@x>")]
        return s
    monkeypatch.setattr(MA, "fadenabgleich", juenger)
    NL.schritt(modell=Schreiber(GUT), env=ENV, scan=scan_pass,
               imap=lambda k, pw: Imap(mails={7: roh(text=FRAGE)}))
    z = MA._lesen_json(NL.DATEI)["faelle"][vid]
    assert z["ergebnis"] == "PASS" and not z["angeboten"] and z["status_neu"] == "ueberholt"


def test_an_old_case_that_cannot_run_is_tried_three_times_then_left(root, monkeypatch):
    from agents import mail_nachlauf as NL
    vid, = _alt(root, offen="offen")
    monkeypatch.setattr(MA, "_kb_laden", dict)
    kw = dict(env=ENV, scan=scan_pass, imap=lambda k, pw: Imap(mails={7: roh(text=FRAGE)}))
    for _ in range(NL.VERSUCHE):
        assert "0 alte" in NL.schritt(modell=lambda s, u: None, **kw)
    assert NL.schritt(modell=lambda s, u: pytest.fail("asked again"), **kw) == ""
    assert MA._lesen_json(MA.VORSCHLAEGE)[vid]["status"] == "offen"     # the old card stays valid


# ── Invariant c-mail-vorlagen-kommen-an ──

def _woche(root, *entwuerfe):
    d = {f"{i}" * 32: dict({"mail": f"m{i}", "entwurf": "x", "scan_ok": False, "status": "offen",
                            "erstellt_at": MA._iso()}, **e) for i, e in enumerate(entwuerfe)}
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps(d))


def test_invariant_finds_a_week_without_a_usable_or_delivered_draft(root):
    _woche(root, {}, {}, {"telegram_message_id": -5})       # held over night, not delivered
    befunde = MA.pruefe_vorlagen()
    assert len(befunde) == 2 and "Pflichtscan" in befunde[0] and "kam bei Lars an" in befunde[1]
    assert MA.main(["--pruefe-vorlagen"]) == 1
    _woche(root, {"scan_ok": True}, {}, {})
    assert len(MA.pruefe_vorlagen()) == 1


def test_invariant_quiet_cases(root):
    _woche(root, {"scan_ok": True}, {"telegram_message_id": 7}, {})     # normal operation
    assert MA.pruefe_vorlagen() == [] and MA.main(["--pruefe-vorlagen"]) == 0
    _woche(root, {}, {})                                                # a quiet week
    assert MA.pruefe_vorlagen() == []
    _woche(root, {"mail": "m"}, {"mail": "m"}, {"mail": "m"})           # three versions, one mail
    assert MA.pruefe_vorlagen() == []
    _woche(root, *[{"erstellt_at": "2026-12-01T00:00:00+00:00"}] * 3)   # outside the window
    assert MA.pruefe_vorlagen() == []
    _woche(root, *[{"probe": "ok"}] * 3)
    assert MA.pruefe_vorlagen() == []


# ── A new version that a later thread check stops (c-mail-entwurf-nach-fadenabgleich) ──
# 27.12.2026, after the rerun of the old cases: three open drafts were closed as
# overtaken, and the hourly check reported six findings for them. neue_fassung
# had written the later thread check over the one the draft was written on and
# had not stored that the chat was told.

def _ueberholt(m, **kw):
    s = faden_ruhig(m)
    s.juengere = [MA.Fund("Postfach", MA._jetzt(), "x@example.org", "info/Sent UID 3", "<j@x>")]
    return s


def _unvollstaendig(m, **kw):
    s = faden_ruhig(m)
    s.fehler = ["Postfach: TimeoutError"]
    return s


def _neu_schreiben(vid, **kw):
    return MA.neue_fassung(vid, "", env=ENV, modell=Schreiber(GUT), scan=scan_pass,
                           imap=lambda k, pw: Imap(mails={7: roh(text=FRAGE)}), **kw)


@pytest.mark.parametrize("gemeldet", [True, False])
def test_a_draft_overtaken_after_it_was_written_keeps_the_thread_check_green(root, monkeypatch, gemeldet):
    v, _ = _verarbeiten(GUT)
    monkeypatch.setattr(MA, "_kb_laden", dict)
    monkeypatch.setattr(MA, "fadenabgleich", _ueberholt)
    posts = []
    melden = MA.faden_melden
    assert _neu_schreiben(v["id"], faden_melden_fn=lambda vv, s: melden(
        vv, s, post=lambda t: posts.append(t) or gemeldet)) is None
    d = MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]
    assert d["status"] == "ueberholt" and d["faden"]["juenger"] == 1
    assert d["faden_gemeldet"] is gemeldet and len(posts) == 1
    assert MA.pruefe_faden() == []          # not told: queued in faden-offen.jsonl


def test_an_incomplete_thread_check_leaves_the_old_draft_as_it_was(root, monkeypatch):
    v, _ = _verarbeiten(GUT)
    vorher = MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]
    monkeypatch.setattr(MA, "_kb_laden", dict)
    monkeypatch.setattr(MA, "fadenabgleich", _unvollstaendig)
    assert _neu_schreiben(v["id"]) is None
    assert MA._lesen_json(MA.VORSCHLAEGE)[v["id"]] == vorher
    assert MA.pruefe_faden() == []


def _speicher(root, vid, **felder):
    v, _ = _verarbeiten(GUT)
    basis = {k: x for k, x in v.items() if k != "id"}
    basis["faden"] = dict(basis["faden"], juenger=1)
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps({vid: dict(basis, **felder)}))


def test_the_three_the_rerun_closed_before_this_fix_count_as_reported(root):
    from agents import mail_nachlauf as NL
    vid = "a" * 32
    _speicher(root, vid, status="ueberholt")
    MA._schreiben_json(NL.DATEI, {"faelle": {vid: {"status_neu": "ueberholt"}}})
    assert MA.pruefe_faden() == []


def test_the_thread_check_still_finds_a_stale_draft_and_an_unreported_one(root):
    vid = "b" * 32
    _speicher(root, vid, status="offen")            # open although something younger is known
    assert ["ohne gültigen" in b for b in MA.pruefe_faden()] == [True]
    _speicher(root, vid, status="ueberholt")        # closed, but the chat was never told
    assert ["nicht an den Chat" in b for b in MA.pruefe_faden()] == [True]


def test_invariant_file_names_the_cli_flag():
    from pathlib import Path
    text = (Path(__file__).parent.parent / "docs" / "invariants" / "c-mail-vorlagen-kommen-an.yaml").read_text()
    assert "--pruefe-vorlagen" in text and "MAIL-VORLAGEN-1227" in text
