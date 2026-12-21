"""Thread check before every draft (ops MAIL-ABGLEICH-1218, 18.12.2026).

A reply was drafted while a younger answer from someone else already sat in
the mailbox and had answered the question. These tests run the real check
(mailbox, stored mails, public list archive) against fakes for IMAP and the
archive. Nothing here reaches a network.

    1. younger answer in the same thread (mailbox): no draft, a report to the chat
    2. no younger answer: a draft with the header line
    3./4. younger answer only in the W3C / IETF archive: no draft
    5. archive unreadable: no draft (never the permissive side)
    6. the voice_gate rule refuses a draft without a complete record
"""
from __future__ import annotations

import json

import pytest

from agents import mail_agent as MA
from agents import voice_gate
from app import notify
from tests.test_mail_agent import ENV, Imap, Modell, roh, scan_pass

LARS = 4242
FRAGE = dict(von="Asker Example <asker@example.org>", an="lars@moltrust.ch",
             betreff="Question on delegated grant scope", mid="<frage-1@example.org>", refs="",
             text="Hi Lars, does the grant scope cover sub-agents? Thanks", datum="Thu, 17 Dec 2026 10:00:00 +0000")
ANTWORT = dict(von="Answerer Example <answerer@example.net>", an="lars@moltrust.ch",
               betreff="Re: Question on delegated grant scope", mid="<antwort-1@example.net>",
               refs="<frage-1@example.org>", in_reply_to="<frage-1@example.org>",
               text="Yes, it does, see section 4.", datum="Thu, 17 Dec 2026 15:54:00 +0100")


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {})
    d = tmp_path / "data" / "mail_agent"
    d.mkdir(parents=True)
    (d / "zustand.json").write_text(json.dumps({
        "info/INBOX": {"uidvalidity": 7, "letzte_uid": 9},
        "rueckblick_erledigt": {"info": {"ts": "x", "anzahl": 0}},
        "ablage_rueckblick_erledigt": {"info": {"ts": "x", "anzahl": 0}}}))
    return tmp_path


class FadenImap(Imap):
    """Imap fake that answers the thread searches like a server: HEADER and SUBJECT."""

    def uid(self, cmd, *args):
        if cmd == "SEARCH" and len(args) >= 4 and args[1] == "HEADER":
            feld, wert = args[2], args[3].strip('"')
            treffer = [u for u, r in self._ordner().items()
                       if wert.lower() in str(MA.email.message_from_bytes(r).get(feld, "")).lower()]
            self.befehle.append(("uid", cmd) + tuple(str(a) for a in args))
            return "OK", [" ".join(map(str, sorted(treffer))).encode()]
        if cmd == "SEARCH" and "SUBJECT" in args:
            wert = args[-1].strip('"').lower()
            treffer = [u for u, r in self._ordner().items()
                       if wert in str(MA.email.message_from_bytes(r).get("Subject", "")).lower()]
            self.befehle.append(("uid", cmd) + tuple(str(a) for a in args))
            return "OK", [" ".join(map(str, sorted(treffer))).encode()]
        return super().uid(cmd, *args)

    def _ordner(self):
        if self.ordner == "INBOX":
            return self.mails
        if self.ordner == "Sent":
            return self.gesendet
        return {}


class Archiv:
    """Fake archive: url -> (status, text, location); everything else 404. Records URLs."""

    def __init__(self, seiten=None, fehler=None):
        self.seiten, self.fehler, self.urls = seiten or {}, fehler, []

    def __call__(self, url):
        self.urls.append(url)
        if self.fehler:
            return self.fehler, "", ""
        return self.seiten.get(url, (404, "", ""))


def _lauf(c, archiv=None, gemeldet=None, modell=None):
    gemeldet = [] if gemeldet is None else gemeldet
    return MA.lauf(env=ENV, kb_laden=dict, scan=scan_pass, imap=lambda k, pw: c,
                   modell=modell or Modell(), anbieten_fn=lambda v: True,
                   sicherheit_fn=lambda v: True, edit=lambda mid, t: True,
                   rueckblick_melden_fn=lambda k: True,
                   faden_holen=archiv or Archiv(),
                   faden_melden_fn=lambda v, s: gemeldet.append((v, s)) or True)


