""""an Chat" under a mail draft: answered at once, outcome in the same message (ops BOT-ANCHAT-1220).

Lars, 20.12.2026 21:18 MEZ: the button pulsed, then nothing happened. The
press is in telegram_inbox at 20:19:33Z; the webhook did not answer it
because acknowledge_callback had no label for the verb "chat", and the
outcome came 31 seconds later as a separate reply. These tests pin the
answer in the webhook for every button, the outcome written into the pressed
message (success, and a forced failure with reason and a way without tools),
and the check c-telegram-knopf-beantwortet with a finding and a quiet case.
Nothing here reaches a network.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest

from agents import mail_agent as MA
from app import notify, telegram_inbox
from tests.test_mail_agent import LARS, Modell, faden_ruhig, mail, scan_pass


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path))
    monkeypatch.setenv(telegram_inbox.CALLBACK_LOG_ENV, str(tmp_path / "callbacks.jsonl"))
    monkeypatch.setattr(notify, "chat_id_for", lambda ch: str(LARS))
    monkeypatch.setattr(MA, "MELDER", {})
    monkeypatch.delenv(MA.MAIL_TOKEN_VAR, raising=False)
    monkeypatch.setattr(MA, "fadenabgleich", faden_ruhig)
    (tmp_path / "data" / "mail_agent").mkdir(parents=True, exist_ok=True)
    MA.chat_eingang.abholung_vermerken()        # the Mac fetches the files for the chat
    return tmp_path


class Antwort:
    status_code = 200


@pytest.fixture
def posted(monkeypatch):
    calls = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    import requests
    monkeypatch.setattr(requests, "post",
                        lambda url, data=None, timeout=None: calls.append((url, data)) or Antwort())
    return calls


def _press(data, update_id=956476813):
    return {"update_id": update_id, "callback_query": {
        "id": "c", "data": data, "from": {"id": LARS, "is_bot": False},
        "message": {"chat": {"id": LARS}, "message_id": 8223}}}


# ── The webhook answers every press ──

def test_an_chat_press_is_answered_in_the_webhook(posted, root):
    """The incident of 20.12.2026: no answerCallbackQuery for ma|chat."""
    assert telegram_inbox.acknowledge_callback(_press("ma|chat|b56a952bcc7944c8")) is True
    methods = [u.rsplit("/", 1)[1] for u, _ in posted]
    assert methods[0] == "answerCallbackQuery"
    assert posted[0][1]["text"] == telegram_inbox.MAIL_CHAT_LABEL
    # The keyboard says the handover is running, so a second press is not offered.
    assert methods[1] == "editMessageReplyMarkup"
    knopf = json.loads(posted[1][1]["reply_markup"])["inline_keyboard"][0][0]["text"]
    assert knopf == telegram_inbox.MAIL_CHAT_LABEL
    zeile = json.loads((root / "callbacks.jsonl").read_text().splitlines()[-1])
    assert zeile["update_id"] == 956476813 and zeile["answered"] is True and zeile["verb"] == "chat"


@pytest.mark.parametrize("data", ["ma|neuesverb|x", "li|post|1", "mb|drop|2", "rr|noop|0", "xx"])
def test_a_button_without_label_is_still_answered(posted, data):
    """The class: a verb added to a keyboard and forgotten here must not spin."""
    assert telegram_inbox.acknowledge_callback(_press(data)) is True
    assert [u.rsplit("/", 1)[1] for u, _ in posted] == ["answerCallbackQuery"]


def test_every_mail_verb_has_a_label():
    for verb in MA.VERBEN:
        assert telegram_inbox.callback_label(f"{MA.PREFIX}{verb}|x"), verb


def test_callback_log_is_where_the_service_may_write(monkeypatch):
    """moltstack.service: ProtectHome=read-only, ReadWritePaths=<checkout>/logs.

    Until 21.12.2026 the log sat in ~/selftest. The webhook could not write it
    ("callback log not written: OSError" on every press of 20.12.2026 from
    22:29:20Z on), and c-telegram-knopf-beantwortet had no answers to compare.
    """
    import pathlib
    monkeypatch.delenv(telegram_inbox.CALLBACK_LOG_ENV, raising=False)
    monkeypatch.delenv("MOLTRUST_NOTIFY_STATE_DIR", raising=False)
    checkout = pathlib.Path(telegram_inbox.__file__).resolve().parents[1]
    pfad = pathlib.Path(telegram_inbox.callback_log_path())
    assert pfad.parent == checkout / "logs"
    assert not pfad.name.endswith(".log")          # logrotate takes logs/*.log only


def test_a_missing_token_is_logged_as_unanswered(monkeypatch, root):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert telegram_inbox.acknowledge_callback(_press("ma|chat|x")) is False
    zeile = json.loads((root / "callbacks.jsonl").read_text().splitlines()[-1])
    assert zeile["answered"] is False


# ── The outcome goes into the pressed message ──

def _angeboten(kategorie="Partner"):
    v = MA.verarbeiten(mail(), modell=Modell(kategorie=kategorie), kb={}, vor=[], scan=scan_pass)
    assert MA.anbieten(v["id"], send=lambda t, **k: 8223)
    return v


def _cq(vid):
    return {"id": "cb1", "from": {"id": LARS, "is_bot": False},
            "message": {"message_id": 8223, "chat": {"id": LARS}, "text": "alt"},
            "data": f"ma|chat|{vid}"}


def test_success_is_written_into_the_message(monkeypatch):
    v = _angeboten()
    monkeypatch.setattr(MA, "kommentar", lambda text, gh: "https://github.com/x/31#issuecomment-1")
    edits, antworten = [], []
    r = MA.handle(_cq(v["id"]), f"ma|chat|{v['id']}", send=lambda t, **k: antworten.append(t) or 1,
                  edit_fn=lambda c, m, t, reply_markup=None: edits.append((c, m, t, reply_markup)) or True)
    assert r == "an Chat"
    assert antworten == []                                      # no second message
    chat_id, mid, text, markup = edits[0]
    assert (chat_id, mid) == (LARS, 8223)
    assert "Entwurf folgt im Chat" in text                      # the card stays in the message
    assert "An den Chat übergeben: https://github.com/x/31#issuecomment-1" in text
    assert [b["text"] for z in markup["inline_keyboard"] for b in z] == ["\U0001f4ac beim Chat"]


def test_forced_failure_names_reason_and_a_way_without_tools(monkeypatch):
    """Erzwungene Fehlerprobe: GitHub raises, the message says why and what Lars can do."""
    v = _angeboten()

    def kaputt(text, gh):
        raise ConnectionError("forced")
    monkeypatch.setattr(MA, "kommentar", kaputt)
    edits = []
    r = MA.handle(_cq(v["id"]), f"ma|chat|{v['id']}", send=lambda t, **k: 1,
                  edit_fn=lambda c, m, t, reply_markup=None: edits.append((t, reply_markup)) or True)
    assert r == "fehlgeschlagen"
    text, markup = edits[0]
    assert "Nicht an den Chat übergeben: GitHub nicht erreichbar (ConnectionError)" in text
    # The draft is in the chat's file, not in the message (ops DEFEKT-CHATEINGANG-1223).
    assert "der Entwurf liegt schon in der Ablage chat-eingang" in text
    assert f"das Kürzel {MA.chat_eingang.kuerzel(v)} nennen" in text
    # The keyboard comes back, so the press can be repeated.
    assert f"ma|chat|{v['id']}" in [b["callback_data"] for z in markup["inline_keyboard"] for b in z]
    assert "chat_claim" not in MA._lesen_json(MA.VORSCHLAEGE)[v["id"]]


def test_a_crash_inside_the_handover_still_answers(monkeypatch):
    v = _angeboten()

    def kaputt(vid, **kw):
        raise OSError("lock")
    monkeypatch.setattr(MA, "an_chat", kaputt)
    edits = []
    assert MA.handle(_cq(v["id"]), f"ma|chat|{v['id']}", send=lambda t, **k: 1,
                     edit_fn=lambda c, m, t, reply_markup=None: edits.append(t) or True) == "fehlgeschlagen"
    assert "interner Fehler (OSError)" in edits[0] and "Weg ohne Hilfsmittel" in edits[0]


def test_a_refused_edit_falls_back_to_a_reply(monkeypatch):
    v = _angeboten()
    monkeypatch.setattr(MA, "kommentar", lambda text, gh: None)
    antworten = []
    MA.handle(_cq(v["id"]), f"ma|chat|{v['id']}", send=lambda t, **k: antworten.append(k) or 1,
              edit_fn=lambda *a, **k: False)
    assert antworten and antworten[0]["reply_to"] == 8223


# ── Probe with a throwaway draft, requested by a file outside the checkout ──

def test_probe_request_offers_two_throwaway_drafts(tmp_path, monkeypatch):
    anfrage = tmp_path / "probe.json"
    anfrage.write_text(json.dumps({"arten": ["ok", "fehler", "unsinn"]}))
    angeboten = []
    ids = MA.probe_abarbeiten(str(anfrage), anbieten_fn=lambda vid: angeboten.append(vid) or True)
    assert len(ids) == 2 and ids == angeboten
    assert not anfrage.exists()                                  # renamed, runs once
    d = MA._lesen_json(MA.VORSCHLAEGE)
    assert {d[i]["probe"] for i in ids} == {"ok", "fehler"}
    assert all(MA.weg(d[i]["kategorie"]) == MA.WEG_CHAT for i in ids)
    assert MA.pruefe_chatweg() == [] and MA.pruefe_faden() == []
    assert MA.probe_abarbeiten(str(anfrage)) == []               # no file, nothing


def test_probe_fehler_fails_before_anything_is_posted(monkeypatch):
    vid = MA.probe_anlegen("fehler", anbieten_fn=lambda vid: True)
    gepostet, edits = [], []
    monkeypatch.setattr(MA, "kommentar", lambda text, gh: gepostet.append(text) or "https://x")
    r = MA.handle(_cq(vid), f"ma|chat|{vid}", send=lambda t, **k: 1,
                  edit_fn=lambda c, m, t, reply_markup=None: edits.append(t) or True)
    assert r == "fehlgeschlagen" and gepostet == []
    assert "ProbeFehler" in edits[0] and "Weg ohne Hilfsmittel" in edits[0]
    with pytest.raises(MA.VersandVerweigert):
        MA.senden(vid, "tg-cq:probe", smtp=lambda *a: None, ablegen=lambda *a: "Sent",
                  env={}, freigeschaltet=True)


# ── c-telegram-knopf-beantwortet ──

T0 = dt.datetime(2026, 12, 21, 10, 0, 0, 500000, tzinfo=dt.timezone.utc)


def _line(update_id, sekunden, answered=True):
    return {"update_id": update_id, "answered": answered,
            "ts": (T0 + dt.timedelta(seconds=sekunden)).replace(microsecond=0).isoformat()}


def test_check_reports_a_press_without_answer():
    presses = [(1, T0, "ma|chat|x"), (2, T0, "rr|post|1"), (3, T0, "li|post|2")]
    lines = [_line(1, 1), _line(2, 1, answered=False), _line(3, 90)]
    f = telegram_inbox.unanswered(presses, lines, T0 + dt.timedelta(seconds=120))
    assert len(f) == 2 and "update 2" in f[0] and "update 3" in f[1] and "rr|post" in f[0]


def test_check_is_quiet_in_normal_operation():
    """Schweigeprobe: answered within a second, and a press younger than 60 s."""
    presses = [(1, T0, "ma|chat|x"), (2, T0 + dt.timedelta(seconds=100), "ma|drop|y")]
    lines = [_line(1, 0)]                    # same second, log stamp cut below the inbox stamp
    assert telegram_inbox.unanswered(presses, lines, T0 + dt.timedelta(seconds=130)) == []


def _check_run(monkeypatch, tmp_path, rows, log_text, capsys):
    """check_unanswered() against a stand-in inbox and log, judged like scripts/selftest.py does."""
    import pathlib
    import sys
    import types

    import yaml

    from scripts import selftest

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a): pass
        def fetchall(self): return rows

    class Conn(Cur):
        def cursor(self): return Cur()
        def close(self): pass
    monkeypatch.setitem(sys.modules, "psycopg2", types.SimpleNamespace(connect=lambda dsn: Conn()))
    log = tmp_path / "cb.jsonl"
    if log_text is not None:
        log.write_text(log_text)
    monkeypatch.setenv(telegram_inbox.CALLBACK_LOG_ENV, str(log))
    monkeypatch.setattr(telegram_inbox, "CHECK_FROM", (T0 - dt.timedelta(hours=2)).isoformat())

    class Uhr(dt.datetime):
        @classmethod
        def now(cls, tz=None): return T0 + dt.timedelta(seconds=120)
    monkeypatch.setattr(dt, "datetime", Uhr)
    rc = telegram_inbox.check_unanswered()
    out = capsys.readouterr().out
    monkeypatch.setattr(dt, "datetime", Uhr.__mro__[1])
    inv = yaml.safe_load((pathlib.Path(telegram_inbox.__file__).resolve().parents[1]
                          / "docs" / "invariants" / "c-telegram-knopf-beantwortet.yaml").read_text())
    return rc, out, selftest.unreadable(out), selftest.judge(inv, out)


def test_runner_reads_a_finding(monkeypatch, tmp_path, capsys):
    """20.12.2026 22:40Z: the runner said "kein Zahlenwert" because the output ended on a sentence."""
    rows = [(1, T0, "ma|chat|x"), (2, T0, "ma|drop|y")]
    rc, out, unlesbar, (ok, detail) = _check_run(monkeypatch, tmp_path, rows,
                                                json.dumps(_line(1, 1)) + "\n", capsys)
    assert rc == 1 and unlesbar is None
    assert ok is False and detail.startswith("1 (erwartet eq 0)")
    assert "update 2" in out and "ma|drop" in out


def test_runner_reads_the_quiet_case(monkeypatch, tmp_path, capsys):
    """Schweigeprobe: every press answered, and no press at all."""
    rows = [(1, T0, "ma|chat|x")]
    rc, _, unlesbar, (ok, _) = _check_run(monkeypatch, tmp_path, rows,
                                          json.dumps(_line(1, 0)) + "\n", capsys)
    assert rc == 0 and unlesbar is None and ok is True
    rc, _, unlesbar, (ok, _) = _check_run(monkeypatch, tmp_path, [], None, capsys)
    assert rc == 0 and unlesbar is None and ok is True


def test_a_missing_log_makes_every_old_press_a_finding(monkeypatch, tmp_path, capsys):
    rows = [(1, T0, "ma|chat|x")]
    rc, out, unlesbar, (ok, detail) = _check_run(monkeypatch, tmp_path, rows, None, capsys)
    assert rc == 1 and unlesbar is None and ok is False and "missing" in out


def test_an_unreadable_inbox_is_unreadable(monkeypatch, capsys):
    import sys
    import types

    from scripts import selftest

    def kaputt(dsn):
        raise OSError("db")
    monkeypatch.setitem(sys.modules, "psycopg2", types.SimpleNamespace(connect=kaputt))
    assert telegram_inbox.check_unanswered() == 2
    assert selftest.unreadable(capsys.readouterr().out) == "telegram_inbox: OSError"


def test_check_start_is_not_in_the_future():
    """#1247 shipped CHECK_FROM at 01:00Z the next day: the check saw no press until then."""
    start = dt.datetime.fromisoformat(telegram_inbox.CHECK_FROM)
    assert start <= dt.datetime.now(dt.timezone.utc)
