"""A check that could not read its source does not answer ok (ops SMITHERY-WATCHDOG-1223).

registry.smithery.ai stopped resolving and our listing was removed. The watchdog
went on answering {"ok": True, "unverifiable": True} for it every hour. Each
test takes the source away from one check and looks at the verdict.
"""
import datetime
import json
import logging
import pathlib
import re
import sys

import httpx
import pytest

from agents import watchdog as wd
from scripts import x402_validator_check
from tests.test_watchdog_debounce import harness  # noqa: F401  (fixture)

REPO = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def offline(monkeypatch):
    def refuse(*a, **k):
        raise httpx.ConnectError("name does not resolve")

    monkeypatch.setattr(wd.httpx, "get", refuse)
    monkeypatch.setattr(wd, "_mcp_session", refuse)
    monkeypatch.setattr(wd, "_live_mcp_tool_count", lambda: 61)
    monkeypatch.setattr(wd, "_is_weekly_slot", lambda now, day: True)


def _unread(verdicts):
    assert verdicts
    for v in verdicts:
        assert v["ok"] is not True, v
    return verdicts


def test_the_discovery_checks_without_a_network(offline):
    # MCP is the local server, and the fixture lets that one answer.
    monday = datetime.datetime(2026, 12, 21, 7, tzinfo=datetime.timezone.utc)
    _unread([v for v in wd.check_discovery_drift(monday) if v["surface"] != "MCP"])


def test_the_weekly_checks_without_a_network(offline):
    for v in _unread([wd._check_glama(61), wd.check_registry_matches_pypi(),
                      *wd.check_withheld_rendering(), wd._check_x402_discovery()]):
        assert v["unverifiable"] is True


def test_glama_without_an_indexed_tool_was_not_read(monkeypatch):
    monkeypatch.setattr(wd.httpx, "get",
                        lambda *a, **k: type("R", (), {"text": "<html></html>"})())
    v = wd._check_glama(61)
    assert v["ok"] is not True and v["unverifiable"] is True


def test_the_x402_validator_without_an_answer(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(x402_validator_check, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(x402_validator_check, "validate",
                        lambda url: {"unverifiable": "validator unreachable: URLError"})
    _unread(x402_validator_check.run_checks())
    monkeypatch.setattr("sys.argv", ["x402_validator_check.py"])
    assert x402_validator_check.main() == 2, "unverifiable is exit 2, not drift"
    assert "[??" in capsys.readouterr().out


def test_no_owner_read_is_not_ok():
    async def nothing_read():
        return {"linked": 3, "checked": 0, "confirmed": 0, "deviations": 0, "unreadable": 3,
                "by_status": {}, "deviating": []}

    v = wd.check_erc8004_owners(nothing_read)
    assert v["ok"] is not True and v["unverifiable"] is True


def test_a_paused_budget_probe_gets_no_check_mark(harness, caplog, monkeypatch):  # noqa: F811
    monkeypatch.setattr(wd.x_meter, "posting_paused", lambda: "Lars, ops X-PAUSE")
    with caplog.at_level(logging.INFO, logger="watchdog"):
        harness.run_at(0)
    line = next(r.getMessage() for r in caplog.records if "XBudget:" in r.getMessage())
    assert "✅" not in line and "❔" in line
    assert "XBudget" not in harness.state()


def test_a_validator_check_that_did_not_run_is_no_clean_run(harness, caplog, monkeypatch):  # noqa: F811
    def broken():
        raise RuntimeError("no answer")

    monkeypatch.setattr(sys.modules["scripts.x402_validator_check"], "run_checks", broken)
    with caplog.at_level(logging.INFO, logger="watchdog"):
        harness.run_at(0)
    assert "x402Validator (RuntimeError)" in caplog.text


def test_no_check_asks_smithery():
    for rel in ("agents/watchdog.py", "scripts/funnel_test.py"):
        src = (REPO / rel).read_text(encoding="utf-8")
        assert not re.search(r"https?://[\w.]*smithery\.ai", src), rel


def test_keys_of_the_retired_checks_leave_the_state(harness):  # noqa: F811
    """Smithery/listing was red when its check went; nothing would clear it."""
    old = {"ok": False, "since": "2026-12-21T07:00:00+00:00"}
    pathlib.Path(wd.ALERT_STATE).write_text(json.dumps(
        {"Smithery/listing": old, "Discovery/MCP↔Smithery": old, "Herald": old}))
    assert wd._state_keys() == ["Herald"]
    harness.run_at(0)
    assert not [k for k in harness.state() if "Smithery" in k]