def _vorschlag(root, uid):
    d = json.loads((root / "data" / "mail_agent" / "vorschlaege.json").read_text())
    return next(v for v in d.values() if v.get("uid") == uid)


# ── 1. and 2.: the two cases criterion 4 asks for ──

def test_younger_answer_in_mailbox_no_draft_and_a_report_to_the_chat(root):
    c = FadenImap(uidnext=12, mails={10: roh(**FRAGE), 11: roh(**ANTWORT)})
    gemeldet = []
    modell = Modell()
    _lauf(c, gemeldet=gemeldet, modell=modell)
    v = _vorschlag(root, 10)
    print(f"\nFALL jüngere Antwort: status={v['status']} entwurf={v['entwurf']!r}")
    print(f"  Kopfzeile: {v['faden']['kopfzeile']}")
    print(f"  Hinweis: {v['hinweis']}")
    assert v["entwurf"] is None and v["status"] == "ueberholt"
    assert v["faden"]["juenger"] == 1
    assert v["faden"]["juengste_absender"] == "answerer@example.net"
    assert v["faden"]["juengste_datum"].startswith("2026-12-17T14:54")
    assert v["faden"]["juengste_ort"] == "info/INBOX UID 11"
    # The report to the chat names the place it was found, once, for this mail.
    assert [x[0]["uid"] for x in gemeldet] == [10]
    assert gemeldet[0][1]["juengste_ort"] == "info/INBOX UID 11"
    # Every search was read-only, and the mailbox was searched by thread id.
    assert all(b[2] is True for b in c.befehle if b[0] == "select")
    assert any(b[:5] == ("uid", "SEARCH", "None", "HEADER", "In-Reply-To") and "frage-1" in b[5]
               for b in c.befehle)


def test_report_text_carries_the_place_and_no_mail_content():
    v = {"id": "a" * 32, "empfaenger": "lars@moltrust.ch", "datum": FRAGE["datum"],
         "absender": "asker@example.org", "betreff": "[x](http://evil.example) Question"}
    faden = {"juengste_datum": "2026-12-17T14:54:00Z", "juengste_absender": "answerer@example.net",
             "juengste_ort": "info/INBOX UID 11", "archiv": "keine öffentliche Liste betroffen"}
    texte = []
    assert MA.faden_melden(v, faden, post=lambda t: texte.append(t) or True)
    t = texte[0]
    print(f"\nMELDUNG: {t}")
    assert t.startswith("Mail-Agent: Kein Entwurf, Faden überholt")
    assert "info/INBOX UID 11" in t and "answerer@example.net" in t and "2026-12-17T14:54" in t
    assert "http" not in t and "section 4" not in t


def test_no_younger_answer_draft_with_header_line(root):
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE)})
    gemeldet = []
    _lauf(c, gemeldet=gemeldet)
    v = _vorschlag(root, 10)
    print(f"\nFALL ohne jüngere Antwort: status={v['status']} scan_ok={v['scan_ok']}")
    print(f"  Kopfzeile: {v['faden']['kopfzeile']}")
    assert v["entwurf"] and v["status"] == "wartet" and v["scan_ok"] is True
    k = v["faden"]["kopfzeile"]
    assert "keine jüngere Nachricht im Faden" in k
    assert "17.12.2026 10:00Z von asker@example.org" in k
    assert "Archiv: keine öffentliche Liste betroffen" in k
    assert gemeldet == []
    # The header line stands above the draft in the Telegram message, and the
    # message keeps its four lines.
    text = MA.nachricht(v)
    assert MA.html.escape(k) + "<pre>" in text
    assert len(notify.handeln_zeilen(text)) <= 4


def test_answer_from_another_mailbox_in_the_store_counts(root):
    """The younger answer reached hello@, the question info@: the store sees both."""
    gespeichert = {"b" * 32: {"konto": "hello", "message_id": "<antwort-1@example.net>",
                              "in_reply_to": "<frage-1@example.org>", "references": "",
                              "absender": "answerer@example.net", "betreff": ANTWORT["betreff"],
                              "datum": ANTWORT["datum"]}}
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps(gespeichert))
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE)})
    _lauf(c)
    v = _vorschlag(root, 10)
    assert v["status"] == "ueberholt" and v["entwurf"] is None
    assert v["faden"]["juengste_ort"].startswith("Vorschlag bbbbbbbbbbbb (hello)")


