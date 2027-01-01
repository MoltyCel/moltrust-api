"""ops FIX-HERALD-VOLUMEN-DOLLAR-0101: the hosted moltguard_market names the 24h
volume in shares. With moltrust-mcp-server 1.4.0 it wrote "$597,854" for 597,854
shares that had traded for about 199,000 USDC.

The text comes from scripts/check_mcp_market_unit.py, which loads the server as
deployed. It runs as a process of its own: importing mcp_http registers every
tool on one shared object.
"""
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import check_mcp_market_unit as check  # noqa: E402


def test_the_hosted_tool_names_shares():
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_mcp_market_unit.py"), "--json"],
        capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    text = json.loads(r.stdout.splitlines()[-1])
    assert "  24h volume: 597,854 shares\n" in text, text
    assert check.findings(text) == []


def test_the_check_reports_the_old_text_and_an_error():
    assert check.findings("Signals:\n  24h volume: $597,854\n") == [
        "does not say '24h volume: 597,854 shares'", "says '$'"]
    assert check.findings("Error 404: not_found") == ["does not say '24h volume: 597,854 shares'"]
