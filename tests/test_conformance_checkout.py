"""The daily report runs the checks of did-moltrust-conformance main.

Until ops DEFEKT-CONF-CHECKOUT-1223 it ran whatever commit the clone on the
server happened to stand on. The first group goes through daily_report.run_checks
against a real clone of a real repository and is red without the update.
"""
import datetime as dt
import json
import pathlib
import subprocess
import types

import pytest
import yaml

from scripts import daily_report as dr

NOW = dt.datetime(2026, 12, 23, 18, 17, tzinfo=dt.UTC)
ROOT = pathlib.Path(__file__).resolve().parents[1]

# Stands in for tools/artefact_check.py: names its version and its environment.
TOOL = """import os
print("tool {v}")
print("secret", os.environ.get("CONF_TEST_SECRET"))
"""
OPEN = {"check": "urls-resolve", "status": "open", "why": "first text"}
BASE = {"created": "2026-10-06", "entries": {"a": OPEN, "b": OPEN}}
CLOSED = {**OPEN, "status": "closed", "closed_at": "2026-12-01T06:30:00+00:00"}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


def dump(doc):
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def push(src, version, register=None):
    (src / "tools").mkdir(exist_ok=True)
    for tool in ("artefact_check.py", "run_vectors.py"):
        (src / "tools" / tool).write_text(TOOL.format(v=version))
    if register is not None:
        (src / "deviations.json").write_text(dump(register))
    git(src, "add", "-A")
    git(src, "commit", "-qm", f"v{version}")
    git(src, "push", "-q", "origin", "HEAD:main")
    return git(src, "rev-parse", "HEAD")


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote, src, clone = tmp_path / "remote.git", tmp_path / "src", tmp_path / "clone"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
    git(src, "remote", "add", "origin", str(remote))
    first = push(src, 1, BASE)
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    monkeypatch.setattr(dr, "CONFORMANCE", clone)
    monkeypatch.setattr(dr, "DOWNLOADS", tmp_path)
    state, backups = tmp_path / "st" / "state.json", tmp_path / "st" / "register"
    if hasattr(dr, "conformance_checkout"):
        monkeypatch.setattr(dr.conformance_checkout, "STATE", state)
        monkeypatch.setattr(dr.conformance_checkout, "BACKUPS", backups)
    return types.SimpleNamespace(remote=remote, src=src, clone=clone, first=first,
                                 state=state, backups=backups)


def outputs():
    return {name: (code, text) for name, code, text in dr.run_checks()}


def head(env):
    return git(env.clone, "rev-parse", "HEAD")


def register(env):
    return json.loads((env.clone / "deviations.json").read_text())


# --- the finding, through the report's own entry point ----------------------

def test_the_report_runs_the_checks_main_has(env):
    new = push(env.src, 2)
    out = outputs()
    assert "tool 2" in out["artefact-check"][1]
    assert "tool 2" in out["did-conformance"][1]
    assert head(env) == new


def test_the_detail_file_names_the_commit(env, tmp_path):
    new = push(env.src, 2)
    dr.write_detail(NOW, dr.run_checks(), tmp_path / "detail.md")
    assert new in (tmp_path / "detail.md").read_text()


def test_the_checks_get_only_the_variables_they_read(env, monkeypatch):
    monkeypatch.setenv("CONF_TEST_SECRET", "s3cret")
    assert "secret None" in outputs()["artefact-check"][1]


# --- what the server wrote into deviations.json stays ------------------------

def test_an_entry_closed_on_the_server_stays_closed(env):
    (env.clone / "deviations.json").write_text(
        dump({**BASE, "entries": {"a": CLOSED, "b": OPEN}}))
    ours = (env.clone / "deviations.json").read_text()
    changed_b = {**OPEN, "why": "second text"}
    new = push(env.src, 2, {**BASE, "entries": {"a": OPEN, "b": changed_b, "c": OPEN}})
    assert "tool 2" in outputs()["artefact-check"][1]
    assert head(env) == new
    assert register(env)["entries"] == {"a": CLOSED, "b": changed_b, "c": OPEN}
    assert [p.read_text() for p in env.backups.iterdir()] == [ours]


def test_a_change_main_took_over_leaves_a_clean_checkout(env):
    doc = {**BASE, "entries": {"a": CLOSED, "b": OPEN}}
    (env.clone / "deviations.json").write_text(dump(doc))
    push(env.src, 2, doc)
    outputs()
    assert git(env.clone, "status", "--porcelain") == ""


def test_without_a_new_commit_the_register_is_not_touched(env):
    text = dump({**BASE, "entries": {"a": CLOSED, "b": OPEN}})
    (env.clone / "deviations.json").write_text(text)
    outputs()
    assert (env.clone / "deviations.json").read_text() == text
    assert not env.backups.exists()


