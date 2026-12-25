"""A red supervise run names its checks (ops SUPERVISE-ROT-1223, 23.12.2026)."""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
NOW = dt.datetime(2026, 12, 23, 13, 0, tzinfo=dt.timezone.utc)
CHECK = "pipeline/mail_agent/status"


# ── the workflow log ──

def summary(tmp_path, doc, *args):
    p = tmp_path / "selftest.json"
    p.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    r = subprocess.run([sys.executable, str(ROOT / "ops" / "supervise_summary.py"),
                        *args, str(p)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


DOC = {"at": "x", "light": "red", "findings": [
    {"check": "b/two", "light": "red", "detail": "a detail that stays out of the log"},
    {"check": "a/one", "light": "red", "detail": "x"},
    {"check": "c/three", "light": "yellow", "detail": "x"},
    {"check": "d/four", "light": "green", "detail": "x"}]}


def test_the_red_checks_are_named_without_their_detail(tmp_path):
    assert summary(tmp_path, DOC, "--red") == "a/one, b/two\n"


@pytest.mark.parametrize("doc", ["", "{", "[]", {"light": "red"}, {"findings": [{"light": "red"}]}])
def test_an_answer_without_names_says_so(tmp_path, doc):
    assert summary(tmp_path, doc, "--red") == "no check named in the answer\n"


def test_the_failing_step_prints_the_names():
    wf = yaml.safe_load((ROOT / ".github/workflows/supervise.yml").read_text())
    step = next(s for s in wf["jobs"]["supervise"]["steps"] if s.get("name") == "Fail on red")
    assert "supervise_summary.py --red out/selftest.json" in step["run"]
    assert step["run"].rstrip().endswith("exit 1")


# Runs 49898570450 (16.12.2026) and 49971213985 (17.12.) ended "yellow (exit 1)"
# and therefore as success, three seconds after the call. The server has no row
# for either, and the runs before and after were red on dep/linkedin.

def step(tmp_path, answer, code):
    """The real step of the workflow, with an ssh that prints `answer`."""
    wf = yaml.safe_load((ROOT / ".github/workflows/supervise.yml").read_text())
    run = next(s for s in wf["jobs"]["supervise"]["steps"] if s.get("id") == "check")["run"]
    (tmp_path / "bin").mkdir()
    (tmp_path / "answer").write_text(answer)
    ssh = tmp_path / "bin" / "ssh"
    ssh.write_text(f"#!/bin/sh\ncat '{tmp_path}/answer'\nexit {code}\n")
    ssh.chmod(0o755)
    (tmp_path / "ops").symlink_to(ROOT / "ops")
    out = tmp_path / "github_output"
    r = subprocess.run(["bash", "-e", "-c", run], cwd=tmp_path, capture_output=True, text=True,
                       env={"PATH": f"{tmp_path}/bin:{os.environ['PATH']}", "GITHUB_OUTPUT": str(out),
                            "DEPLOY_SSH_KEY": "k", "DEPLOY_HOST": "h", "DEPLOY_KNOWN_HOSTS": "n",
                            "ORIGIN": "workflow:1"})
    assert r.returncode == 0, r.stderr
    return dict(z.split("=", 1) for z in out.read_text().splitlines())["light"]


@pytest.mark.parametrize("answer,code", [
    ("", 1), ("Traceback", 1), ("", 0), ('{"light": "red", "findings": []}', 1), ("[]", 1),
])
def test_an_exit_code_without_a_matching_result_is_broken(tmp_path, answer, code):
    assert step(tmp_path, answer, code) == "broken"


@pytest.mark.parametrize("light,code", [("green", 0), ("yellow", 1), ("red", 2)])
def test_a_matching_result_keeps_its_light(tmp_path, light, code):
    assert step(tmp_path, json.dumps({"light": light, "findings": []}), code) == light


# ── the invariant ──

@pytest.fixture
def c():
    from scripts import check_supervise_red
    return check_supervise_red


def lauf(stunden, *rot, gelb=(), mode="check", light=None):
    off = {k: {"light": "red", "fix": None} for k in rot}
    off.update({k: {"light": "yellow", "fix": None} for k in gelb})
    return {"at": (NOW - dt.timedelta(hours=stunden)).isoformat(), "mode": mode,
            "light": light or ("red" if rot else "green"), "offenders": off}


def pruefe(c, tmp_path, rows, bekannt=()):
    p = tmp_path / "supervision_history.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return c.befunde(c.laeufe(str(p)), set(bekannt), NOW)


def test_trigger_a_red_series_names_the_check_and_its_start(c, tmp_path):
    rows = [lauf(30), lauf(22, CHECK), lauf(9, CHECK), lauf(1, CHECK)]
    assert pruefe(c, tmp_path, rows) == [f"{CHECK} rot seit 22.12.2026 15:00Z"]


def test_trigger_a_new_red_inside_a_running_series(c, tmp_path):
    rows = [lauf(22, CHECK), lauf(9, CHECK, "source/x/y"), lauf(1, CHECK, "source/x/y")]
    assert [z.split()[0] for z in pruefe(c, tmp_path, rows)] == [CHECK, "source/x/y"]


def test_trigger_runs_without_a_result(c, tmp_path):
    rows = [lauf(9, light="broken"), lauf(1, light="broken")]
    assert pruefe(c, tmp_path, rows) == ["supervise/ergebnis rot seit 23.12.2026 04:00Z"]


def test_the_same_finding_reads_the_same_in_the_next_run(c, tmp_path):
    eins = pruefe(c, tmp_path, [lauf(12, CHECK), lauf(6, CHECK)])
    zwei = pruefe(c, tmp_path, [lauf(12, CHECK), lauf(6, CHECK), lauf(1, CHECK)])
    assert eins == zwei


@pytest.mark.parametrize("rows", [
    [lauf(9), lauf(1)],                                      # normal operation
    [lauf(9), lauf(1, CHECK)],                               # one red run
    [lauf(20, CHECK), lauf(9, CHECK), lauf(1)],              # recovered
    [lauf(20, CHECK), lauf(9), lauf(1, CHECK)],              # red again, once
    [lauf(9, "pipeline/a"), lauf(1, "pipeline/b")],          # a different check each time
    [lauf(9, gelb=[CHECK]), lauf(1, gelb=[CHECK])],          # yellow is not red
    [lauf(1.2, CHECK), lauf(1, CHECK)],                      # started twice by hand
    [lauf(9), lauf(5, CHECK, mode="heal"), lauf(1, CHECK)],  # a heal run is no second run
    [lauf(9, "dep/github"), lauf(1, "dep/github")],          # supervision.py sends it itself
])
def test_silence(c, tmp_path, rows):
    assert pruefe(c, tmp_path, rows) == []


def test_silence_a_known_deviation(c, tmp_path):
    rows = [lauf(9, "dep/x"), lauf(1, "dep/x")]
    assert len(pruefe(c, tmp_path, rows)) == 1
    assert pruefe(c, tmp_path, rows, bekannt=["dep/x"]) == []


def test_an_expired_or_milder_register_entry_does_not_silence(c, monkeypatch):
    def eintrag(name, befund, bis):
        return {"invariante": name, "befund": befund, "gruen_erwartet": bis}
    monkeypatch.setattr(c.throttle, "load_register", lambda: [
        eintrag("a", "FAIL", "2027-03-03T00:00:00Z"),
        eintrag("b", "FAIL", "2026-12-17T00:00:00Z"),
        eintrag("c", "WARN", "2027-03-03T00:00:00Z")])
    assert c.bekannte(NOW) == {"a"}


@pytest.mark.parametrize("text", [
    "", "kaputt\n", '{"mode": "check"}\n', '{"at": "gestern"}\n',
    json.dumps(lauf(31, CHECK)) + "\n"])
def test_unreadable_is_not_zero(c, tmp_path, monkeypatch, capsys, text):
    p = tmp_path / "supervision_history.jsonl"
    p.write_text(text)
    monkeypatch.setattr(c.supervision, "HISTORY", str(p))
    monkeypatch.setattr(c, "bekannte", lambda now: set())
    monkeypatch.setattr(c, "dt", FakeDt)
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_missing_history_is_unreadable(c, tmp_path):
    with pytest.raises(c.Unlesbar):
        c.laeufe(str(tmp_path / "fehlt.jsonl"))


class FakeDt:
    timedelta = dt.timedelta

    class datetime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW


def test_the_invariant_runs_this_check_and_shows_the_names(c, tmp_path):
    from scripts import selftest
    inv = yaml.safe_load((ROOT / "docs/invariants/c-supervise-red-named.yaml").read_text())
    assert "scripts/check_supervise_red.py" in inv["abfrage"]["wert"]
    assert selftest.unjudgeable(inv) is None
    out = pruefe(c, tmp_path, [lauf(9, CHECK), lauf(1, CHECK)])
    wert = "\n".join([*out, str(len(out))])
    assert selftest.judge(inv, wert)[0] is False
    assert inv["detail_aus_wert"] and CHECK in selftest.detail_aus_wert(wert)[0]
    assert selftest.judge(inv, "0")[0] is True