def test_older_mail_and_other_thread_do_not_block(root):
    """Silence probe: an older mail in the thread and a younger mail in another
    thread with a different subject leave the draft in place."""
    alt = dict(ANTWORT, mid="<alt@example.net>", datum="Wed, 16 Dec 2026 09:00:00 +0000",
               in_reply_to="", refs="")
    fremd = dict(ANTWORT, mid="<fremd@example.net>", betreff="Invoice December", in_reply_to="",
                 refs="<other@example.net>")
    c = FadenImap(uidnext=11, mails={8: roh(**alt), 9: roh(**fremd), 10: roh(**FRAGE)})
    _lauf(c)
    v = _vorschlag(root, 10)
    assert v["entwurf"] and v["faden"]["juenger"] == 0


# ── 3. and 4.: the public archive ──

W3C = "https://lists.w3.org/Archives/Public/public-example/2026Dec/"


def _w3c_seite(isosent, name, mid, inreplyto=""):
    return (f'<!-- isosent="{isosent}" -->\n<!-- name="{name}" -->\n<!-- id="{mid}" -->\n'
            f'<!-- inreplyto="{inreplyto}" -->\n')


def _w3c_archiv():
    index = ('<a id="msg10" href="0010.html">Question on delegated grant scope</a>\n'
             '<a id="msg11" href="0011.html">Re: Question on delegated grant  scope</a>\n'
             '<a id="msg12" href="0012.html">Unrelated thread</a>\n')
    return Archiv({
        "https://www.w3.org/mid/frage-1@example.org": (301, "", W3C + "0010.html"),
        W3C + "thread.html": (200, index, ""),
        W3C + "0010.html": (200, _w3c_seite("20261217100000", "Asker Example", "frage-1@example.org"), ""),
        W3C + "0011.html": (200, _w3c_seite("20261217145400", "Answerer Example", "antwort-1@example.net",
                                            "frage-1@example.org"), ""),
    })


def test_younger_answer_only_in_the_w3c_archive_no_draft(root):
    """The copy to Lars carries the list in Cc and no List-Id: the list is read from Cc."""
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "public-example@w3.org"})})
    archiv = _w3c_archiv()
    gemeldet = []
    _lauf(c, archiv=archiv, gemeldet=gemeldet)
    v = _vorschlag(root, 10)
    print(f"\nFALL W3C-Archiv: status={v['status']} Kopfzeile: {v['faden']['kopfzeile']}")
    assert v["status"] == "ueberholt" and v["entwurf"] is None
    assert v["faden"]["juengste_ort"] == W3C + "0011.html"
    assert v["faden"]["archiv"] == W3C + "0010.html"
    assert all(u.startswith(("https://lists.w3.org/", "https://www.w3.org/mid/")) for u in archiv.urls)
    assert W3C + "0012.html" not in archiv.urls
    assert len(gemeldet) == 1


def test_w3c_archive_without_younger_answer_draft_names_the_archive_link(root):
    archiv = _w3c_archiv()
    del archiv.seiten[W3C + "0011.html"]
    archiv.seiten[W3C + "thread.html"] = (200, '<a id="msg10" href="0010.html">Question on delegated '
                                               'grant scope</a>', "")
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "public-example@w3.org"})})
    _lauf(c, archiv=archiv)
    v = _vorschlag(root, 10)
    assert v["entwurf"] and "Archiv: " + W3C + "0010.html" in v["faden"]["kopfzeile"]


def _fadenliste(*pfade):
    """The thread list a message page of mailarchive.ietf.org carries (shape of 20.12.2026)."""
    return ('<div id="message-thread">\n<ul class="thread-snippet">\n'
            + "".join(f'    <li class="depth-1"><a href="{p}">[Example] Re: …</a>&nbsp;&nbsp;x</li>\n' for p in pfade)
            + "</ul>\n</div>\n")


