"""ops DEFEKT-NOTICES-1224: what app/notices.py queues is in the next digest.

From 05.10. to 25.12.2026 app/notices.py wrote findings to data/notices.jsonl
"for the collected report", and no report read the file. These tests go
through the two ends that exist in production: a producer calls
notices.note(), and scripts/selftest.py reads app/tagesbericht_eingang.
"""
import datetime as dt
import json
import os

import pytest

from app import notices, paths
from app import tagesbericht_eingang as eingang

UTC = dt.timezone.utc
CHECK = "docs/mirror/fetch"
DETAIL = "Spiegel-Abruf fehlgeschlagen: fetch exit 128"


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTRUST_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("MOLTRUST_NOTIFY_STATE_DIR", str(tmp_path / "selftest"))


def write(*rows, raw=""):
    with open(paths.ensure(paths.data("notices.jsonl")), "a") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
        fh.write(raw)


def row(at, check=CHECK, detail=DETAIL, **more):
    return {"at": at, "check": check, "light": "red", "detail": detail, **more}


def shown():
    return "\n".join(eingang.zeilen(eingang.lesen()))


def deliver():
    return eingang.leeren({e["id"] for e in eingang.lesen()})


# ── from the producer to the digest ──

def test_a_noted_finding_is_in_the_digest(monkeypatch, tmp_path):
    """End to end: note() on one side, the text of send_digest() on the other."""
    from scripts import selftest
    from tests.conftest import erzwinge_handgriff
    slot = dt.datetime(2026, 12, 25, 8, 0, tzinfo=UTC)
    sent = []
    monkeypatch.setattr(selftest, "OUTDIR", str(tmp_path / "out"))
    monkeypatch.setattr(selftest.throttle, "state", lambda: {"gesendet": {}})
    monkeypatch.setattr(selftest.throttle, "due_digest_slot",
                        lambda now, g: ("2026-12-25T08", slot))
    monkeypatch.setattr(selftest.throttle, "save_state", lambda st: None)
    monkeypatch.setattr(selftest.notify, "stehende_befunde", lambda now: [])
    monkeypatch.setattr(selftest.notify, "send_telegram",
                        lambda text, **k: sent.append(text) or True)
    monkeypatch.delenv("HEALTHCHECK_SELFTEST_DIGEST_URL", raising=False)
    erzwinge_handgriff(monkeypatch)

    assert notices.note(CHECK, DETAIL) is True
    assert selftest.send_digest() == 0
    detail = (tmp_path / "out" / "digest-2026-12-25T08.md").read_text()
    for text in (sent[0], detail):
        assert f"— {CHECK}, " in text and DETAIL in text
    # Delivered once, so the next digest does not repeat it.
    assert CHECK not in shown()


def test_an_undelivered_digest_keeps_the_finding():
    notices.note(CHECK, DETAIL)
    assert DETAIL in shown()
    assert DETAIL in shown()
    assert deliver() == 1
    assert shown() == ""


def test_a_finding_that_arrives_during_delivery_waits_for_the_next():
    notices.note(CHECK, DETAIL)
    read = eingang.lesen()
    notices.note("source/threadwatch/auth", "HTTP 401")
    eingang.leeren({e["id"] for e in read})
    assert "HTTP 401" in shown() and DETAIL not in shown()


def test_the_inbox_and_the_queue_are_emptied_together():
    eingang.ablegen("weekly_traffic", "Besucher 41")
    notices.note(CHECK, DETAIL)
    assert "Besucher 41" in shown() and DETAIL in shown()
    assert deliver() == 2
    assert eingang.lesen() == []


# ── what the block says ──

def test_rows_from_before_the_fix_are_reported_once():
    """They carry no source field; their check names say it."""
    write(row("2026-10-05T12:00:00+00:00"),
          row("2026-10-06T09:52:00+00:00"),
          row("2026-10-07T08:00:00+00:00", "source/threadwatch/auth", "HTTP 401"),
          row("2026-10-08T08:00:00+00:00", "web/charset-utf8", "von Hand"))
    text = shown()
    assert "— web/charset-utf8, 08.10. 08:00Z:\nvon Hand" in text
    assert f"— {CHECK}, 06.10. 09:52Z:\n2x seit 05.10. 12:00Z: {DETAIL}" in text
    assert "— source/threadwatch/auth, 07.10. 08:00Z:\nHTTP 401" in text


def test_an_hourly_repeat_is_one_entry():
    for h in range(12):
        write(row(f"2026-12-24T{h:02d}:52:00+00:00", source="app.notices"))
    assert len(eingang.lesen()) == 1
    assert "12x seit 24.12. 00:52Z" in shown()


def test_many_different_texts_stay_short_and_name_the_check():
    for h in range(12):
        write(row(f"2026-12-24T{h:02d}:52:00+00:00", detail=f"exit {h}"))
    write(row("2026-12-01T00:00:00+00:00", "source/threadwatch/auth", "HTTP 401"))
    text = shown()
    assert "exit 11" in text and "exit 9" in text and "exit 8\n" not in text
    assert "9 weitere mit anderem Text" in text
    # The older check is not pushed out by the noisy one.
    assert "— source/threadwatch/auth, " in text


