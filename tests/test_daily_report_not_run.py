"""A check that did not run is not a check that found nothing.

Until ops DEFEKT-BERICHT-EXIT2-1223 the daily report counted a check as failed
only when it had no exit code. Both checks end with 2 when they cannot reach
their target, Python ends with 2 on a missing script and with 1 on a traceback,
and none of these prints a deviation: the report said "nichts Neues".

The checks here are real processes, so the exit codes are the real ones.
"""
import datetime as dt
import json
import os
import pathlib
import sys

import pytest
import yaml

from scripts import daily_report as dr

NOW = dt.datetime(2026, 12, 23, 6, 30, tzinfo=dt.UTC)
FIRST_URGENT = dt.datetime(2026, 12, 23, 9, 17, tzinfo=dt.UTC)
ROOT = pathlib.Path(__file__).resolve().parents[1]

CLEAN = "print('Abweichungen: 15 gesamt, 0 neu, 0 verschwunden')\n"
VECTORS = "print('Vektoren: 40   gehalten 30   neu abweichend 0')\n"
FOUND = ("import sys\nprint('  NEU  urls-resolve: URL named publicly answers 404: "
         "https://moltrust.ch/x')\nsys.exit(1)\n")
GONE = ("import sys\nprint('  WEG  urls-resolve::URL named publicly answers 404: "
        "https://moltrust.ch/x')\nsys.exit(1)\n")
# What artefact_check.py and run_vectors.py do without their target.
ABORT = ("import sys\nprint('Lauf nicht durchfuehrbar: https://api.moltrust.ch/.well-known/"
         "did.json answered None', file=sys.stderr)\nsys.exit(2)\n")
CRASH = "import json\njson.loads('<html>')\n"
KILLED = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    scripts = {"artefact-check": tmp_path / "a.py", "did-conformance": tmp_path / "v.py"}
    scripts["artefact-check"].write_text(CLEAN)
    scripts["did-conformance"].write_text(VECTORS)
    monkeypatch.setattr(dr, "checks",
                        lambda: [(n, [sys.executable, str(p)]) for n, p in scripts.items()])
    monkeypatch.setattr(dr.conformance_checkout, "update", lambda repo: box["update"])
    monkeypatch.setattr(dr.notify, "letzter_grund", lambda: "")
    sent = []

    def send(text, **k):
        sent.append(text)
        return box["deliver"]

    box = {"update": (True, "Stand abc, gleich main"), "deliver": True, "sent": sent,
           "state": tmp_path / "state.json", "dir": tmp_path}

    def artefact(body):
        if body is None:
            scripts["artefact-check"].unlink()
        else:
            scripts["artefact-check"].write_text(body)

    def run(argv, now):
        return dr.main(argv, now=now, send=send, state_path=box["state"], detail_dir=tmp_path,
                       pending=lambda: [], merges=lambda now: "Letzte 24 Stunden: nichts.")

    box["artefact"] = artefact
    box["daily"] = lambda now=NOW: run([], now)
    box["urgent"] = lambda hour: run(["--urgent"], FIRST_URGENT + dt.timedelta(hours=hour))
    return box


def short(env, day="2026-12-23"):
    body = (env["dir"] / f"daily-report-{day}.md").read_text()
    return body.rsplit(dr.FILED_HEADING + "\n\n", 1)[1]


NOT_RUN = {"exit 2": ABORT, "missing script": None, "traceback": CRASH, "killed": KILLED}


# --- the finding ------------------------------------------------------------

@pytest.mark.parametrize("body", NOT_RUN.values(), ids=NOT_RUN.keys())
def test_the_daily_report_says_a_check_did_not_run(env, body):
    env["artefact"](body)
    env["daily"]()
    text = short(env)
    assert "eine Prüfung lief nicht durch." in text.splitlines()[1]
    assert "Der Abgleich unserer veröffentlichten Dokumente ist nicht durchgelaufen (" in text
    assert "nichts Neues" not in text


def test_the_sentence_carries_the_reason_the_check_gave(env):
    env["artefact"](ABORT)
    env["daily"]()
    assert "did.json answered None" in short(env)


@pytest.mark.parametrize("body,head", [(CLEAN, "nichts Neues."), (FOUND, "eine Abweichung."),
                                       (GONE, "eine Abweichung behoben.")])
def test_a_check_that_ran_is_not_called_failed(env, body, head):
    """Exit 1 with a named deviation is the normal answer of both checks."""
    env["artefact"](body)
    env["daily"]()
    text = short(env)
    assert text.splitlines()[1].endswith(head) and "nicht durch" not in text


