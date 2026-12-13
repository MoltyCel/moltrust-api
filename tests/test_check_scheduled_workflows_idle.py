"""c-scheduled-workflows-not-idle: trigger and silence (ops WF-KEEPALIVE, 05.12.2026)."""
import datetime as dt

import pytest

from scripts import check_scheduled_workflows_idle as c

NOW = dt.datetime(2026, 12, 13, 5, 0, tzinfo=dt.timezone.utc)
SCHED = "on:\n  schedule:\n    - cron: '0 6 * * *'\n"
PUSH = "on:\n  push:\n    branches: [main]\n"


def iso(days):
    return (NOW - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(world):
    """world: name -> (visibility, pushed_days, [(path, state, updated_days, text)])"""
    read = []

    def repos_fn():
        return [{"name": n, "visibility": v, "archived": False, "default_branch": "main",
                 "pushed_at": iso(p)} for n, (v, p, _) in world.items()]

    def workflows_fn(repo):
        read.append(repo)
        return [{"path": p, "state": s, "updated_at": iso(u)} for p, s, u, _ in world[repo][2]]

    def inhalt_fn(repo, path, ref):
        return next(t for p, s, u, t in world[repo][2] if p == path)

    return c.befunde(NOW, repos_fn, workflows_fn, inhalt_fn), read


W = ".github/workflows/"


def test_trigger_idle_scheduled_workflow():
    b, _ = run({"did-moltrust-conformance": ("public", 61.3, [(W + "conformance.yml", "active", 61.3, SCHED)])})
    assert len(b) == 1 and b[0].startswith("did-moltrust-conformance:.github/workflows/conformance.yml 61.3")


def test_trigger_just_past_limit():
    b, _ = run({"r": ("public", 50.1, [(W + "a.yml", "active", 90, SCHED)])})
    assert len(b) == 1


def test_silence_after_enable_resets_updated_at():
    # The state of 13.12.2026: pushed 61 days ago, enabled on 05.12.
    b, _ = run({"did-moltrust-conformance": ("public", 61.3, [(W + "conformance.yml", "active", 7.5, SCHED)])})
    assert b == []


@pytest.mark.parametrize("world", [
    {"jung": ("public", 49.9, [(W + "a.yml", "active", 200, SCHED)])},
    {"hand": ("public", 80, [(W + "a.yml", "disabled_manually", 80, SCHED)])},
    {"fork": ("public", 80, [(W + "a.yml", "disabled_fork", 80, SCHED)])},
    {"privat": ("private", 80, [(W + "a.yml", "active", 80, SCHED)])},
    {"ohne-zeitplan": ("public", 80, [(W + "a.yml", "active", 80, PUSH)])},
    {"datei-weg": ("public", 80, [(W + "a.yml", "active", 80, None)])},
])
def test_silence(world):
    b, _ = run(world)
    assert b == []


def test_recent_push_skips_workflow_listing():
    _, read = run({"aktiv": ("public", 3, [(W + "a.yml", "active", 300, SCHED)])})
    assert read == []


def test_no_token_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(c.gh, "token", lambda: "")
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_incomplete_listing_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(c.gh, "token", lambda: "x")

    def boom(now):
        raise c.Unlesbar("r: 1 von 2 Workflows gelesen")
    monkeypatch.setattr(c, "befunde", boom)
    assert c.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out
