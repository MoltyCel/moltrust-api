"""ops FIX-MCP-ISERROR-1223: a refused call at the hosted MCP endpoint is an error.

ads_*, canary_*, molcheck_* with a secret in the arguments and the hosted
moltguard_credential_verify returned their refusal as ordinary text, so `isError`
was false and a client that reads the mark took the refusal for the answer. For
ads_check that is the expensive case: a used-up plan looked like a verdict.
"""
import json
import pathlib
import subprocess
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(ROOT / "services"))
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))

import ads_mcp_tools as ads  # noqa: E402
from mcp_refusal import next_step  # noqa: E402
from moltrust_enforce.client import Verdict  # noqa: E402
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


def test_a_403_says_where_a_valid_key_comes_from():
    step = next_step(403)
    assert "valid" in step and check.WAY_TO_A_KEY in step and "DID" in step


def test_a_tool_the_check_does_not_know_is_a_finding():
    known = {name: "canary_mcp_tools" for name in (*check.TOOLS, *check.LOCAL)}
    package = {"moltrust_verify": "moltrust_mcp_server.server"}
    assert check.unlisted({**known, **package}) == []
    assert check.unlisted({**known, "ads_new": "ads_mcp_tools"}) == [
        "ads_new: not listed in this check"]


def outcome(*verdicts):
    checks = [types.SimpleNamespace(verdict=v, disposition="allow" if v.permitted else "forbid")
              for v in verdicts]
    return types.SimpleNamespace(tool="t", checks=checks)


def test_a_used_up_plan_is_no_verdict():
    refused = ads._no_verdict(outcome(Verdict.local_deny(
        'server returned HTTP 402: {"error": "ads_plan_verdicts_exhausted"}')))
    d = json.loads(str(refused))
    assert d["error"] == "no_verdict" and d["disposition"] == "forbid"
    assert "ads_plan_verdicts_exhausted" in d["detail"] and "/ads/plan" in d["next"]


@pytest.mark.parametrize("verdicts", [
    [Verdict("PERMIT", "")],
    [Verdict("DENY", "over the cap")],
    [Verdict("DENY", "over the cap"), Verdict.local_deny("server returned HTTP 503: x")],
    [Verdict.local_deny('server returned HTTP 403: {"error":"tool_never_grantable"}')],
], ids=["permit", "deny", "deny and an outage", "never grantable"])
def test_a_verdict_of_the_server_stays_a_result(verdicts):
    assert ads._no_verdict(outcome(*verdicts)) is None
