"""A source the watchdog cannot read for days becomes a finding (ops WATCHDOG-BLIND-DAUER-1223).

The Smithery registry stopped resolving and the checks on it printed ❔ in every
run. observe() dropped each of those verdicts without counting them, so the
outage stood in logs/watchdog.log and nowhere else. These tests drive run() over
simulated days: the finding has to come once, and normal operation, including a
source that is away for a day, has to stay silent.
"""
import json
import logging
import sys
from pathlib import Path

import pytest

from agents import watchdog as wd
from tests.test_watchdog_debounce import harness  # noqa: F401  (fixture)

WEEK = 7 * 24
REAL_WEEKLY_SLOT = wd._is_weekly_slot
# The harness starts on Friday 2026-10-16 01:00Z; Monday 06:00Z is 77 h later.
MONDAY = 77


def _unread(surface, detail="Quelle nicht erreichbar (ConnectError)"):
    return {"ok": None, "unverifiable": True, "surface": surface, "detail": detail}


@pytest.fixture
def x402_away(harness, monkeypatch):  # noqa: F811
    """An hourly check whose foreign source is gone; .back() brings it back."""
    mod = sys.modules["scripts.x402_validator_check"]
    working = mod.run_checks
    mod.run_checks = lambda: [dict(_unread("bazaar"), name="bazaar")]
    harness.back = lambda: setattr(mod, "run_checks", working)
    harness.away = lambda: setattr(
        mod, "run_checks", lambda: [dict(_unread("bazaar"), name="bazaar")])
    return harness


def test_an_hourly_source_away_for_two_days_is_reported_once(x402_away):
    for h in range(48):
        x402_away.run_at(h)
    assert x402_away.sent == []
    x402_away.run_at(48)
    assert len(x402_away.sent) == 1
    msg = x402_away.sent[0]
    assert "x402Validator/bazaar</b> ist seit 48 Stunden nicht messbar" in msg
    assert "Was los ist: Quelle nicht erreichbar (ConnectError)" in msg
    assert f"Was zu tun ist: {wd.BLIND_ADVICE}" in msg
    for h in range(49, 24 * 10):
        x402_away.run_at(h)
    assert len(x402_away.sent) == 1


def test_the_state_carries_since_when_a_key_is_blind(x402_away):
    for h in range(5):
        x402_away.run_at(h)
    entry = x402_away.state()["x402Validator/bazaar"]
    assert entry == {"blind": {"since": "2026-10-16T01:00:00+00:00"}}


def test_a_source_away_for_a_day_stays_silent(x402_away):
    """Silence probe: one answer in between starts the count again."""
    for h in range(24 * 10):
        x402_away.back() if h % 40 == 39 else x402_away.away()
        x402_away.run_at(h)
    assert x402_away.sent == []


def test_a_readable_source_is_announced_and_counts_from_zero(x402_away):
    for h in range(50):
        x402_away.run_at(h)
    x402_away.back()
    x402_away.run_at(50)
    x402_away.run_at(51)
    assert len(x402_away.sent) == 2
    assert "x402Validator/bazaar</b> ist nach 50 Stunden wieder messbar" in x402_away.sent[1]
    assert "Alert" not in x402_away.sent[1]
    assert "blind" not in x402_away.state()["x402Validator/bazaar"]
    x402_away.away()
    for h in range(52, 100):
        x402_away.run_at(h)
    assert len(x402_away.sent) == 2
    x402_away.run_at(100)
    assert len(x402_away.sent) == 3


def test_an_undelivered_finding_is_tried_again(x402_away):
    for h in range(48):
        x402_away.run_at(h)
    x402_away.deliver["ok"] = False
    x402_away.run_at(48)
    x402_away.deliver["ok"] = True
    x402_away.run_at(49)
    x402_away.run_at(50)
    assert len(x402_away.sent) == 1
    assert "seit 49 Stunden" in x402_away.sent[0]


def test_a_weekly_source_is_reported_at_its_second_blind_slot(harness, monkeypatch):  # noqa: F811
    monkeypatch.setattr(wd, "_is_weekly_slot", REAL_WEEKLY_SLOT)
    monkeypatch.setattr(wd, "check_registry_matches_pypi", lambda: _unread("Registry↔PyPI"))
    for h in range(MONDAY + WEEK):
        harness.run_at(h)
    assert harness.sent == []
    harness.run_at(MONDAY + WEEK)
    assert len(harness.sent) == 1
    assert "Registry↔PyPI</b> ist seit 168 Stunden nicht messbar" in harness.sent[0]


