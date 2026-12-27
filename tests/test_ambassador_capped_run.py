"""A run that may not comment any more is still a run (ops DEFEKT-MOLTBOOK-BOTSCHAFTER-1224).

On 24.12.2026 the ambassador posted its sixth comment at 13:00 UTC, the daily
cap. From 13:30 on every run ended right after "Comment gate: daily cap reached
(6/6)" and wrote no "Run done" line. ThreadWatch counts only that line, so its
18:00 run told Lars that the agent had not run for four hours.

The run is exercised with every network call replaced; nothing is posted. The
lines it logs are then read by the real ThreadWatch probe and the real check.
"""
import logging
import pathlib
import sys
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("yaml")
pytest.importorskip("requests")

ROOT = pathlib.Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "agents"), str(ROOT / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import ambassador  # noqa: E402
import ambassador_outcome_check as check  # noqa: E402
from tests.fixtures.social_open import social_writers_open  # noqa: E402,F401  (autouse)

_saved_argv = sys.argv
sys.argv = ["threadwatch"]  # module runs argparse.parse_args() at import
try:
    import threadwatch as TW  # noqa: E402
finally:
    sys.argv = _saved_argv

LAST_COMMENT = datetime(2026, 12, 24, 13, 0, 30, tzinfo=timezone.utc)
WATCH = datetime(2026, 12, 24, 18, 0, 0, tzinfo=timezone.utc)
CAPPED = "daily cap reached (6/6)"


def _line(t, msg, level="INFO"):
    return f"[{t:%Y-%m-%dT%H:%M:%S}] {level}: {msg}\n"


def _run_lines(t, records):
    """One run as the cron log carries it, around the records cmd_run logged."""
    return ([_line(t, "MOLTRUST AMBASSADOR — run")]
            + [_line(t + timedelta(seconds=1), r.getMessage(), r.levelname) for r in records]
            + [_line(t + timedelta(seconds=2), "Done.")])


def _probe(tmp_path, lines, now=WATCH):
    log = tmp_path / "ambassador.log"
    log.write_text("".join(lines))
    return TW.probe_moltbook_logs({"agent_health": {
        "agent_stale_hours": 24,
        "moltbook_logs": {"ambassador": str(log)},
        "reply_agents": ["ambassador"],
        "reply_watch": {"normal_reply_minutes": 30, "wait_hours": 6, "run_stale_hours": 3},
    }}, now)


@pytest.fixture
def gate_closed(monkeypatch, caplog):
    """cmd_run against a gate that allows no comment; returns what it logged."""
    def fail(*a, **k):
        pytest.fail("a run without room reached Moltbook or the model")

    monkeypatch.setattr(ambassador, "read_surface", fail)
    monkeypatch.setattr(ambassador, "generate_reply", fail)
    monkeypatch.setattr(ambassador.notify, "send_telegram", lambda *a, **k: True)
    monkeypatch.setattr(ambassador, "DRY_RUN", False)

    def go(why=CAPPED, mode="ok"):
        monkeypatch.setattr(ambassador.comment_gate, "run_allowance",
                            lambda state, key: (0, why, {"mode": mode}))
        caplog.clear()
        caplog.set_level(logging.INFO, logger="ambassador")
        ambassador.cmd_run({"seen_comments": {}, "replies_posted": 0})
        return [r for r in caplog.records if r.name == "ambassador"]
    return go


def _afternoon(records):
    """The run of 13:00 that replied, then one capped run every 30 minutes."""
    lines = [_line(LAST_COMMENT, "MOLTRUST AMBASSADOR — run"),
             _line(LAST_COMMENT, "Run done: 1 replies, 0 rate-limited, 0 low-effort, "
                                 "0 off-topic, 0 gate"),
             _line(LAST_COMMENT, "Done.")]
    t = LAST_COMMENT.replace(minute=30, second=3)
    while t < WATCH:
        lines += _run_lines(t, records)
        t += timedelta(minutes=30)
    return lines


def test_capped_afternoon_of_24_december_is_no_stall(gate_closed, tmp_path):
    out = _probe(tmp_path, _afternoon(gate_closed()))
    assert out["flags"] == [] and out["stalls"] == {}


def test_an_agent_that_stops_after_the_cap_still_fires(gate_closed, tmp_path):
    # The cap must not hide a real stop: last capped run 13:30, watch at 18:00.
    lines = _afternoon([])[:3] + _run_lines(
        LAST_COMMENT.replace(minute=30, second=3), gate_closed())
    out = _probe(tmp_path, lines)
    assert out["flags"] == ["ambassador: seit 4 Stunden kein Lauf"]
    assert out["stalls"]["ambassador"]["kind"] == "run"


@pytest.mark.parametrize("why, mode", [
    (CAPPED, "ok"),
    ("31.0 % of our last 40 comments are marked spam (limit 25.0 %)", "blocked"),
    ("Moltbook's own comment list could not be read — not commenting blind", "unreadable"),
])
def test_a_closed_gate_ends_the_run_with_its_reason(gate_closed, why, mode):
    done = [r.getMessage() for r in gate_closed(why, mode)
            if r.getMessage().startswith("Run done:")]
    assert done == [f"Run done: 0 replies; gate closed: {why}"]


# --- the guard: c-ambassador-no-silent-run ------------------------------------

T = datetime(2026, 12, 24, 13, 30, 3, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 24, 14, 0, 0, tzinfo=timezone.utc)


def test_check_reports_a_run_that_ends_without_a_closing_line():
    lines = [_line(T, "MOLTRUST AMBASSADOR — run"),
             _line(T, f"Comment gate: {CAPPED}"),
             _line(T, "Done.")]
    assert check.silent_runs(lines, NOW, 1) == (1, 1)


def test_check_accepts_the_capped_run_as_it_logs_now(gate_closed):
    assert check.silent_runs(_run_lines(T, gate_closed()), NOW, 1) == (0, 1)


def test_check_accepts_a_run_that_names_an_empty_surface():
    # cmd_run says "No posts found" and ends. ThreadWatch still reports it when
    # it lasts three hours; a single empty read is not a finding of this check.
    lines = [_line(T, "MOLTRUST AMBASSADOR — run"),
             _line(T, "No posts found"), _line(T, "Done.")]
    assert check.silent_runs(lines, NOW, 1) == (0, 1)


def test_check_does_not_judge_a_run_that_is_still_going():
    lines = [_line(NOW - timedelta(minutes=2), "MOLTRUST AMBASSADOR — run")]
    assert check.silent_runs(lines, NOW, 1) == (0, 0)
