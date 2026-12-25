"""ops FIX-MCP-ISERROR-1223: a refused call at the hosted MCP endpoint is an error.

ads_*, canary_*, molcheck_* with a secret in the arguments and the hosted
moltguard_credential_verify returned their refusal as ordinary text, so `isError`
was false and a client that reads the mark took the refusal for the answer. For
ads_check that is the expensive case: a used-up plan looked like a verdict.
"""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import check_mcp_refusals as check  # noqa: E402


def result(text, is_error):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def test_every_hosted_tool_marks_a_refusal():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_mcp_refusals.py")],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-6000:] + r.stderr[-2000:]
    assert r.stdout.splitlines()[-1] == "0"


def test_a_marked_refusal_with_status_and_next_step_is_silent():
    assert check.judge("t", result("Error 402: used up\nNext step: add credits", True),
                       ("402",)) == []
    assert check.judge("t", result('{"status": 402, "next": "add credits"}', True), ("402",)) == []


@pytest.mark.parametrize("text,is_error,finding", [
    ("Error 402: x\nNext step: y", False, "not marked"),
    ("Error 402: x", True, "next step"),
    ("Error: x\nNext step: y", True, "402"),
])
def test_the_check_reports_what_is_missing(text, is_error, finding):
    found = check.judge("t", result(text, is_error), ("402",))
    assert len(found) == 1 and finding in found[0]


def test_a_tool_the_check_does_not_know_is_a_finding():
    known = {name: "canary_mcp_tools" for name in (*check.TOOLS, *check.LOCAL)}
    package = {"moltrust_verify": "moltrust_mcp_server.server"}
    assert check.unlisted({**known, **package}) == []
    assert check.unlisted({**known, "ads_new": "ads_mcp_tools"}) == [
        "ads_new: not listed in this check"]