def test_younger_answer_only_in_the_ietf_archive_no_draft(root):
    pfad = f"/arch/msg/example/{MA.ietf_hash('<frage-1@example.org>', 'example')}/"
    start = "https://mailarchive.ietf.org" + pfad
    weiter = "https://mailarchive.ietf.org/arch/msg/example/NEXT/"
    liste = _fadenliste(pfad, "/arch/msg/example/NEXT/")
    archiv = Archiv({
        start: (200, '<a class="nav-link next-in-thread" href="/arch/msg/example/NEXT/">' + liste, ""),
        weiter: (200, liste + '<span id="msg-from" class="pipe">answerer@example.net</span>\n'
                      '        Date: Thu, 17 Dec 2026 15:54:00 +0100<br />\n'
                      '        Message-Id: &lt;antwort-1@example.net&gt;<br />\n', ""),
    })
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "example@ietf.org"})})
    _lauf(c, archiv=archiv)
    v = _vorschlag(root, 10)
    print(f"\nFALL IETF-Archiv: status={v['status']} Kopfzeile: {v['faden']['kopfzeile']}")
    assert v["status"] == "ueberholt" and v["faden"]["juengste_ort"] == weiter
    assert v["faden"]["juengste_absender"] == "answerer@example.net"


def test_ietf_hash_matches_the_live_archive():
    # Measured 18.12.2026 on mailarchive.ietf.org (agentproto, public archive).
    assert MA.ietf_hash("<C8B1BE0E-B419-4A74-81FC-686253FF4717@icloud.com>", "agentproto") == \
        "OiPxnt1xKzXvRK2543FFQWLmb-s"


# ── Archive link (ops MAILAGENT-ARCHIVLINK-1220, 20.12.2026) ──
#
# A thread walk on mailarchive.ietf.org failed on one page. The report named
# ".../arch/msg/agentproto/2RslBPwbYAzEWnYH2hr": the error text was cut at 80
# characters, after 19 of the 27 hash characters and before the status. The
# cut address answers 404, the full one 200; the archive answers 429 after
# about fifty pages a minute. The draft stayed back (right), the report could
# not be followed (wrong), and no link to the thread was shown at all.

H27 = "AbCdEfGhIjKlMnOpQrStUvWxYz0"          # 27 characters, like a real archive hash
IETF = "https://mailarchive.ietf.org"


START_PFAD = f"/arch/msg/example/{MA.ietf_hash('<frage-1@example.org>', 'example')}/"
FADEN = _fadenliste(START_PFAD, f"/arch/msg/example/{H27}/")


def _ietf_archiv(seite2_status=200, uebersicht_status=200):
    start = IETF + START_PFAD
    weiter = f"{IETF}/arch/msg/example/{H27}/"
    return start, weiter, Archiv({
        start: (200, f'<a class="nav-link next-in-thread" href="/arch/msg/example/{H27}/">' + FADEN, ""),
        weiter: (seite2_status, FADEN if seite2_status == 200 else "", ""),
        f"{IETF}/arch/browse/example/": (uebersicht_status, "<html>thread overview</html>", ""),
    })


def test_failed_archive_page_is_named_in_full_with_its_status_and_falls_back_to_the_overview(root):
    start, weiter, archiv = _ietf_archiv(seite2_status=429)
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "example@ietf.org"})})
    modell = Modell()
    _lauf(c, archiv=archiv, modell=modell)
    v = _vorschlag(root, 10)
    f = v["faden"]
    print(f"\nERZWUNGENE FEHLERPROBE: fehler={f['fehler']}")
    print(f"  archiv={f['archiv']} archiv_status={f['archiv_status']}")
    print(f"  Hinweis: {v['hinweis']}")
    # The checked address in full, and its status.
    assert f["fehler"] == [f"Archiv example: FadenFehler: IETF-Archiv HTTP 429: {weiter}"]
    assert weiter in v["hinweis"] and "HTTP 429" in v["hinweis"]
    # The fallback: the list's thread overview, fetched, 200.
    assert f["archiv_url"] == f"{IETF}/arch/browse/example/" and f["archiv_status"] == 200
    assert f["archiv"].startswith(f"{IETF}/arch/browse/example/ (Fadenübersicht")
    assert "Archiv: https://mailarchive.ietf.org/arch/browse/example/" in v["hinweis"]
    # Still not a completed check: no draft.
    assert f["geprueft"] is False and v["entwurf"] is None
    assert not any(a.startswith("You draft") for a in modell.aufrufe)


