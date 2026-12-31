"""ListWatch: a list message that concerns us reaches Telegram (ops MELD-LIST).

Since NOTIFY-4 (07.11.2026) the ListWatch report is filed, not sent. A message
is upgraded on facts read from the message itself: it answers one of Lars' own
posts, or it names moltrust, AAE or draft-kroehl outside the quoted text. The
upgraded message goes out as a HANDELN message and stays in the filed report.
The log line says whether the report was sent, filed or not delivered.
"""
import functools
import importlib
import json
import os
import sys
from datetime import datetime, timezone

import pytest

pytest.importorskip("requests")

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(_REPO, "scripts"))

from app import meldungsarten as ma  # noqa: E402

LARS_ID = "CAFJihoo-lars-1@mail.gmail.com"
# The run date is frozen: month_keys() would otherwise follow the wall clock,
# and on 01.12.2026 the old month Nov started to serve the index too (CI-ROT-1201).
NOW = datetime(2026, 11, 15, 8, 0, tzinfo=timezone.utc)
W3C_IDX = "https://lists.w3.org/Archives/Public/public-agentprotocol/"


@pytest.fixture
def lw(tmp_path, monkeypatch):
    # The module parses argv and opens its log under ~/moltstack at import.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["w3c_listwatch"])
    sys.modules.pop("w3c_listwatch", None)
    mod = importlib.import_module("w3c_listwatch")
    monkeypatch.setattr(mod, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(mod, "LISTS", [("public-agentprotocol", "w3c"), ("audit", "ietf")])
    monkeypatch.setattr(mod, "load_secrets_into_env", lambda: None)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod, "month_keys", functools.partial(mod.month_keys, now=NOW))
    # The reader has its own tests (tests/test_listen_leser.py).
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path / "root"))
    monkeypatch.setattr(mod, "house_rules", lambda: "")
    monkeypatch.setattr(mod, "thread_radar", lambda *a: 0)       # tests/test_faden_radar.py
    monkeypatch.setattr(mod.listen_leser, "lauf", lambda *a, **k: {
        "neu": 0, "gelesen": 0, "offen": 0, "usd": 0.0, "gesendet": None, "bericht": "Leser"})
    yield mod
    sys.modules.pop("w3c_listwatch", None)


def _w3c_page(msgid, irt="", body="Plain text."):
    return (f'<!-- id="{msgid}" -->\n<!-- inreplyto="{irt}" -->\n'
            f"<pre id=\"body\">{body}</pre>")


def _ietf_page(msgid, irt="", body="Plain text."):
    head = f"Message-Id: &lt;{msgid}&gt;\n"
    if irt:
        head += f"In-Reply-To: &lt;{irt}&gt;\n"
    return f"<div>{head}Subject: x</div><pre>{body}</pre>"


def _w3c_index(*entries):
    return "".join(f'<li><a id="msg{n}" href="{n}.html">{s}</a> '
                   f'<span class="messages-list-author">{a}</span>'
                   for n, s, a in entries)


def _archive(index_now, pages):
    """fetch() over one W3C list; the IETF list and the old month are empty."""
    def fetch(url):
        if "mailarchive.ietf.org" in url:
            return 200, ""
        if url.startswith(W3C_IDX) and url.endswith("/"):
            return (200, index_now) if url.endswith(f"{NOW.year}{NOW:%b}/") else (404, "")
        name = url.rsplit("/", 1)[-1]
        return (200, pages[name]) if name in pages else (404, "")
    return fetch


# --- the ids, read from both archives -----------------------------------------

def test_message_ids_from_a_w3c_page(lw):
    assert lw.message_ids(_w3c_page("a@x", "b@y"), "w3c") == ("a@x", ["b@y"])
    assert lw.message_ids(_w3c_page("a@x"), "w3c") == ("a@x", [])


def test_message_ids_from_an_ietf_page_as_the_archive_prints_it(lw):
    # The live archive indents each header line inside <p> and ends it with <br />.
    page = ('<p>\n      \n        Message-Id: &lt;FDA4@moltrust.ch&gt;<br />\n      \n'
            '        In-Reply-To: &lt;CAFJ-1@mail.gmail.com&gt;<br />\n</p>'
            '<div class="msg-payload"><pre class="wordwrap">Hi</pre></div>')
    assert lw.message_ids(page, "ietf") == ("FDA4@moltrust.ch", ["CAFJ-1@mail.gmail.com"])


def test_message_ids_from_an_ietf_page(lw):
    assert lw.message_ids(_ietf_page("a@x", "b@y"), "ietf") == ("a@x", ["b@y"])
    assert lw.message_ids(_ietf_page("a@x"), "ietf") == ("a@x", [])


# --- the rule ------------------------------------------------------------------

def test_a_reply_to_lars_is_upgraded(lw):
    assert lw.upgrade_reasons("Dana Reviewer", "Re: scope", "I agree.",
                              [LARS_ID], {LARS_ID}) == ["antwortet auf Lars"]


