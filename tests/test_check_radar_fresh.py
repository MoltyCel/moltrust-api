"""The judge of c-radar-data-fresh: red on old data and on the refusal, silent on fresh data."""
import datetime as dt
import importlib.util
import json
import pathlib

import pytest
import yaml

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_radar", _ROOT / "scripts" / "check_radar_fresh.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 23, 18, 40, tzinfo=dt.timezone.utc)


def run(status, body, capsys):
    code = check.main(asker=lambda: (status, body if isinstance(body, str) else json.dumps(body)), now=NOW)
    return code, capsys.readouterr().out.strip()


def test_the_answer_of_23_december_is_red(capsys):
    code, out = run(200, {"generated": "2026-11-02T18:04:18.499152+00:00", "count": 1}, capsys)
    assert code == 1
    assert "2026-11-02T18:04:18" in out and "1225 hours old" in out
    assert "RADAR FRESH" not in out


def test_the_refusal_is_red_and_names_the_date(capsys):
    code, out = run(503, {"error": "radar_data_stale", "generated": "2026-11-02T18:04:18Z"}, capsys)
    assert code == 1
    assert "HTTP 503 radar_data_stale, data from 2026-11-02T18:04:18Z" in out


@pytest.mark.parametrize("generated", ["2026-12-23T18:04:00Z", "2026-12-23T06:41:00+00:00"])
def test_fresh_data_is_silent(generated, capsys):
    assert run(200, {"generated": generated}, capsys) == (0, "RADAR FRESH")


@pytest.mark.parametrize("status, body", [
    (200, {"generated": "2026-12-23T06:39:00Z"}),
    (200, {"generated": None}),
    (200, {"generated": "soon"}),
    (200, {"generated": "2026-12-23T18:04:00"}),  # without a zone
    (200, []),
    (502, "<html>"),
    (404, {"error": "not_found"}),
])
def test_anything_else_is_red(status, body, capsys):
    code, out = run(status, body, capsys)
    assert code == 1
    assert out.startswith("RADAR STALE: ")


def test_an_unreachable_host_is_unreadable(capsys):
    def down():
        raise ConnectionRefusedError("refused")
    assert check.main(asker=down, now=NOW) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE: ")


def test_the_invariant_runs_this_check():
    inv = yaml.safe_load((_ROOT / "docs/invariants/c-radar-data-fresh.yaml").read_text())
    assert "scripts/check_radar_fresh.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "RADAR FRESH"}
