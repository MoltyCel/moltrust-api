"""The weekly log rotation makes no pipeline red (ops SUPERVISE-ROT-1223).

logrotate empties logs/*.log on Sundays at 04:00 UTC. In December 2026 supervise
then read syndicate_evergreen red until its next run on Tuesday 09:00,
dauerrunde_woche until Monday 06:00 and traffic_monitor until Sunday 18:00.
The times and the register blocks below are the real ones.
"""
import datetime
import importlib.util
import json
import os
import pathlib

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
UTC = datetime.timezone.utc
ROTATION = datetime.datetime(2026, 12, 20, 4, 0, 1, tzinfo=UTC)   # a Sunday
SUNDAY = datetime.datetime(2026, 12, 20, 11, 22, tzinfo=UTC)      # run 50618625084
CFG = yaml.safe_load((ROOT / "config" / "expectations.yaml").read_text())
SPEC = {p["name"]: p for p in CFG["pipelines"]}


@pytest.fixture
def sv(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "supervision_rotation", ROOT / "agents" / "supervision.py")
    sv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sv)
    monkeypatch.setattr(sv, "BASE", str(tmp_path))
    (tmp_path / "data").mkdir()
    (tmp_path / "logs").mkdir()
    return sv


def at(*a):
    return datetime.datetime(2026, 12, *a, tzinfo=UTC)


def write(path, text, when):
    path.write_text(text)
    os.utime(path, (when.timestamp(), when.timestamp()))


def rotate(tmp_path, name, before, after="", last=ROTATION):
    """copytruncate with dateext: the copy and the emptied file carry the same time."""
    write(tmp_path / "logs" / f"{name}-20261220", before, ROTATION)
    write(tmp_path / "logs" / name, after, last)


def evergreen(when):
    s = f"[{when:%Y-%m-%dT%H:%M:%S}] INFO: "
    return f"{s}EVERGREEN — {when:%Y-%m-%d %H:%M} UTC\n{s}Bluesky: at://x\n"


def traffic(*runs):
    return "".join(f"[{r:%Y-%m-%d %H:%M:%S}] Traffic Monitor v3 starting\n"
                   "  Active external callers (>10 reqs/24h): 7\n" for r in runs)


def lights(sv, name, now):
    return {f["check"]: f["light"] for f in sv.check_pipeline(SPEC[name], now)}


def red(sv, name, now):
    return sorted(k for k, v in lights(sv, name, now).items() if v != "green")


# ── the rotation, with every run on time ──

def test_evergreen_stays_green_until_its_next_run(sv, tmp_path):
    rotate(tmp_path, "syndicate.log", evergreen(at(17, 9, 0, 1)))
    for now in (SUNDAY, at(22, 4, 50)):                 # runs 50618625084 and 50975511851
        assert red(sv, "syndicate_evergreen", now) == []


def test_traffic_monitor_counts_the_run_before_the_rotation(sv, tmp_path):
    rotate(tmp_path, "traffic_monitor.log", traffic(at(19, 7, 0, 1), at(19, 18, 0, 1)),
           traffic(at(20, 7, 0, 1)), at(20, 7, 0, 9))
    assert red(sv, "traffic_monitor", SUNDAY) == []


def test_traffic_monitor_is_green_between_the_rotation_and_the_first_run(sv, tmp_path):
    rotate(tmp_path, "traffic_monitor.log", traffic(at(19, 7, 0, 1), at(19, 18, 0, 1)))
    assert red(sv, "traffic_monitor", at(20, 5, 0)) == []


def test_dauerrunde_counts_its_heartbeat(sv, tmp_path):
    spec = SPEC["dauerrunde_woche"]
    rotate(tmp_path, "dauerrunde.log", "")
    (tmp_path / spec["heartbeat"]).write_text(json.dumps(
        {"timestamp": at(14, 6, 0, 9).isoformat(), "status": "ok", "detail": "x"}))
    assert red(sv, "dauerrunde_woche", at(21, 3, 5)) == []       # run 50718606198


# ── silence probe: a run that did not happen is still found ──

def test_an_evergreen_that_stopped_is_found(sv, tmp_path):
    rotate(tmp_path, "syndicate.log", evergreen(at(10, 9, 0, 1)))
    assert red(sv, "syndicate_evergreen", SUNDAY) == [
        "pipeline/syndicate_evergreen", "pipeline/syndicate_evergreen/output"]


def test_a_missed_traffic_run_is_found(sv, tmp_path):
    rotate(tmp_path, "traffic_monitor.log", traffic(at(19, 7, 0, 1)),
           traffic(at(20, 7, 0, 1)), at(20, 7, 0, 9))
    assert red(sv, "traffic_monitor", SUNDAY) == ["pipeline/traffic_monitor/output"]


def test_the_rotation_itself_is_no_run(sv, tmp_path):
    # copytruncate stamps the emptied file; a job that died on Friday must not
    # look alive because of it.
    rotate(tmp_path, "traffic_monitor.log", traffic(at(18, 7, 0, 1), at(18, 18, 0, 1)))
    assert red(sv, "traffic_monitor", at(20, 5, 0)) == [
        "pipeline/traffic_monitor", "pipeline/traffic_monitor/output"]


def test_a_failed_dauerrunde_is_found(sv, tmp_path):
    spec = SPEC["dauerrunde_woche"]
    rotate(tmp_path, "dauerrunde.log", "")
    (tmp_path / spec["heartbeat"]).write_text(json.dumps(
        {"timestamp": at(14, 6, 0, 9).isoformat(), "status": "fehler", "detail": "x"}))
    assert "pipeline/dauerrunde_woche/status" in red(sv, "dauerrunde_woche", SUNDAY)


def test_a_missing_log_is_still_an_error(sv):
    assert lights(sv, "traffic_monitor", SUNDAY) == {"pipeline/traffic_monitor": "red"}


# ── the class: a weekly or rarer pipeline needs evidence that outlives the log ──

def test_no_long_window_hangs_on_a_heartbeat_pipelines_log():
    offen = [p["name"] for p in CFG["pipelines"]
             if p.get("evidence") == "heartbeat" and not p.get("output_from_heartbeat")
             and any(w["window_hours"] >= 168 for w in p.get("min_output") or [])]
    assert offen == []


# ── the cost band of a paused pipeline ──

def test_a_paused_pipeline_is_not_below_its_cost_band(sv, monkeypatch):
    from agents import x_meter
    spec = {"pipelines": [SPEC["reply_radar"]]}
    monkeypatch.setattr(x_meter, "spend", lambda *a: {
        "usd": 0.0, "posts": 0, "users": 0, "writes": 0})
    monkeypatch.setattr(x_meter, "posting_paused", lambda *a: "x_paused_by_lars")
    monkeypatch.setattr(sv, "flag_disagrees", lambda usd: False)
    now = at(23, 22, 24)
    assert {f["check"]: f["light"] for f in sv.check_costs(now, spec)
            }["cost/reply_radar"] == "green"
    monkeypatch.setattr(sv, "source_spend", lambda sources, now: 99.0)
    assert {f["check"]: f["light"] for f in sv.check_costs(now, spec)
            }["cost/reply_radar"] == "yellow"
    monkeypatch.setattr(sv, "source_spend", lambda sources, now: 0.0)
    monkeypatch.setattr(x_meter, "posting_paused", lambda *a: None)
    assert {f["check"]: f["light"] for f in sv.check_costs(now, spec)
            }["cost/reply_radar"] == "yellow"
