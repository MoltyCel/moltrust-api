"""The mail agent reads the thread from the server, not from a device (ops MAILQUELLE-IMAP-1218).

18.12.2026: replies Lars sent from his iPhone were missing on the Mac. The
agent reads the account over IMAP (INBOX and every \\Sent folder, EXAMINE),
so what any device stored on the server is in its view, and nothing that
lies only on one device is. These tests run the real check against an IMAP
fake; nothing here reaches a network.

    1. a reply stored in the server's sent folder (as an iPhone does) is in the thread state
    2. a message also present in the agent's store counts once, not twice
    3. server access fails: no draft, the failure is reported, no local fallback
    4. reading sends only EXAMINE, SEARCH and FETCH with BODY.PEEK
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from tests.test_mail_abgleich import ANTWORT, FRAGE, FadenImap, _lauf, _vorschlag
from tests.test_mail_abgleich import root  # noqa: F401  (fixture)
from tests.test_mail_agent import ENV, Modell, roh

IPHONE = dict(von="Lars Kroehl <lars@moltrust.ch>", an="asker@example.org",
              betreff="Re: Question on delegated grant scope", mid="<iphone-1@moltrust.ch>",
              refs="<frage-1@example.org>", in_reply_to="<frage-1@example.org>",
              text="Sent from my iPhone", datum="Thu, 17 Dec 2026 18:30:00 +0100",
              kopf={"X-Mailer": "iPhone Mail (22C152)"})


def test_reply_in_the_server_sent_folder_is_in_the_thread_state(capsys):
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE)}, gesendet={5: roh(**IPHONE)})
    rc, zeilen = MA.fadenstand_zeigen("frage-1@example.org", env=ENV, imap=lambda k, pw: c,
                                      holen=lambda url: (404, "", ""))
    print("\n" + "\n".join(zeilen))
    assert rc == 0
    text = "\n".join(zeilen)
    assert "Quellen INBOX, Sent, Sent Messages" in text
    assert "Anlass 2026-12-17T10:00:00+00:00 von asker@example.org (info/INBOX UID 10)" in text
    assert "jünger 2026-12-17T17:30:00+00:00 Postfach von lars@moltrust.ch (info/Sent UID 5)" in text
    assert "juenger=1 geprueft=True" in text
    assert "Sent from my iPhone" not in text and "Question" not in text


def test_reply_in_the_sent_folder_stops_the_draft_in_a_run(root):  # noqa: F811
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE)}, gesendet={5: roh(**IPHONE)})
    modell = Modell()
    _lauf(c, modell=modell)
    v = _vorschlag(root, 10)
    # Lars' reply names this Message-ID: answered, no draft, no model draft call.
    assert v["status"] == "beantwortet" and v["entwurf"] is None
    assert not any(a.startswith("You list what") for a in modell.aufrufe)


def test_same_message_in_mailbox_and_store_counts_once(root):  # noqa: F811
    """Counter-probe: a copy of the younger answer outside the mailbox (here the
    agent's store) does not count the thread twice."""
    gespeichert = {"b" * 32: {"konto": "info", "message_id": ANTWORT["mid"],
                              "in_reply_to": ANTWORT["in_reply_to"], "references": "",
                              "absender": "answerer@example.net", "betreff": ANTWORT["betreff"],
                              "datum": ANTWORT["datum"]}}
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps(gespeichert))
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE), 11: roh(**ANTWORT)})
    m = MA.zerlegen(roh(**FRAGE), MA.KONTEN[0], "INBOX", 10)
    s = MA.fadenabgleich(m, c=c, ordner_liste=["INBOX", "Sent"], holen=lambda url: (404, "", ""))
    print(f"\nGEGENPROBE: gelesen={s.gelesen} juenger={len(s.juengere)} "
          f"orte={[f.ort for f in s.juengere]}")
    assert len(s.juengere) == 1
    assert s.juengere[0].ort == "info/INBOX UID 11"


class Ausfall(FadenImap):
    def select(self, ordner, readonly=False):
        raise OSError("connection reset")


def test_server_access_fails_no_draft_and_reported(root):  # noqa: F811
    # Login fails: the run reports it, the heartbeat turns to "fehler".
    def kaputt(k, pw):
        raise OSError("unreachable")
    erg = MA.lauf(env=ENV, modell=Modell(), kb_laden=dict, imap=kaputt,
                  anbieten_fn=lambda v: True, sicherheit_fn=lambda v: True,
                  rueckblick_melden_fn=lambda k: True)
    assert erg["neu"] == 0 and any("login OSError" in f for f in erg["fehler"])
    # Mailbox fails during the thread check: no draft, the reason is on the proposal,
    # even though the store could have answered.
    m = MA.zerlegen(roh(**FRAGE), MA.KONTEN[0], "INBOX", 10)
    modell = Modell()
    v = MA.verarbeiten(m, modell=modell, kb={}, vor=[],
                       faden=lambda mm: MA.fadenabgleich(mm, c=Ausfall(), ordner_liste=["INBOX"],
                                                         holen=lambda url: (404, "", "")))
    print(f"\nAUSFALL: status={v['status']} hinweis={v['hinweis']}")
    assert v["entwurf"] is None and v["status"] == "wartet"
    assert "Fadenabgleich nicht vollständig" in v["hinweis"] and "OSError" in v["hinweis"]
    assert not any(a.startswith("You list what") for a in modell.aufrufe)
    # The command line check says so too, with exit code 2.
    rc, zeilen = MA.fadenstand_zeigen("frage-1@example.org", env=ENV, imap=kaputt)
    assert rc == 2 and "Serverzugriff fehlgeschlagen: OSError" in zeilen[-1]


def test_reading_never_changes_the_mailbox():
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE)}, gesendet={5: roh(**IPHONE)})
    MA.fadenstand_zeigen("frage-1@example.org", env=ENV, imap=lambda k, pw: c,
                         holen=lambda url: (404, "", ""))
    assert c.befehle
    assert all(b[2] is True for b in c.befehle if b[0] == "select")
    uid = [b for b in c.befehle if b[0] == "uid"]
    assert {b[1] for b in uid} <= {"SEARCH", "FETCH"}
    assert all(any(x.startswith("(BODY.PEEK[") for x in b) for b in uid if b[1] == "FETCH")


@pytest.mark.parametrize("verb", ["store", "copy", "move", "expunge", "append", "delete"])
def test_no_writing_imap_call_in_the_read_path(verb):
    """The reading functions never call a writing IMAP verb (the only append is
    the copy of a sent reply in _gesendet_ablegen, behind the sending lock)."""
    import inspect
    for fn in (MA.neue_uids, MA.gesendet_lesen, MA.faden_postfach, MA.fadenabgleich,
               MA.fadenstand_zeigen, MA.vormails, MA.verlauf_gesendet):
        src = inspect.getsource(fn)
        assert f"c.{verb}(" not in src
        assert f'"{verb.upper()}"' not in src