def test_a_clone_that_was_not_updated_is_not_a_failed_check(env):
    """Its row has code 1 and no deviation; the checks ran, and
    c-conformance-checkout-current reports the clone."""
    env["update"] = (False, "nicht aktualisiert, git fetch: fatal: x")
    env["daily"]()
    assert short(env).splitlines()[1].endswith("nichts Neues.")


# --- a short network failure stays quiet ------------------------------------

def test_an_outage_is_said_once_from_the_third_hourly_run(env):
    env["artefact"](ABORT)
    counts = []
    for hour in range(6):
        assert env["urgent"](hour) == 0
        counts.append(len(env["sent"]))
    assert counts == [0, 0, 1, 1, 1, 1]
    assert "ist nicht durchgelaufen" in env["sent"][0]


def test_a_flapping_network_sends_nothing(env):
    for hour in range(12):
        env["artefact"](CLEAN if hour % 3 == 2 else ABORT)
        env["urgent"](hour)
    assert env["sent"] == []


def test_a_held_back_failure_is_in_the_log(env, capsys):
    env["artefact"](ABORT)
    env["urgent"](0)
    out = capsys.readouterr().out
    assert "artefact-check" in out and "nicht durchgelaufen" in out


def test_a_known_deviation_is_not_said_again_after_an_outage(env):
    """A run that did not look says nothing about whether the deviation stands."""
    env["artefact"](FOUND)
    env["urgent"](0)
    env["artefact"](ABORT)
    env["urgent"](1)
    env["artefact"](FOUND)
    env["urgent"](2)
    assert len(env["sent"]) == 1


def test_an_outage_the_daily_slot_only_filed_still_reaches_alerts(env):
    env["artefact"](ABORT)
    env["daily"]()
    assert env["sent"] == []
    for hour in range(3):
        env["urgent"](hour)
    assert len(env["sent"]) == 1


def test_an_undelivered_failure_is_tried_again(env):
    env["artefact"](ABORT)
    env["deliver"] = False
    for hour in range(3):
        env["urgent"](hour)
    env["deliver"] = True
    env["urgent"](3)
    env["urgent"](4)
    assert len(env["sent"]) == 2


def test_the_count_starts_again_after_a_run(env):
    env["artefact"](ABORT)
    env["urgent"](0)
    env["urgent"](1)
    env["artefact"](CLEAN)
    env["urgent"](2)
    assert json.loads(env["state"].read_text())["nicht_gelaufen"] == {}


# --- the guard: trigger and silence -----------------------------------------

def guard(folder, now=NOW):
    from scripts import check_report_checks_complete as g
    return g.problems(folder, now)


def result(folder, name, hours):
    p = folder / name
    p.write_text("x")
    at = (NOW - dt.timedelta(hours=hours)).timestamp()
    os.utime(p, (at, at))


def test_guard_is_silent_in_normal_operation_and_after_two_missed_runs(tmp_path):
    # An hourly run writes both. The oldest a result gets is the interval plus
    # the 15 minutes the first check may take: 1 h 15, and 3 h 15 with two missed.
    for age in (0.0, 1.25, 3.25):
        result(tmp_path, "artefact-check-2026-12-23.md", age)
        result(tmp_path, "did-conformance-run.json", age)
        assert guard(tmp_path) == [], age


def test_guard_reports_a_check_that_stopped_completing(tmp_path):
    result(tmp_path, "artefact-check-2026-12-22.md", 9)
    result(tmp_path, "artefact-check-2026-12-23.md", 4.1)
    result(tmp_path, "did-conformance-run.json", 0.5)
    found = guard(tmp_path)
    assert len(found) == 1 and "artefact-check" in found[0] and "2026-12-23T02:24" in found[0]


def test_guard_reports_a_check_without_any_result(tmp_path):
    result(tmp_path, "artefact-check-2026-12-23.md", 0.5)
    found = guard(tmp_path)
    assert len(found) == 1 and "did-conformance" in found[0] and "nie" in found[0]


def test_guard_command_prints_the_count_last(tmp_path, monkeypatch, capsys):
    from scripts import check_report_checks_complete as g
    monkeypatch.setattr(g, "FOLDER", tmp_path)
    assert g.main() == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3 and lines[-1] == "2"


def test_guard_says_unreadable_without_the_folder(tmp_path, monkeypatch, capsys):
    from scripts import check_report_checks_complete as g
    monkeypatch.setattr(g, "FOLDER", tmp_path / "gone")
    assert g.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_guard_watches_every_check_of_the_report():
    from scripts import check_report_checks_complete as g
    assert set(g.EVIDENCE) == {name for name, _cmd in dr.checks()} == set(dr.CHECK_NAMES)


def test_the_invariant_runs_the_guard():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-report-checks-complete.yaml").read_text())
    assert "scripts/check_report_checks_complete.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
