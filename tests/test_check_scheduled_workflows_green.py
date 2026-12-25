"""c-scheduled-workflows-green: trigger and silence (ops CONFORMANCE-ROT-1209, 23.12.2026)."""
import datetime as dt

import pytest

from scripts import check_scheduled_workflows_green as c

NOW = dt.datetime(2026, 12, 11, 4, 0, tzinfo=dt.timezone.utc)
SCHED = "on:\n  schedule:\n    - cron: '0 6 * * *'\n"
PUSH = "on:\n  push:\n    branches: [main]\n"
PATH = ".github/workflows/conformance.yml"


def lauf(stunden, conclusion):
    at = (NOW - dt.timedelta(hours=stunden)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"created_at": at, "conclusion": conclusion, "html_url": f"https://x/{stunden}"}


def run(runs, visibility="public", state="active", text=SCHED,
        repo="did-moltrust-conformance", path=PATH):
    return c.befunde(
        NOW,
        repos_fn=lambda: [{"name": repo, "visibility": visibility,
                           "archived": False, "default_branch": "main"}],
        workflows_fn=lambda _: [{"id": 1, "path": path, "state": state}],
        inhalt_fn=lambda repo, path, ref: text,
        laeufe_fn=lambda repo, wid, branch: runs)


def test_trigger_state_of_11_12_2026():
    # Red on 09.12. 20:02Z and 10.12. 22:00Z, green on 08.12.
    b, n = run([lauf(6, "failure"), lauf(32, "failure"), lauf(58, "success")])
    assert n == 1
    assert b == [f"did-moltrust-conformance:{PATH} rot seit 09.12.2026 20:00Z, 2 Laeufe, "
                 "zuletzt https://x/6"]


def test_first_red_run_is_reported_within_two_days():
    # Every hour at which the run can turn red against the daily 04:00 check.
    for stunde in range(24):
        gemeldet = next(h for h in range(stunde, stunde + 200, 24)
                        if run([lauf(h, "failure")])[0])
        assert gemeldet <= 48


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_trigger_every_red_conclusion(conclusion):
    assert len(run([lauf(13, conclusion)])[0]) == 1


def test_trigger_cancelled_run_does_not_hide_the_red_one():
    assert len(run([lauf(1, "cancelled"), lauf(13, "failure")])[0]) == 1


@pytest.mark.parametrize("runs", [
    [lauf(6, "success"), lauf(30, "failure")],                       # recovered
    [lauf(6, "failure"), lauf(30, "success")],                       # red for six hours
    [lauf(1, "failure"), lauf(2, "failure"), lauf(3, "success")],    # hourly, just red
    [lauf(20, "cancelled"), lauf(44, "success")],
    [],                                                               # never ran
])
def test_silence_runs(runs):
    assert run(runs) == ([], 1)


@pytest.mark.parametrize("kw", [
    {"visibility": "private"}, {"state": "disabled_manually"}, {"text": PUSH}, {"text": None},
])
def test_silence_not_a_scheduled_public_workflow(kw):
    assert run([lauf(48, "failure")], **kw) == ([], 0)


def test_silence_supervise_is_covered_by_c_supervise_red_named():
    red = [lauf(6, "failure"), lauf(48, "failure")]
    supervise = ".github/workflows/supervise.yml"
    assert run(red, repo="moltrust-api", path=supervise) == ([], 1)
    # Only that one file in that one repo.
    assert len(run(red, repo="moltrust-api", path=PATH)[0]) == 1
    assert len(run(red, repo="moltguard", path=supervise)[0]) == 1


class Antwort:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def test_dispatch_run_ends_the_streak(monkeypatch):
    runs = {"schedule": [lauf(20, "failure")], "workflow_dispatch": [lauf(2, "success")]}
    monkeypatch.setattr(c, "_get", lambda path, params: Antwort(
        {"total_count": 1, "workflow_runs": runs[params["event"]]}))
    assert c.rote_serie(c.laeufe("r", 1, "main")) == []


def test_short_run_list_is_unreadable(monkeypatch):
    monkeypatch.setattr(c, "_get", lambda path, params: Antwort(
        {"total_count": 5, "workflow_runs": [lauf(1, "success")]}))
    with pytest.raises(c.Unlesbar):
        c.laeufe("r", 1, "main")


def test_no_token_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(c.gh, "token", lambda: "")
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_no_schedule_found_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(c.gh, "token", lambda: "x")
    monkeypatch.setattr(c, "befunde", lambda now: ([], 0))
    assert c.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out