def test_a_weekly_source_that_misses_every_other_slot_stays_silent(harness, monkeypatch):  # noqa: F811
    monkeypatch.setattr(wd, "_is_weekly_slot", REAL_WEEKLY_SLOT)
    for week in range(4):
        monkeypatch.setattr(
            wd, "check_registry_matches_pypi",
            (lambda: _unread("Registry↔PyPI")) if week % 2 == 0
            else (lambda: {"ok": True, "surface": "Registry↔PyPI", "detail": "ok"}))
        harness.run_at(MONDAY + week * WEEK)
        harness.run_at(MONDAY + week * WEEK + 1)
    assert harness.sent == []


def test_the_withheld_origin_key_ends_when_the_origin_answers(harness, monkeypatch):  # noqa: F811
    """Withheld/origin has no green verdict: only the tools behind it have one."""
    monkeypatch.setattr(wd, "_is_weekly_slot", REAL_WEEKLY_SLOT)
    away = lambda: [_unread("Withheld/origin")]  # noqa: E731
    fine = lambda: [{"ok": True, "surface": "Withheld/moltrust_verify", "detail": "ok"}]  # noqa: E731
    for week, check in enumerate((away, fine, away)):
        monkeypatch.setattr(wd, "check_withheld_rendering", check)
        harness.run_at(MONDAY + week * WEEK)
    assert harness.sent == []


def test_a_paused_check_is_never_a_finding(harness, monkeypatch):  # noqa: F811
    monkeypatch.setattr(wd.x_meter, "posting_paused", lambda: "Pause bis auf Weiteres (Lars)")
    for h in range(24 * 10):
        harness.run_at(h)
    assert harness.sent == []


def test_a_pause_ends_a_running_count_without_a_message(harness, monkeypatch):  # noqa: F811
    paused = {"why": None}
    monkeypatch.setattr(wd.x_meter, "posting_paused", lambda: paused["why"])
    monkeypatch.setattr(wd.x_budget, "check", lambda auth, now: _unread("XBudget"))
    for h in range(50):
        harness.run_at(h)
    assert len(harness.sent) == 1
    paused["why"] = "Pause (Lars)"
    for h in range(50, 60):
        harness.run_at(h)
    assert len(harness.sent) == 1
    assert "blind" not in harness.state().get("XBudget", {})


CRASHES = {
    "Moltbook": "check_moltbook_writers",
    "Moltbook/Konto": "check_moltbook_accounts",
    "Moltbook/Unbeantwortet": "check_moltbook_unanswered",
    "ReplyRadar/deadman": "check_radar_deadman",
}


def _boom(*a, **k):
    raise RuntimeError("kaputt")


@pytest.mark.parametrize("label", [*CRASHES, "x402Validator", "Supervisor", "XBudget",
                                   "ERC8004/Besitzer"])
def test_a_check_that_crashes_for_days_is_reported(harness, monkeypatch, label):  # noqa: F811
    if label in CRASHES:
        monkeypatch.setattr(wd, CRASHES[label], _boom)
    elif label == "x402Validator":
        sys.modules["scripts.x402_validator_check"].run_checks = _boom
    elif label == "Supervisor":
        sys.modules["agents.supervision"].check_supervisor = _boom
    elif label == "XBudget":
        monkeypatch.setattr(wd.x_meter, "check", _boom)
    else:
        monkeypatch.setattr(wd, "check_erc8004_owners", _boom)
    for h in range(60):
        harness.run_at(h)
    assert len(harness.sent) == 1
    assert f"<b>{label}</b> ist seit" in harness.sent[0]
    assert "Pruefung nicht gelaufen (RuntimeError)" in harness.sent[0]
    assert wd.cadence_findings(harness.state()) == []


def test_a_crash_that_comes_back_starts_a_new_count(harness, monkeypatch):  # noqa: F811
    fine = wd.check_moltbook_writers
    for h in range(100):
        monkeypatch.setattr(wd, "check_moltbook_writers", fine if h == 40 else _boom)
        harness.run_at(h)
        assert bool(harness.sent) == (h >= 41 + wd.BLIND_HOURS), h


