"""scripts/check_glama_listing.py: red when nothing was read, quiet otherwise."""

import pytest

from scripts import check_glama_listing as chk

READ = {"ok": True, "detail": "48 tools indexed (package == listing)"}
DRIFT = {"ok": False, "detail": "the package declares 49 tools, Glama has indexed 48"}
BLIND = {"ok": True, "unverifiable": True, "detail": "no indexed tools found"}


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(*verdicts):
        left = list(verdicts)
        monkeypatch.setattr(chk.watchdog, "_check_glama", lambda live: left.pop(0))
        code = chk.main(pause=0)
        assert not left, "asked less often than expected"
        return code, capsys.readouterr().out
    return _run


def test_a_page_that_was_read_is_quiet(run):
    code, out = run(READ)
    assert code == 0
    assert out.splitlines()[-1] == "GLAMA LISTING READABLE"


def test_a_page_without_tools_is_unreadable_twice(run):
    code, out = run(BLIND, BLIND)
    assert code == 2
    assert "GLAMA LISTING READABLE" not in out
    assert "no indexed tools found" in out


def test_one_failed_request_is_not_a_finding(run):
    code, out = run(BLIND, READ)
    assert code == 0, out


def test_drift_is_left_to_the_weekly_check(run):
    code, out = run(DRIFT)
    assert code == 0
    assert "HINWEIS: the package declares 49" in out


def test_an_unverifiable_verdict_with_ok_none_is_unreadable_too(run):
    """#1334 turns ok True into None for what was not read."""
    code, _ = run({**BLIND, "ok": None}, {**BLIND, "ok": None})
    assert code == 2