def test_complete_walk_shows_the_mails_own_page_with_status_200(root):
    start, weiter, archiv = _ietf_archiv()
    archiv.seiten[weiter] = (200, FADEN + '<span id="msg-from" class="pipe">old@example.net</span>\n'
                                  '        Date: Wed, 16 Dec 2026 09:00:00 +0000<br />\n'
                                  '        Message-Id: &lt;old@example.net&gt;<br />\n', "")
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "example@ietf.org"})})
    _lauf(c, archiv=archiv)
    v = _vorschlag(root, 10)
    f = v["faden"]
    print(f"\nFUNDSTELLE: {f['archiv_url']} HTTP {f['archiv_status']}")
    assert f["archiv_url"] == start and f["archiv_status"] == 200 and f["fehler"] == []
    assert f["geprueft"] is True and v["entwurf"]
    # The page was fetched once, by the walk, not a second time for the status.
    assert archiv.urls.count(start) == 1


def test_walk_stops_where_next_in_thread_leaves_the_thread(root):
    """next-in-thread on mailarchive.ietf.org runs on into the next thread of
    the list. On 20.12.2026 the walk from the mail's page went 80 pages deep and
    failed on a page of a thread from 01.11.2026. The walk stops at the thread
    list and never fetches the foreign page."""
    start, weiter, archiv = _ietf_archiv()
    fremd = f"/arch/msg/example/{'F' * 27}/"
    archiv.seiten[weiter] = (200, f'<a class="nav-link next-in-thread" href="{fremd}">' + FADEN
                             + '<span id="msg-from" class="pipe">old@example.net</span>\n'
                               '        Date: Wed, 16 Dec 2026 09:00:00 +0000<br />\n', "")
    archiv.seiten[IETF + fremd] = (429, "", "")
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "example@ietf.org"})})
    _lauf(c, archiv=archiv)
    f = _vorschlag(root, 10)["faden"]
    assert IETF + fremd not in archiv.urls
    assert f["fehler"] == [] and f["geprueft"] is True and f["archiv_url"] == start


def test_page_without_thread_list_is_an_error_not_an_empty_thread(root):
    start, weiter, archiv = _ietf_archiv()
    archiv.seiten[start] = (200, f'<a class="nav-link next-in-thread" href="/arch/msg/example/{H27}/">', "")
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "example@ietf.org"})})
    _lauf(c, archiv=archiv)
    v = _vorschlag(root, 10)
    assert v["entwurf"] is None
    assert v["faden"]["fehler"] == [f"Archiv example: FadenFehler: IETF-Archiv: Fadenliste fehlt: {start}"]


def test_overview_unreachable_too_is_an_error_with_url_and_status(root):
    start, weiter, archiv = _ietf_archiv(seite2_status=429, uebersicht_status=429)
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "example@ietf.org"})})
    _lauf(c, archiv=archiv)
    f = _vorschlag(root, 10)["faden"]
    assert f["archiv_status"] == 429
    assert f"Archivfundstelle HTTP 429: {IETF}/arch/browse/example/" in f["fehler"]


def test_http_fetch_waits_out_one_429_and_reports_the_second(monkeypatch):
    import httpx

    class Antwort:
        def __init__(self, st, ra=""):
            self.status_code, self.text, self.headers = st, "", {"retry-after": ra} if ra else {}

    folge = [Antwort(429, "7"), Antwort(200)]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: folge.pop(0))
    geschlafen = []
    uhr = iter(range(1000, 2000, 100)).__next__
    st, _, _ = MA._http_holen(f"{IETF}/arch/msg/example/{H27}/", schlafen=geschlafen.append, uhr=uhr)
    assert st == 200 and geschlafen == [7.0]
    folge[:] = [Antwort(429, "999"), Antwort(429)]
    geschlafen.clear()
    st, _, _ = MA._http_holen(f"{IETF}/arch/msg/example/{H27}/", schlafen=geschlafen.append, uhr=uhr)
    assert st == 429 and geschlafen == [float(MA.ARCHIV_RETRY_MAX_S)]   # capped, then returned


def test_requests_to_the_archive_are_paced(monkeypatch):
    import httpx

    class Antwort:
        status_code, text, headers = 200, "", {}

    monkeypatch.setattr(httpx, "get", lambda *a, **k: Antwort())
    monkeypatch.setattr(MA, "_letzter_abruf", [100.0])
    geschlafen = []
    MA._http_holen(f"{IETF}/arch/browse/example/", schlafen=geschlafen.append, uhr=lambda: 100.5)
    assert geschlafen == [pytest.approx(MA.ARCHIV_PAUSE_S - 0.5)]


