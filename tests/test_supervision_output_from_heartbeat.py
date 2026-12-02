"""SUP-RED: a monthly pipeline stays green on its heartbeat after logrotate
has emptied the log. Uses the real register entries of geo_db_refresh and
finance_watch."""
import datetime
import importlib.util
import json
import pathlib

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
UTC = datetime.timezone.utc
RUN = datetime.datetime(2026, 11, 3, 4, 40, 1, tzinfo=UTC)


def _supervision():
    spec = importlib.util.spec_from_file_location(
        "supervision_supred", ROOT / "agents" / "supervision.py")
    sv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sv)
    return sv


def _declared(name):
    cfg = yaml.safe_load((ROOT / "config" / "expectations.yaml").read_text())
    return next(p for p in cfg["pipelines"] if p["name"] == name)


@pytest.fixture
def sv(monkeypatch, tmp_path):
    sv = _supervision()
    monkeypatch.setattr(sv, "BASE", str(tmp_path))
    (tmp_path / "data").mkdir()
    (tmp_path / "logs").mkdir()
    return sv


def _heartbeat(tmp_path, spec, status, when):
    (tmp_path / spec["heartbeat"]).write_text(json.dumps(
        {"timestamp": when.isoformat(), "status": status, "detail": "x"}))


def _out(findings):
    return [f for f in findings if f["check"].endswith("/output")]


@pytest.mark.parametrize("name", ["geo_db_refresh", "finance_watch"])
def test_empty_log_and_healthy_heartbeat_is_green(sv, tmp_path, name):
    spec = _declared(name)
    assert spec["output_from_heartbeat"] is True
    _heartbeat(tmp_path, spec, "ok", RUN)
    (tmp_path / spec["log"]).write_text("")  # logrotate emptied it on 2026-11-08
    now = RUN + datetime.timedelta(days=29)  # the state of 2026-12-02
    out = _out(sv.check_pipeline(spec, now))
    assert out and all(f["light"] == "green" for f in out)


def test_heartbeat_older_than_the_window_is_still_red(sv, tmp_path):
    # Schweigeprobe: the run itself is 33 days back, outside the 768 h window.
    spec = _declared("geo_db_refresh")
    _heartbeat(tmp_path, spec, "ok", RUN)
    (tmp_path / spec["log"]).write_text("")
    now = RUN + datetime.timedelta(days=33)
    out = _out(sv.check_pipeline(spec, now))
    assert any(f["light"] == "red" for f in out)


def test_a_failed_heartbeat_does_not_count_as_output(sv, tmp_path):
    spec = _declared("geo_db_refresh")
    _heartbeat(tmp_path, spec, "error", RUN)
    (tmp_path / spec["log"]).write_text("")
    now = RUN + datetime.timedelta(days=10)
    out = sv.check_pipeline(spec, now)
    assert any(f["light"] == "red" for f in out)


def test_without_the_flag_the_heartbeat_does_not_count(sv, tmp_path):
    spec = dict(_declared("geo_db_refresh"))
    spec.pop("output_from_heartbeat")
    _heartbeat(tmp_path, spec, "ok", RUN)
    (tmp_path / spec["log"]).write_text("")
    now = RUN + datetime.timedelta(days=29)
    assert sv.output_count(spec, now - datetime.timedelta(hours=768)) in (0, None)