def test_a_red_key_that_goes_blind_keeps_its_state(harness, monkeypatch):  # noqa: F811
    harness.red.add("Registry↔PyPI")
    harness.run_at(0)
    monkeypatch.setattr(wd, "check_registry_matches_pypi", lambda: _unread("Registry↔PyPI"))
    for h in range(1, 50):
        harness.run_at(h)
    assert len(harness.sent) == 2
    entry = harness.state()["Registry↔PyPI"]
    assert entry["ok"] is False and entry["since"].startswith("2026-10-16T01")
    assert entry["blind"]["reported"]


def test_unread_verdicts_of_the_old_form_count_too(harness, monkeypatch):  # noqa: F811
    """ok True beside the flag, as the checks answered until #1334."""
    monkeypatch.setattr(wd, "check_registry_matches_pypi",
                        lambda: dict(_unread("Registry↔PyPI"), ok=True))
    for h in range(49):
        harness.run_at(h)
    assert len(harness.sent) == 1


# ── the guard: log against state (c-watchdog-blind-counted) ──

@pytest.fixture
def guard(harness, tmp_path):  # noqa: F811
    """run() writes a real log file, the guard reads it beside the state."""
    from scripts import check_watchdog_blind as cb

    path = tmp_path / "watchdog.log"
    handler = logging.FileHandler(path)
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s",
                                           "%Y-%m-%dT%H:%M:%S"))
    wd.log.addHandler(handler)
    level = wd.log.level
    wd.log.setLevel(logging.INFO)
    harness.findings = lambda deployed=0.0: cb.findings(
        path.read_text().splitlines(), harness.state(), deployed)
    yield harness
    wd.log.setLevel(level)
    wd.log.removeHandler(handler)
    handler.close()


def _supervisor_down():
    sys.modules["agents.supervision"].check_supervisor = _boom


def test_the_guard_is_silent_while_blind_checks_are_counted(guard):
    _supervisor_down()
    for h in range(60):
        guard.run_at(h)
        assert guard.findings() == [], h
    assert len(guard.sent) == 1


def test_the_guard_is_silent_when_everything_is_read(guard):
    guard.run_at(0)
    assert guard.findings() == []


def test_the_guard_is_silent_on_a_paused_check(guard, monkeypatch):
    monkeypatch.setattr(wd.x_meter, "posting_paused", lambda: "Pause (Lars)")
    guard.run_at(0)
    assert guard.findings() == []


def test_the_guard_sees_a_blind_check_nobody_counts(guard):
    """The state before this fix: ❔ in the log, nothing in the state."""
    _supervisor_down()
    guard.run_at(0)
    st = guard.state()
    del st["Supervisor"]
    Path(wd.ALERT_STATE).write_text(json.dumps(st))
    assert guard.findings() == ["Supervisor: im Log nicht messbar, im Alarmzustand ohne Dauer"]


def test_the_guard_sees_a_count_that_never_grows(guard):
    _supervisor_down()
    for h in range(10):
        guard.run_at(h)
    st = guard.state()
    st["Supervisor"]["blind"]["since"] = "2026-10-16T10:00:00+00:00"
    Path(wd.ALERT_STATE).write_text(json.dumps(st))
    assert guard.findings() == [
        "Supervisor: seit 2026-10-16 01:00Z nicht messbar, gezaehlt erst ab 2026-10-16 10:00Z"]


def test_the_guard_sees_a_finding_that_was_never_sent(guard):
    _supervisor_down()
    for h in range(48):
        guard.run_at(h)
    guard.deliver["ok"] = False
    for h in range(48, 52):
        guard.run_at(h)
    assert guard.findings() == ["Supervisor: seit 51 h nicht messbar und nicht gemeldet"]


def test_the_guard_ignores_runs_older_than_the_deployed_watchdog(guard):
    _supervisor_down()
    guard.run_at(0)
    Path(wd.ALERT_STATE).write_text("{}")
    later = (wd._now().timestamp()) + 60
    assert guard.findings(later) == []


def test_the_guard_refuses_a_log_without_a_finished_run():
    from scripts import check_watchdog_blind as cb
    with pytest.raises(cb.Unreadable):
        cb.findings(["[2026-10-16T01:00:00] INFO: Watchdog run at 2026-10-16 01:00 UTC"], {}, 0.0)