# ── Invariant c-mail-archivlink-antwortet ──

def test_invariant_reports_an_archive_link_that_did_not_answer_200_and_stays_quiet_otherwise(root, monkeypatch):
    monkeypatch.setattr(MA, "ARCHIVLINK_AB", "2026-12-20T00:00:00+00:00")
    p = root / "data" / "mail_agent" / "vorschlaege.json"
    gut = {"archiv": f"{IETF}/arch/msg/example/{H27}/", "archiv_url": f"{IETF}/arch/msg/example/{H27}/",
           "archiv_status": 200}
    p.write_text(json.dumps({
        "a" * 32: {"erstellt_at": "2026-12-21T08:00:00+00:00", "faden": gut},
        "b" * 32: {"erstellt_at": "2026-12-21T08:00:00+00:00",
                   "faden": {"archiv": "keine öffentliche Liste betroffen"}},
        # 20.12.2026 15:30Z shape, before the rule: not read.
        "c" * 32: {"erstellt_at": "2026-12-19T15:30:00+00:00",
                   "faden": {"archiv": f"{IETF}/arch/msg/agentproto/2RslBPwbYAzEWnYH2hr"}},
    }))
    assert MA.pruefe_archivlink() == []
    d = json.loads(p.read_text())
    d["d" * 32] = {"erstellt_at": "2026-12-21T09:00:00+00:00",
                   "faden": dict(gut, archiv_url=f"{IETF}/arch/msg/example/{H27[:19]}", archiv_status=404)}
    d["e" * 32] = {"erstellt_at": "2026-12-21T09:00:00+00:00",
                   "faden": {"archiv": f"{IETF}/arch/browse/example/ (Fadenübersicht)"}}
    d["f" * 32] = {"erstellt_at": "2026-12-21T09:00:00+00:00", "faden": dict(gut, archiv_status=None)}
    p.write_text(json.dumps(d))
    befunde = MA.pruefe_archivlink()
    print("\nINVARIANTE:", *befunde, sep="\n  ")
    assert len(befunde) == 3
    assert "dddddddddddd" in befunde[0] and "HTTP 404" in befunde[0] and H27[:19] in befunde[0]
    assert "eeeeeeeeeeee" in befunde[1] and "ohne geprüften Status" in befunde[1]
    assert "ffffffffffff" in befunde[2] and "HTTP None" in befunde[2]
    assert MA.main(["--pruefe-archivlink"]) == 1


# ── 5.: a check that cannot run blocks ──

def test_archive_unreadable_no_draft(root):
    c = FadenImap(uidnext=11, mails={10: roh(**FRAGE, kopf={"Cc": "public-example@w3.org"})})
    modell = Modell()
    _lauf(c, archiv=Archiv(fehler=503), modell=modell)
    v = _vorschlag(root, 10)
    assert v["entwurf"] is None and v["status"] == "wartet"
    assert "Fadenabgleich nicht vollständig" in v["hinweis"] and "HTTP 503" in v["hinweis"]
    assert not any(a.startswith("You draft") for a in modell.aufrufe)


def test_without_an_open_mailbox_no_draft(root):
    m = MA.zerlegen(roh(**FRAGE), MA.KONTEN[0], "INBOX", 10)
    v = MA.verarbeiten(m, modell=Modell(), kb={}, vor=[], scan=scan_pass)
    assert v["entwurf"] is None and "Postfach nicht offen" in v["hinweis"]


def test_archive_host_outside_the_positive_list_is_refused():
    with pytest.raises(MA.FadenFehler):
        MA._archiv_url("https://evil.example/Archives/Public/x/")
    with pytest.raises(MA.FadenFehler):
        MA._archiv_url("http://lists.w3.org/Archives/Public/x/")


# ── 6.: the rule in voice_gate ──

def test_voice_gate_rule_refuses_missing_incomplete_and_younger():
    gut = {"geprueft": True, "juenger": 0, "kopfzeile": "Fadenabgleich …",
           "juengste_datum": "2026-12-17T10:00:00Z", "juengste_absender": "asker@example.org",
           "archiv": "keine öffentliche Liste betroffen"}
    assert voice_gate.faden_pruefen(gut) == ("pass", "")
    assert voice_gate.faden_pruefen(None)[0] == "fail"
    assert voice_gate.faden_pruefen(dict(gut, geprueft=False, fehler=["Archiv x"]))[0] == "fail"
    assert voice_gate.faden_pruefen(dict(gut, juenger=1))[0] == "fail"
    assert voice_gate.faden_pruefen(dict(gut, archiv=""))[0] == "fail"