def test_the_rows_of_supervision_stay_out():
    """c-supervise-red-named reports those, without the known deviations."""
    write(row("2026-12-24T12:00:00+00:00", "dep/x", "HTTP 402", **{"class": "k"}),
          row("2026-11-01T12:00:00+00:00", "pipeline/herald_v3", "kein Lauf"))
    assert eingang.lesen() == []


def test_no_finding_adds_no_line():
    assert eingang.lesen() == []
    write()
    assert eingang.lesen() == []


# ── damaged input ──

def test_a_row_that_is_still_being_written_waits():
    write(row("2026-12-24T12:00:00+00:00"), raw='{"at": "2026-12-24T12:52')
    assert deliver() == 1
    write(raw=':00+00:00", "check": "docs/mirror/fetch", "detail": "spaet"}\n')
    assert "spaet" in shown()


def test_an_unreadable_line_is_named_once():
    write(raw="{kein json\n[]\n")
    assert "— data/notices.jsonl, ?:\n2x unlesbare Zeile" in shown()
    assert deliver() == 1
    assert eingang.lesen() == []


def test_a_lost_or_broken_position_reports_again_instead_of_never():
    notices.note(CHECK, DETAIL)
    deliver()
    state = os.path.join(os.environ["MOLTRUST_NOTIFY_STATE_DIR"], "notices-gelesen.json")
    with open(state, "w") as fh:
        fh.write("{")
    assert DETAIL in shown()


def test_a_file_that_was_replaced_by_a_shorter_one_is_read_from_the_start():
    for _ in range(5):
        notices.note(CHECK, DETAIL)
    deliver()
    os.unlink(paths.data("notices.jsonl"))
    notices.note(CHECK, "neu")
    assert "neu" in shown()


def test_an_unreadable_queue_costs_a_line_not_the_inbox():
    eingang.ablegen("weekly_traffic", "Besucher 41")
    os.makedirs(paths.data("notices.jsonl"))   # a directory: open() fails
    text = shown()
    assert "Besucher 41" in text
    assert "— data/notices.jsonl, ?:\nnicht lesbar: IsADirectoryError" in text
    assert deliver() == 1


# ── the guard c-notices-in-digest ──

NOW = dt.datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


@pytest.fixture
def guard(tmp_path, monkeypatch, capsys):
    from scripts import check_notices_reported as c
    out = tmp_path / "digests"
    out.mkdir()
    monkeypatch.setattr(c, "digest_dir", lambda: str(out))

    def run(now=NOW):
        code = c.main(now)
        return code, capsys.readouterr().out.strip().splitlines()

    def digest(slot, text):
        p = out / f"digest-{slot:%Y-%m-%dT%H}.md"
        p.write_text(text)
        os.utime(p, (slot.timestamp(), slot.timestamp()))
    run.digest = digest
    return run


def own(at):
    return row(at.isoformat(), source="app.notices")


def test_guard_names_a_finding_no_digest_carried(guard):
    write(own(NOW - dt.timedelta(hours=40)))
    guard.digest(NOW - dt.timedelta(hours=28), "MolTrust — nichts davon")
    guard.digest(NOW - dt.timedelta(hours=4), "MolTrust — nichts davon")
    assert guard() == (0, [f"{CHECK} in keinem Sammelbericht seit 25.12.2026 20:00Z", "1"])


def test_guard_names_it_when_there_is_no_digest_at_all(guard):
    write(own(NOW - dt.timedelta(hours=40)))
    assert guard()[1][-1] == "1"


def test_guard_is_silent_when_the_next_digest_carried_it(guard):
    write(own(NOW - dt.timedelta(hours=40)))
    guard.digest(NOW - dt.timedelta(hours=28), shown())
    assert guard() == (0, ["0"])


def test_guard_does_not_accept_an_older_digest(guard):
    write(own(NOW - dt.timedelta(hours=40)))
    guard.digest(NOW - dt.timedelta(hours=52), shown())
    assert guard()[1][-1] == "1"


def test_guard_is_silent_in_normal_operation(guard):
    """The longest regular wait is 12 hours; one missed digest makes it 24."""
    for h in (1, 12, 24):
        write(own(NOW - dt.timedelta(hours=h)))
    assert guard() == (0, ["0"])


def test_guard_ignores_rows_of_supervision_and_from_before_the_fix(guard):
    write(row((NOW - dt.timedelta(hours=40)).isoformat(), "dep/x"),
          row((NOW - dt.timedelta(hours=40)).isoformat()))
    assert guard() == (0, ["0"])


def test_guard_says_unreadable_without_the_file(guard):
    code, out = guard()
    assert code == 2 and out == ["UNREADABLE: notices.jsonl: FileNotFoundError"]
