"""The events feed: where the scan writes, and the judge of c-events-feed-fresh."""
import datetime as dt
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

import pytest
import yaml

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_events_feed", _ROOT / "scripts" / "check_events_feed.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 25, 7, 0, tzinfo=dt.timezone.utc)

# A home directory of its own, and Polymarket with one event of three markets.
SCAN = """
import importlib.util, sys
import httpx
EVENT = {"slug": "e", "title": "E", "volume": 200000, "markets": [{}, {}, {}], "endDate": "2999-01-01T00:00:00Z"}
httpx.get = lambda url, **k: httpx.Response(200, json=[EVENT] if "closed=false" in url else [],
                                            request=httpx.Request("GET", url))
spec = importlib.util.spec_from_file_location("moltguard_agent", sys.argv[1])
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)
agent.cmd_scan_events()
"""


def test_the_scan_writes_into_the_directory_of_moltguard(tmp_path):
    (tmp_path / "moltguard" / "data").mkdir(parents=True)
    r = subprocess.run([sys.executable, "-c", SCAN, str(_ROOT / "agents" / "moltguard.py")],
                       capture_output=True, text=True, timeout=60, env={**os.environ, "HOME": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    written = [str(p.relative_to(tmp_path)) for p in tmp_path.rglob("moltguard_events.json")]
    assert written == ["moltguard/data/moltguard_events.json"]
    feed = json.loads((tmp_path / written[0]).read_text())
    assert feed["total_events_scanned"] == 1 and [e["slug"] for e in feed["events"]] == ["e"]


def run(status, body, capsys):
    code = check.main(asker=lambda: (status, body if isinstance(body, str) else json.dumps(body)), now=NOW)
    return code, capsys.readouterr().out.strip()


def test_the_answer_of_24_december_is_red(capsys):
    code, out = run(404, {"error": "no_data", "message": "Events scan has not run yet"}, capsys)
    assert code == 1
    assert out.startswith("EVENTS STALE: HTTP 404 no_data")


@pytest.mark.parametrize("last_scan", ["2026-12-25T06:30:41.500000+00:00", "2026-12-24T18:01:00Z"])
def test_a_fresh_scan_is_silent(last_scan, capsys):
    assert run(200, {"last_scan": last_scan, "total_events_scanned": 9000}, capsys) == (0, "EVENTS FRESH")


@pytest.mark.parametrize("status, body", [
    (200, {"last_scan": "2026-12-24T17:59:00Z", "total_events_scanned": 9000}),
    (200, {"last_scan": "2026-12-25T06:30:00Z", "total_events_scanned": 0}),
    (200, {"last_scan": None, "total_events_scanned": 9000}),
    (200, {"last_scan": "2026-12-25T06:30:00", "total_events_scanned": 9000}),  # without a zone
    (200, []),
    (502, "<html>"),
])
def test_anything_else_is_red(status, body, capsys):
    code, out = run(status, body, capsys)
    assert code == 1
    assert out.startswith("EVENTS STALE: ")


def test_an_unreachable_host_is_unreadable(capsys):
    def down():
        raise ConnectionRefusedError("refused")
    assert check.main(asker=down, now=NOW) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: ")


def test_the_invariant_runs_this_check():
    inv = yaml.safe_load((_ROOT / "docs/invariants/c-events-feed-fresh.yaml").read_text())
    assert "scripts/check_events_feed.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "EVENTS FRESH"}