def test_pflichtscan_blocks_a_draft_without_thread_record():
    ok, zeile = MA.pflichtscan("Text", scan=scan_pass)
    assert not ok and "g_faden" in zeile
    gut = {"geprueft": True, "juenger": 0, "kopfzeile": "k", "juengste_datum": "d",
           "juengste_absender": "a", "archiv": "x"}
    ok, zeile = MA.pflichtscan("Text", scan=scan_pass, faden=gut,
                               entwurf="Hi Anna,\n\nText\n\nBest regards,\nLars Kroehl\nMolTrust",
                               ziel=["anna@example.org"], empfaenger="lars@moltrust.ch",
                               eingang="Lars, can we talk about the draft?")
    assert ok and "g_faden" not in zeile


# ── Ändern: a new version is a new formulation ──

def test_new_version_rechecks_the_thread_and_stops_when_overtaken(root):
    vid = "c" * 32
    (root / "data" / "mail_agent" / "vorschlaege.json").write_text(json.dumps({vid: {
        "konto": "info", "uid": 10, "message_id": "<frage-1@example.org>", "status": "offen",
        "prioritaet": "heute", "kategorie": "Kunde/Anfrage", "begruendung": "b", "kurzfassung": "k",
        "sprache": "en", "quelle": "modell", "entwurf": "Hi,\n\nold", "absender": "asker@example.org",
        "betreff": FRAGE["betreff"], "datum": FRAGE["datum"], "empfaenger": "lars@moltrust.ch"}}))
    c = FadenImap(uidnext=12, mails={10: roh(**FRAGE), 11: roh(**ANTWORT)})
    gemeldet = []
    neu = MA.neue_fassung(vid, "kürzer", env=ENV, modell=Modell(), scan=scan_pass,
                          imap=lambda k, pw: c, anbieten_fn=lambda v: True, faden_holen=Archiv(),
                          faden_melden_fn=lambda v, s: gemeldet.append(s) or True)
    d = json.loads((root / "data" / "mail_agent" / "vorschlaege.json").read_text())
    assert neu is None and d[vid]["status"] == "ueberholt"
    assert gemeldet and gemeldet[0]["juengste_ort"] == "info/INBOX UID 11"


def test_subject_core_strips_prefixes_and_list_tags():
    assert MA.betreff_kern("Re: [Agentproto] AW: Fwd:  Question  on X") == "question on x"
    assert MA.betreff_kern("Question on X") != MA.betreff_kern("Question on Y")


# ── Invariant c-mail-entwurf-nach-fadenabgleich ──

def test_invariant_finds_a_draft_without_thread_record_and_stays_quiet_otherwise(root):
    p = root / "data" / "mail_agent" / "vorschlaege.json"
    gut = {"geprueft": True, "juenger": 0, "kopfzeile": "k", "juengste_datum": "d",
           "juengste_absender": "a", "archiv": "x"}
    p.write_text(json.dumps({
        "a" * 32: {"erstellt_at": "2026-12-19T08:00:00+00:00", "entwurf": "Hi", "faden": gut},
        "b" * 32: {"erstellt_at": "2026-12-17T08:00:00+00:00", "entwurf": "Hi"},   # before the rule
        "c" * 32: {"erstellt_at": "2026-12-19T09:00:00+00:00", "status": "ueberholt",
                   "faden_gemeldet": True}}))
    assert MA.pruefe_faden() == []
    d = json.loads(p.read_text())
    d["d" * 32] = {"erstellt_at": "2026-12-19T10:00:00+00:00", "entwurf": "Hi"}
    d["e" * 32] = {"erstellt_at": "2026-12-19T10:00:00+00:00", "status": "ueberholt"}
    p.write_text(json.dumps(d))
    befunde = MA.pruefe_faden()
    assert len(befunde) == 2 and "dddddddddddd" in befunde[0] and "eeeeeeeeeeee" in befunde[1]
