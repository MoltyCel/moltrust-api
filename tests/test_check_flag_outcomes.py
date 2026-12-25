"""c-flag-outcomes-settled: reports flags left open on closed markets, silent otherwise.

Every case hands the printed output to selftest.judge(), as the runner does.
Market bodies are the recorded answers described in tests/test_outcome_tracker.py.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib

import pytest
import requests
import yaml

from scripts import check_flag_outcomes as check
from scripts import selftest

ROOT = pathlib.Path(__file__).resolve().parent.parent
INV = yaml.safe_load((ROOT / "docs/invariants/c-flag-outcomes-settled.yaml").read_text(encoding="utf-8"))
NOW = dt.datetime(2026, 12, 24, 4, 0, tzinfo=dt.timezone.utc)


def recorded(market_id: str) -> dict:
    return json.loads((ROOT / f"tests/fixtures/polymarket/market_{market_id}.json").read_text(encoding="utf-8"))


SETTLED, OPEN = recorded("1706788"), recorded("559698")


def closed_before(hours: float) -> dict:
    at = NOW - dt.timedelta(hours=hours)
    return SETTLED | {"closedTime": at.strftime("%Y-%m-%d %H:%M:%S+00")}


class _Answer:
    def __init__(self, status_code, body=None):
        self.status_code, self._body = status_code, body

    def json(self):
        return self._body


@pytest.fixture
def run(monkeypatch, capsys):
    monkeypatch.setattr(check.time, "sleep", lambda s: None)
    monkeypatch.setattr(check.outcome_tracker, "OUTCOMES_RELEASED_ON", "2026-12-24")

    def go(pending, answers, now=NOW):
        def get(url, timeout=None):
            answer = answers[url.rsplit("/", 1)[1]]
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, _Answer) else _Answer(200, answer)
        monkeypatch.setattr(check, "pending_by_market", lambda: pending)
        monkeypatch.setattr(check.requests, "get", get)
        code = check.main(now)
        out = capsys.readouterr().out
        return code, out
    return go


def test_flags_left_open_on_a_closed_market_are_counted(run):
    code, out = run({"1706788": 3, "559698": 2}, {"1706788": SETTLED, "559698": OPEN})
    assert code == 1
    assert selftest.judge(INV, out) == (False, "3 (erwartet eq 0)")
    assert "market 1706788 closed 2026-04-11" in out


def test_normal_operation_is_silent(run):
    """Open markets, one that closed between two runs, one after two missed runs."""
    code, out = run({"1": 1, "2": 1, "3": 1},
                    {"1": OPEN, "2": closed_before(5), "3": closed_before(17)})
    assert code == 0
    assert selftest.unreadable(out) is None
    assert selftest.judge(INV, out) == (True, "0 (erwartet eq 0)")


def test_the_grace_ends_after_four_runs(run):
    assert run({"1": 1}, {"1": closed_before(23)})[0] == 0
    assert run({"1": 1}, {"1": closed_before(25)})[0] == 1


def test_a_renamed_time_field_does_not_blind_the_check(run):
    """The defect of 2026: the field the reader waited for was not there."""
    without = {k: v for k, v in SETTLED.items() if k != "closedTime"}
    code, out = run({"1706788": 1}, {"1706788": without})
    assert code == 1
    assert selftest.judge(INV, out) == (False, "1 (erwartet eq 0)")


@pytest.mark.parametrize("answer", [
    requests.ConnectionError("down"),
    _Answer(503),
    _Answer(200, {k: v for k, v in SETTLED.items() if k != "closed"}),
    _Answer(422, {"error": "id is invalid"}),
])
def test_what_cannot_be_read_is_not_green(run, answer):
    code, out = run({"1706788": 1}, {"1706788": answer})
    assert code == 2
    assert selftest.unreadable(out)


def test_test_rows_without_a_market_are_not_asked(run):
    code, out = run({"test-123": 1, "did:web:moltrust.ch": 1}, {})
    assert (code, out) == (0, "0\n")


def test_the_hold_is_accepted_until_its_date_and_not_longer(run, monkeypatch):
    monkeypatch.setattr(check.outcome_tracker, "OUTCOMES_RELEASED_ON", None)
    last_day = dt.datetime.fromisoformat(check.outcome_tracker.HELD_UNTIL + "T04:00:00+00:00")
    code, out = run({"1706788": 3}, {}, now=last_day)
    assert code == 0 and "3 pending flags" in out
    assert selftest.judge(INV, out) == (True, "0 (erwartet eq 0)")
    code, out = run({"1706788": 3}, {"1706788": SETTLED}, now=last_day + dt.timedelta(days=1))
    assert selftest.judge(INV, out) == (False, "3 (erwartet eq 0)")