@pytest.mark.parametrize("text, term", [
    ("We compared it with MolTrust.", "moltrust"),
    ("The AAE envelope binds the action.", "aae"),
    ("See draft-kroehl-agentic-trust-aae-02.", "draft-kroehl"),
])
def test_a_message_that_names_us_is_upgraded(lw, text, term):
    why = lw.upgrade_reasons("Gil Implementer", "Implementation input", text, [], set())
    assert why and term in why[0]


def test_an_ordinary_message_is_not_upgraded(lw):
    # Schweigeprobe: a reply to someone else, on a word that contains the
    # letters but is not the name ("aaes", "moltrusty" do not count), and
    # Lars only on Cc.
    assert lw.upgrade_reasons("Hal Other", "Re: Scope Focus on post-hoc auditing?",
                              "The aaes of moltrusty are out of scope.",
                              ["someone-else@x"], {LARS_ID}) == []


def test_an_address_in_a_cc_line_is_not_a_mention(lw):
    body = 'Cc: "Lars Kersten Kroehl"<lars@moltrust.ch>, "Abe Poster"<a@x.org>\nNew release.'
    assert lw.upgrade_reasons("Abe Poster", "Update", body, [], set()) == []
    assert lw.upgrade_reasons("Abe Poster", "Update", "See https://moltrust.ch/x", [], set())


def test_lars_own_post_is_never_upgraded(lw):
    assert lw.upgrade_reasons("Lars Kersten Kroehl", "Re: scope", "AAE does this.",
                              [LARS_ID], {LARS_ID}) == []


def test_a_mention_in_the_quoted_text_does_not_count(lw):
    body = lw.parse_body("<pre>Thanks.\n&gt; Lars wrote: see the AAE draft\n</pre>")
    assert lw.upgrade_reasons("Rae Quoter", "Re: x", body, [], set()) == []


def test_the_upgrade_kind_is_handeln_and_reaches_telegram():
    ein = ma.einordnen("listwatch-treffer", "Lars muss: entscheiden, ob er antwortet.")
    assert (ein.klasse, ein.zustellung) == (ma.HANDELN, ma.SOFORT)
    # the report itself stays filed; its class is not part of this job
    # (since ops MELD-BERICHT, 12.11.2026, under pipeline-bericht)
    assert ma.einordnen("pipeline-bericht", "W3C ListWatch").klasse == ma.ABLAGE


# --- a whole run -----------------------------------------------------------------

def _run(lw, monkeypatch, index_now, pages, state=None, send=None):
    if state is not None:
        lw.STATE_FILE.write_text(json.dumps(state))
    monkeypatch.setattr(lw, "fetch", _archive(index_now, pages))
    calls = []

    def fake_send(text, **kw):
        calls.append((kw.get("art"), text))
        return send(kw.get("art")) if send else _filed_or_sent(lw, kw.get("art"))
    monkeypatch.setattr(lw.notify, "send_telegram", fake_send)
    rc = lw.main()
    return rc, calls


def _filed_or_sent(lw, art):
    lw.notify._LETZTER_GRUND = "ablage" if art == "pipeline-bericht" else ""
    return True


def test_a_reply_to_lars_is_sent_and_filed(lw, monkeypatch, caplog):
    # Lars' post 0001 is from an earlier run; 0002 answers it.
    idx = _w3c_index(("0001", "Use cases", "Lars Kersten Kroehl"),
                     ("0002", "Re: Use cases", "Toni Usecase"))
    pages = {"0001.html": _w3c_page(LARS_ID), "0002.html": _w3c_page("t@x", LARS_ID)}
    mon = lw.month_keys("w3c")[1]
    state = {"lists": {"public-agentprotocol": {mon: ["0001"]}}}
    rc, calls = _run(lw, monkeypatch, idx, pages, state)
    assert rc == 0
    assert [a for a, _ in calls] == ["listwatch-treffer", "pipeline-bericht", "pipeline-bericht"]
    upgrade, report = calls[0][1], calls[1][1]
    assert upgrade.startswith("Lars muss: entscheiden")
    assert "Toni Usecase (antwortet auf Lars)" in upgrade
    assert ">> HOCHGESTUFT: antwortet auf Lars" in report
    assert "upgrade sent (1 message(s))" in caplog.text
    assert "report filed, not sent (1 new, 0 not fetched)" in caplog.text
    saved = json.loads(lw.STATE_FILE.read_text())
    assert LARS_ID in saved["lars_msgids"]


def test_lars_post_and_its_reply_in_the_same_run(lw, monkeypatch):
    idx = _w3c_index(("0001", "Use cases", "Lars Kersten Kroehl"),
                     ("0002", "Re: Use cases", "Toni Usecase"))
    pages = {"0001.html": _w3c_page(LARS_ID), "0002.html": _w3c_page("t@x", LARS_ID)}
    rc, calls = _run(lw, monkeypatch, idx, pages, {"lists": {}})
    assert [a for a, _ in calls] == ["listwatch-treffer", "pipeline-bericht", "pipeline-bericht"]
    assert "Lars Kersten Kroehl" not in calls[0][1]


