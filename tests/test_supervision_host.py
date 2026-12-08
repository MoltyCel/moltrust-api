"""A pipeline block for another machine is not checked on the server.

ops REDTEAM-1 K6: the weekly red-team run lives on the Mac (host: mac). The
server cannot read its heartbeat and would report it missing every hour.
Firing case: the same block without host is checked and goes red on the
missing file. Silence case: with host: mac, no finding at all.
"""
import datetime

import yaml

from agents import supervision


def _families(tmp_path, block):
    p = tmp_path / "exp.yaml"
    p.write_text(yaml.safe_dump({"version": 1, "pipelines": [block]}))
    now = datetime.datetime(2026, 12, 14, 12, 0, tzinfo=datetime.timezone.utc)
    return [f for f in supervision.families(now, str(p)) if f["check"].startswith("pipeline/")]


BLOCK = {"name": "rt_probe", "evidence": "heartbeat", "heartbeat": "ops/logs/does-not-exist.json",
         "ok_status": ["ok"], "max_silence_minutes": 60, "min_output": [], "silence_ok": {}}


def test_block_without_host_is_checked(tmp_path):
    found = _families(tmp_path, dict(BLOCK))
    assert found and found[0]["check"] == "pipeline/rt_probe"


def test_block_for_mac_is_skipped(tmp_path):
    assert _families(tmp_path, dict(BLOCK, host="mac")) == []


def test_register_block_redteam_weekly_is_for_mac():
    spec = yaml.safe_load(open(supervision.EXPECTATIONS))
    rt = [p for p in spec["pipelines"] if p["name"] == "redteam_weekly"]
    assert rt and rt[0]["host"] == "mac" and "cron" not in rt[0]
