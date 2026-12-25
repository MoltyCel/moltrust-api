"""scripts/check_api_restarts.py: each of the three checks goes red on its
finding and says UNREADABLE when it saw nothing (ops DEFEKT-NEUSTART-502-1223)."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import subprocess

import pytest
import yaml

from scripts import check_api_restarts as car

NOW = dt.datetime(2026, 12, 24, 12, 0, tzinfo=dt.timezone.utc)
ROOT = pathlib.Path(__file__).resolve().parent.parent


def row(hours_ago: float, **more) -> dict:
    at = NOW - dt.timedelta(hours=hours_ago)
    return {"ts": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "dienst": "moltrust-api",
            "sha": "a" * 40, "status": "ok", **more}


def write(tmp_path, rows) -> pathlib.Path:
    f = tmp_path / "deploy-log.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return f


QUICK = {"restart": True, "stop_ms": 100, "down_ms": 4200}


def test_quick_restarts_and_skipped_ones_are_no_finding(tmp_path):
    f = write(tmp_path, [row(3, **QUICK), row(2, restart=False), row(1, **QUICK)])
    assert car.duration(NOW, f) == []


def test_the_restart_of_23_december_is_a_finding(tmp_path):
    f = write(tmp_path, [row(2, **QUICK), row(1, restart=True, stop_ms=38000, down_ms=42000)])
    found = car.duration(NOW, f)
    assert len(found) == 1 and "42.0 s" in found[0] and "38.0 s of it stopping" in found[0]


def test_a_slow_rollback_counts_too(tmp_path):
    f = write(tmp_path, [row(1, status="rolled-back", restart=True, stop_ms=1, down_ms=26000)])
    assert len(car.duration(NOW, f)) == 1


def test_rows_from_before_the_field_are_no_finding_and_later_ones_are(tmp_path):
    f = write(tmp_path, [row(5), row(4), row(3, **QUICK)])
    assert car.duration(NOW, f) == []
    f = write(tmp_path, [row(5), row(3, **QUICK), row(1)])
    assert len(car.duration(NOW, f)) == 1


def test_a_restart_without_a_duration_is_a_finding(tmp_path):
    assert len(car.duration(NOW, write(tmp_path, [row(1, restart=True)]))) == 1


def test_a_finding_leaves_the_window_after_a_day(tmp_path):
    f = write(tmp_path, [row(25, restart=True, stop_ms=38000, down_ms=42000), row(1, **QUICK)])
    assert car.duration(NOW, f) == []


def test_other_services_and_refused_deploys_do_not_count(tmp_path):
    f = write(tmp_path, [row(3, **QUICK), row(2, dienst="moltguard"), row(1, status="refused")])
    assert car.duration(NOW, f) == []


@pytest.mark.parametrize("rows", [None, [], [{"x": 1}]])
def test_a_log_that_says_nothing_is_unreadable(tmp_path, rows):
    f = tmp_path / "absent" if rows is None else write(tmp_path, rows)
    with pytest.raises(car.Unreadable):
        car.duration(NOW, f)


@pytest.fixture()
def checkout(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*a):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(name):
        f = repo / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f.read_text() + "x\n" if f.exists() else "x\n")
        git("add", "-A")
        git("commit", "-qm", name)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    state, deployed = tmp_path / "running", tmp_path / "deployed"

    def judge(a, b):
        state.write_text(f"{a}\t2026-12-24T00:00:00Z\n")
        deployed.write_text(f"{b}\t2026-12-24T00:00:00Z\tok\n")
        return car.running(state, deployed, repo)
    return commit, judge


def test_documentation_between_running_and_deployed_is_no_finding(checkout):
    commit, judge = checkout
    a = commit("app/main.py")
    commit("CHANGELOG.md")
    b = commit("docs/invariants/x.yaml")
    assert judge(a, a) == []
    assert judge(a, b) == []


@pytest.mark.parametrize("path", ["app/main.py", "skills/a/SKILL.md", "requirements.txt"])
def test_code_that_was_deployed_and_not_started_is_a_finding(checkout, path):
    commit, judge = checkout
    a = commit("README.md")
    b = commit(path)
    found = judge(a, b)
    assert len(found) == 1 and found[0].startswith(path)


def test_an_unknown_commit_is_unreadable(checkout):
    commit, judge = checkout
    a = commit("README.md")
    for bad in ("f" * 40, "", "main"):
        with pytest.raises(car.Unreadable):
            judge(bad, a)


def proc(tmp_path, cmdline, environ) -> pathlib.Path:
    (tmp_path / "cmdline").write_text("\0".join(cmdline) + "\0")
    (tmp_path / "environ").write_text("\0".join(environ) + "\0")
    return tmp_path


UVICORN = ["python", "uvicorn", "app.main:app", "--port", "8000"]


@pytest.mark.parametrize("cmdline,environ,findings", [
    (UVICORN, [car.VARIABLE + "=10"], 0),
    (UVICORN + ["--timeout-graceful-shutdown", "10"], [], 0),
    (UVICORN + ["--timeout-graceful-shutdown=10"], [], 0),
    (UVICORN, [], 1),
    (UVICORN, [car.VARIABLE + "=60"], 1),
    (UVICORN, [car.VARIABLE + "=0"], 1),
    (UVICORN, [car.VARIABLE + "="], 1),
    (UVICORN + ["--timeout-graceful-shutdown", "60"], [car.VARIABLE + "=10"], 1),
])
def test_the_limit_is_read_from_the_process(tmp_path, cmdline, environ, findings):
    assert len(car.shutdown(proc(tmp_path, cmdline, environ))) == findings


def test_a_finding_never_prints_another_variable(tmp_path):
    out = car.shutdown(proc(tmp_path, UVICORN, ["OTHER=do-not-print", car.VARIABLE + "=99"]))
    assert "do-not-print" not in "".join(out)


def test_a_process_that_is_gone_is_unreadable(tmp_path):
    with pytest.raises(car.Unreadable):
        car.shutdown(tmp_path / "gone")


def test_the_grace_covers_a_missing_limit_and_ends(monkeypatch, capsys):
    monkeypatch.setattr(car, "shutdown", lambda: [car.NO_LIMIT])
    assert car.main(["--shutdown", "--pending-until", "2999-01-01"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("HINWEIS:") and out[-1] == "0"
    car.main(["--shutdown", "--pending-until", "2026-01-01"])
    assert capsys.readouterr().out.splitlines()[-1] == "1"
    monkeypatch.setattr(car, "shutdown", lambda: ["the limit is '60'"])
    car.main(["--shutdown", "--pending-until", "2999-01-01"])
    assert capsys.readouterr().out.splitlines()[-1] == "1"


def test_unreadable_is_not_a_number(monkeypatch, capsys):
    def gone():
        raise car.Unreadable("no main process")
    monkeypatch.setattr(car, "shutdown", gone)
    assert car.main(["--shutdown"]) == 2
    assert capsys.readouterr().out.strip() == "UNREADABLE: no main process"


@pytest.mark.parametrize("name,option", [("c-api-restart-short", "--duration"),
                                         ("c-api-runs-deployed-code", "--running"),
                                         ("c-api-shutdown-bounded", "--shutdown")])
def test_the_invariants_run_it(name, option):
    inv = yaml.safe_load((ROOT / "docs" / "invariants" / f"{name}.yaml").read_text())
    assert inv["id"] == name and f"check_api_restarts.py {option}" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