@pytest.mark.parametrize("ours,theirs,want", [
    ({"s": "closed", "w": "1"}, {"s": "open", "w": "2"}, {"s": "closed", "w": "2"}),
    ({"s": "x", "w": "1"}, {"s": "y", "w": "1"}, {"s": "y", "w": "1"}),
    ({"w": "1"}, {"s": "open", "w": "2"}, {"w": "2"}),
    ({"s": "open", "w": "1", "n": 1}, {"s": "open", "w": "2"}, {"s": "open", "w": "2", "n": 1}),
])
def test_merge_is_per_field_and_main_wins_a_conflict(ours, theirs, want):
    from scripts.conformance_checkout import merge3
    assert merge3({"s": "open", "w": "1"}, ours, theirs) == want


# --- somebody's work is not discarded, a failure is named --------------------

def test_a_tool_changed_by_hand_stops_the_update(env):
    (env.clone / "tools" / "artefact_check.py").write_text("print('by hand')\n")
    push(env.src, 2)
    out = outputs()
    assert head(env) == env.first and "by hand" in out["artefact-check"][1]
    code, line = out["conformance-checkout"]
    assert code == 1 and "tools/artefact_check.py" in line


def test_a_local_commit_stops_the_update(env):
    git(env.clone, "commit", "-q", "--allow-empty", "-m", "local")
    local = head(env)
    push(env.src, 2)
    code, line = outputs()["conformance-checkout"]
    assert head(env) == local and code == 1 and "nicht auf main" in line


def test_an_unreadable_register_stops_the_update_and_stays(env):
    (env.clone / "deviations.json").write_text("{ half a file")
    push(env.src, 2)
    assert outputs()["conformance-checkout"][0] == 1
    assert head(env) == env.first
    assert (env.clone / "deviations.json").read_text() == "{ half a file"


def test_a_failed_fast_forward_puts_the_register_back(env):
    text = dump({**BASE, "entries": {"a": CLOSED, "b": OPEN}})
    (env.clone / "deviations.json").write_text(text)
    (env.clone / "extra.txt").write_text("untracked, and main brings the same name\n")
    (env.src / "extra.txt").write_text("from main\n")
    push(env.src, 2)
    assert outputs()["conformance-checkout"][0] == 1
    assert head(env) == env.first
    assert (env.clone / "deviations.json").read_text() == text


def test_a_failed_fetch_runs_the_last_state_and_says_so(env):
    env.remote.rename(env.remote.with_name("gone"))
    out = outputs()
    assert "tool 1" in out["artefact-check"][1]
    assert out["conformance-checkout"][0] == 1
    assert out["conformance-checkout"][1].startswith("nicht aktualisiert, git fetch")


def test_a_credential_in_the_remote_url_is_not_reported():
    from scripts.conformance_checkout import _reason
    line = _reason("warning: x\nfatal: unable to access 'https://u:geheim@example.org/x': 403\n")
    assert line == "fatal: unable to access 'https://example.org/x': 403"


# --- the guard: trigger and silence ------------------------------------------

def check(env, hours=0.0):
    from scripts import conformance_checkout as cc
    return cc.problems(env.clone, env.state, NOW + dt.timedelta(hours=hours))


def updated(env):
    from scripts import conformance_checkout as cc
    return cc.update(env.clone, env.state, env.backups, NOW)


def test_guard_is_silent_on_main_with_a_changed_register(env):
    (env.clone / "deviations.json").write_text(dump({"entries": {}}))
    assert check(env) == []


def test_guard_is_silent_while_the_next_hourly_run_is_due(env):
    updated(env)
    push(env.src, 2)
    assert check(env, 3) == []


def test_guard_reports_a_clone_that_stopped_following_main(env):
    updated(env)
    new = push(env.src, 2)
    found = check(env, 3.1)
    assert len(found) == 1 and env.first[:12] in found[0] and new[:12] in found[0]


def test_guard_reports_a_clone_nothing_ever_updated(env):
    """The state this job found: no update, and main has moved on."""
    push(env.src, 2)
    assert "zuletzt aktuell nie" in check(env)[0]


def test_guard_reports_a_changed_tool(env):
    (env.clone / "tools" / "artefact_check.py").write_text("print('by hand')\n")
    assert check(env) == ["tools/artefact_check.py im Checkout von Hand geändert"]


def test_guard_command_prints_the_count_last(env, monkeypatch, capsys):
    from scripts import conformance_checkout as cc
    monkeypatch.setattr(cc, "CHECKOUT", env.clone)
    assert cc.main(["--check"]) == 0
    assert capsys.readouterr().out == "0\n"
    push(env.src, 2)
    assert cc.main(["--check"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and lines[-1] == "1"


def test_guard_says_unreadable_without_a_remote(env, monkeypatch, capsys):
    from scripts import conformance_checkout as cc
    monkeypatch.setattr(cc, "CHECKOUT", env.clone)
    env.remote.rename(env.remote.with_name("gone"))
    assert cc.main(["--check"]) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: git ls-remote")


def test_the_invariant_runs_the_guard():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-conformance-checkout-current.yaml").read_text())
    assert "scripts/conformance_checkout.py --check" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