def test_nothing_that_concerns_us_files_only(lw, monkeypatch, caplog):
    idx = _w3c_index(("0003", "NTI Ecosystem Update", "Abe Poster"))
    pages = {"0003.html": _w3c_page("n@x", "other@x", "Federation audits.")}
    rc, calls = _run(lw, monkeypatch, idx, pages, {"lists": {}})
    assert rc == 0
    assert [a for a, _ in calls] == ["pipeline-bericht", "pipeline-bericht"]
    assert "HOCHGESTUFT" not in calls[0][1]
    assert "report filed, not sent" in caplog.text
    assert "report sent" not in caplog.text


def test_a_real_send_failure_reads_apart_from_a_filing(lw, monkeypatch, caplog):
    idx = _w3c_index(("0002", "Re: Use cases", "Toni Usecase"))
    pages = {"0002.html": _w3c_page("t@x", LARS_ID)}
    state = {"lists": {}, "lars_msgids": [LARS_ID]}

    def send(art):
        if art == "listwatch-treffer":
            lw.notify._LETZTER_GRUND = "kein token/chat"
            return False
        lw.notify._LETZTER_GRUND = "ablage"
        return True
    rc, calls = _run(lw, monkeypatch, idx, pages, state, send=send)
    assert rc == 1
    assert "upgrade not delivered: kein token/chat" in caplog.text
    assert "report filed, not sent" in caplog.text
    assert "state not advanced" in caplog.text
    assert "0002" not in json.dumps(json.loads(lw.STATE_FILE.read_text())["lists"])


def test_a_report_that_was_sent_says_sent(lw, monkeypatch, caplog):
    idx = _w3c_index(("0003", "Update", "Abe Poster"))
    pages = {"0003.html": _w3c_page("n@x")}

    def send(art):
        lw.notify._LETZTER_GRUND = ""
        return True
    _run(lw, monkeypatch, idx, pages, {"lists": {}}, send=send)
    assert "report sent (1 new, 0 not fetched)" in caplog.text


def test_the_skip_guard_counts_a_filed_report_as_a_closing_line():
    import listwatch_skip_check as G
    from datetime import datetime, timezone
    lines = ["[2026-11-08T11:00:01Z] INFO: W3C LISTWATCH — 7 list(s)\n",
             "[2026-11-08T11:00:02Z] WARNING: audit 2026-11: HTTP 429, skipping this month\n",
             "[2026-11-08T11:00:04Z] INFO: report filed, not sent (0 new, 1 not fetched)\n"]
    now = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
    assert G.silent_skips(lines, now, 48) == (0, 1)


# --- the hand-over to the reader (ops LISTEN-INHALT-1228; before: Weg 2) -----------

def test_a_long_list_is_cut_and_says_where_the_rest_is():
    from app import entscheidungen as E
    liste = [{"zeile": f"[audit] Poster {i}: Subject {i}", "hoch": i == 30} for i in range(31)]
    assert E.leseliste_vormerken("listwatch-leseliste", "W3C/IETF-Listen", liste)
    text = E.buendel_text(E.zusammenfassen(E.lesen()), __import__("datetime").date(2026, 11, 9))
    lines = text.splitlines()
    assert lines[2].startswith("   ↑ [audit] Poster 30")
    assert len(lines) == 2 + E.LISTE_MAX + 1
    assert lines[-1] == "   … und 6 weitere, alle in der Ablage (Volltexte)."


def test_a_reader_store_that_cannot_be_written_holds_the_state(lw, monkeypatch, caplog):
    def kaputt(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(lw.listen_leser, "oeffnen", kaputt)
    idx = _w3c_index(("0003", "Update", "Abe Poster"))
    rc, _ = _run(lw, monkeypatch, idx, {"0003.html": _w3c_page("n@x")}, {"lists": {}})
    assert rc == 1
    assert "reader store not writable" in caplog.text
    assert "0003" not in json.dumps(json.loads(lw.STATE_FILE.read_text())["lists"])


def test_a_reader_that_fails_does_not_hold_the_state(lw, monkeypatch, caplog):
    def kaputt(*a, **k):
        raise RuntimeError("model")
    monkeypatch.setattr(lw.listen_leser, "lauf", kaputt)
    idx = _w3c_index(("0003", "Update", "Abe Poster"))
    rc, calls = _run(lw, monkeypatch, idx, {"0003.html": _w3c_page("n@x")}, {"lists": {}})
    assert rc == 1
    assert "nicht gelesen und bleiben offen" in calls[-1][1]
    assert "0003" in json.dumps(json.loads(lw.STATE_FILE.read_text())["lists"])
