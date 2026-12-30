"""Lars gets the cards of the mail agent, and in time (ops MAIL-VORLAGEN-1227, 27.12.2026).

From 22.12.2026 on, cards below "sofort" waited for the digest at 08:00 and
20:00 UTC, by which time Lars had answered some of the mails. These tests replay
the delivery through the functions the cron job calls. The second half of that
order, rewriting a blocked draft, went with the drafts (MAIL-AGENT-KARTE-1230).
The mails are invented. Nothing here reaches a network.
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from app import notify
from tests.test_mail_agent import ENV, LARS, Imap, Modell, alter_entwurf, faden_ruhig, mail, roh

FRAGE = ("Hi Lars,\n\nwe would like to run your check on the registration route of our agent platform "
         "in January. Does it cover agents without a wallet, and who would be our contact?\n\nThanks\nAnna")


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


def _verarbeiten(kategorie="Partner", prioritaet="Woche", **kw):
    return MA.verarbeiten(mail(text=FRAGE), modell=Modell(kategorie=kategorie, prioritaet=prioritaet), kb={}, vor=[], **kw)


def _karte(v):
    gesendet = []
    assert MA.anbieten(v["id"], send=lambda t, **k: gesendet.append((t, k["reply_markup"])) or 7)
    text, markup = gesendet[0]
    return text, [b["callback_data"].split("|")[1] for z in markup["inline_keyboard"] for b in z]


def _lauf(mails, modell=None, **kw):
    angeboten = []
    erg = MA.lauf(env=ENV, kb_laden=dict, sicherheit_fn=lambda v: True,
                  imap=lambda k, pw: Imap(uidnext=max(mails) + 1, mails=mails),
                  modell=modell or Modell(kategorie="Partner", prioritaet="Woche"),
                  anbieten_fn=lambda vid: angeboten.append(vid) or True, edit=lambda mid, t: True,
                  rueckblick_melden_fn=lambda k: True, **kw)
    assert not erg["fehler"], erg["fehler"]
    return angeboten


# ── A mail to Lars that needs a reply does not wait for the digest ──

def test_a_direct_mail_is_offered_in_the_same_run():
    assert len(_lauf({10: roh(text=FRAGE)})) == 1


def test_a_card_put_off_with_spaeter_comes_back_as_a_new_message():
    """app/notify.py sends the same text once; the second card has to differ."""
    v = _verarbeiten()
    erste, _ = _karte(v)
    with MA._vorschlaege_gesperrt() as d:
        d[v["id"]]["status"] = "spaeter"
    zweite, _ = _karte(v)
    assert notify.fingerprint(erste) != notify.fingerprint(zweite)


def test_the_run_and_the_digest_do_not_send_the_same_card_twice():
    v = _verarbeiten()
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
    v = MA.verarbeiten(m, modell=Modell(kategorie="Standards", prioritaet="Woche"), kb={}, vor=[])
    assert v["status"] == "wartet" and MA.faellige_karten() == []


def test_a_card_telegram_did_not_take_is_tried_again_but_not_forever():
    v = _verarbeiten()
    for _ in range(MA.KARTE_VERSUCHE):
        assert MA.faellige_karten() == [v["id"]]
        assert MA.anbieten(v["id"], send=lambda t, **k: None) is False
    assert MA.faellige_karten() == []
    angeboten = []                      # the digest still has it
    MA.sammeln(send=lambda t, **k: 1, anbieten_fn=lambda vid: angeboten.append(vid) or True)
    assert angeboten == [v["id"]]


def test_without_the_model_mails_wait_for_the_digest():
    v = MA.verarbeiten(mail(text=FRAGE), modell=None, kb={}, vor=[])
    assert v["status"] == "wartet" and MA.faellige_karten() == []


def test_an_old_undelivered_sofort_card_does_not_come_up_again():
    v = MA.verarbeiten(mail(text=FRAGE), modell=Modell(prioritaet="sofort"), kb={}, vor=[])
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


# ── Invariant c-mail-vorlagen-kommen-an ──

def _woche(root, *karten):
    d = {f"{i}" * 32: dict({"mail": f"m{i}", "karte": MA.MK.KARTE, "ohne_punkte": True, "stichpunkte": [],
                            "status": "offen", "erstellt_at": MA._iso()}, **e) for i, e in enumerate(karten)}
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps(d))


def test_invariant_finds_a_week_without_points_or_a_delivered_card(root):
    _woche(root, {}, {}, {"telegram_message_id": -5})       # held over night, not delivered
    befunde = MA.pruefe_vorlagen()
    assert len(befunde) == 2 and "keine kam bei Lars an" in befunde[0] and "keine Stichpunkte" in befunde[1]
    assert MA.main(["--pruefe-vorlagen"]) == 1
    _woche(root, {"stichpunkte": ["a"]}, {}, {})
    assert len(MA.pruefe_vorlagen()) == 1


def test_invariant_quiet_cases(root):
    _woche(root, {"stichpunkte": ["a"]}, {"telegram_message_id": 7}, {})     # normal operation
    assert MA.pruefe_vorlagen() == [] and MA.main(["--pruefe-vorlagen"]) == 0
    _woche(root, {}, {})                                                # a quiet week
    assert MA.pruefe_vorlagen() == []
    _woche(root, {"mail": "m"}, {"mail": "m"}, {"mail": "m"})           # three versions, one mail
    assert MA.pruefe_vorlagen() == []
    _woche(root, *[{"erstellt_at": "2026-12-01T00:00:00+00:00"}] * 3)   # outside the window
    assert MA.pruefe_vorlagen() == []
    _woche(root, *[{"probe": "ok"}] * 3)
    assert MA.pruefe_vorlagen() == []
    _woche(root, *[{"ohne_punkte": False, "telegram_message_id": 7}] * 3)   # nothing to answer: no points due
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
    return MA.neue_fassung(vid, "kürzer", env=ENV, modell=Modell(),
                           imap=lambda k, pw: Imap(mails={7: roh(text=FRAGE)}), **kw)


@pytest.mark.parametrize("gemeldet", [True, False])
def test_a_card_overtaken_after_it_was_written_keeps_the_thread_check_green(root, monkeypatch, gemeldet):
    v = _verarbeiten()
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
    v = _verarbeiten()
    vorher = MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]
    monkeypatch.setattr(MA, "_kb_laden", dict)
    monkeypatch.setattr(MA, "fadenabgleich", _unvollstaendig)
    assert _neu_schreiben(v["id"]) is None
    assert MA._lesen_json(MA.VORSCHLAEGE)[v["id"]] == vorher
    assert MA.pruefe_faden() == []


def _speicher(root, vid, **felder):
    v = _verarbeiten()
    alter_entwurf(v["id"])
    v = MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]
    basis = {k: x for k, x in v.items() if k != "id"}
    basis["faden"] = dict(basis["faden"], juenger=1)
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps({vid: dict(basis, **felder)}))


def test_the_three_the_rerun_closed_before_this_fix_count_as_reported(root):
    vid = "a" * 32
    _speicher(root, vid, status="ueberholt")
    MA._schreiben_json("nachlauf-1227.json", {"faelle": {vid: {"status_neu": "ueberholt"}}})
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
