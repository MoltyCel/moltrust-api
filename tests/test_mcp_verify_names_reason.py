"""ops FIX-MCP-VERIFY-GRUND-1223: the hosted moltguard_credential_verify names the
reason MoltGuard gave. It said "signature verification failed" for every refused
credential, an expired one and one of a revoked DID included.

The answers come from scripts/check_mcp_verify_reason.py, which loads the server
as deployed. It runs as a process of its own: importing mcp_http registers every
tool on one shared object.
"""
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import check_mcp_verify_reason as check  # noqa: E402


@pytest.fixture(scope="module")
def answers():
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_mcp_verify_reason.py"), "--json"],
        capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout.splitlines()[-1])


def test_expired_is_named(answers):
    assert "reason: expired" in answers["expired"], answers["expired"]
    assert "signature" not in answers["expired"]


def test_revoked_subject_is_named_with_did_date_and_reason(answers):
    text = answers["revoked"]
    assert "reason: subject_revoked" in text, text
    assert json.loads(text.split("subject_revoked: ", 1)[1]) == check.REVOKED
    assert "signature" not in text


def test_wrong_signature_is_named(answers):
    assert answers["signature"] == "INVALID — signature verification failed."


def test_valid_credential_returns_its_payload(answers):
    head, payload = answers["valid"].split("\n\n", 1)
    assert head == "VALID credential"
    assert json.loads(payload) == {"sub": check.DID}


def test_unreadable_revocation_status_is_no_verdict(answers):
    text = answers["unreadable"]
    assert "revocation_status_unavailable" in text
    assert "VALID" not in text


def test_the_check_finds_nothing_in_these_answers(answers):
    assert check.findings(answers) == []


def test_the_check_reports_the_old_text():
    old = {case: "INVALID — signature verification failed." for case in check.EXPECTED}
    old["valid"] = f"VALID credential\n\n{check.DID}"
    old["unreadable"] = "Error 503: revocation_status_unavailable"
    found = check.findings(old)
    assert {f.split(":")[0] for f in found} == {"expired", "revoked"}
