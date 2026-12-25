"""scripts/check_credit_grant_sybil_gate.py: trigger, silence and the repo itself.

The check reads source with the AST and must find a grant of credits that does
not pay the Sybil cost of /identity/register, stay silent on one that does, and
not be fooled by a name that only appears in text. Origin: kta1kri, 19.12.2026,
ops DEFEKT-API-1219-2 (POST /identity/erc8004/register granted 100 credits with
none of the gates).
"""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_credit_grant_sybil_gate as c  # noqa: E402

GATED = '''
async def route(conn, api_key, reg_ip):
    check_registration_rate(api_key)
    dom = await _credited_registration_gate(conn, api_key, reg_ip)
    await conn.execute("INSERT INTO agents (did, registration_ip) VALUES ($1, $2)", "d", reg_ip)
    await _record_credited_registration(conn, "d", dom, reg_ip)
    await grant_credits(conn, "d", FREE_REGISTRATION_CREDITS, "registration", "x")
'''


def findings(src, rel="app/x.py"):
    return c.check_source(rel, src)[0]


def test_a_gated_grant_is_silent():
    assert findings(GATED) == []


def test_the_reported_shape_is_found():
    src = '''
async def erc8004_dual_register(conn, api_key):
    await conn.execute("INSERT INTO agents (did, display_name) VALUES ($1, $2)", "d", "n")
    await grant_credits(conn, "d", FREE_REGISTRATION_CREDITS, "registration", "x")
'''
    got = findings(src)
    assert any("without check_registration_rate" in f for f in got)
    assert any("without _credited_registration_gate" in f for f in got)
    assert any("without _record_credited_registration" in f for f in got)
    assert any("INSERT INTO agents without registration_ip" in f for f in got)


@pytest.mark.parametrize("drop", [c.RATE, c.GATE, c.RECORD])
def test_each_missing_gate_is_its_own_finding(drop):
    src = "\n".join(l for l in GATED.splitlines() if drop + "(" not in l)
    got = findings(src)
    assert len(got) == 1 and got[0].endswith(f"grants credits without {drop}"), got


def test_a_name_in_a_comment_or_string_is_not_a_call():
    src = '''
async def route(conn, api_key):
    # check_registration_rate(api_key) and _credited_registration_gate(...) live elsewhere
    note = "_record_credited_registration(conn) is done by the caller"
    await grant_credits(conn, "d", 100, "registration", note)
'''
    assert len(findings(src)) == 3


def test_any_amount_counts_not_only_the_constant():
    src = '''
async def route(conn):
    await grant_credits(conn, "d", 250, "promo", "x")
'''
    assert len(findings(src)) == 3


def test_the_gate_below_the_grant_is_a_finding():
    src = GATED.replace(
        '    dom = await _credited_registration_gate(conn, api_key, reg_ip)\n', '') + \
        '    await _credited_registration_gate(conn, api_key, reg_ip)\n'
    got = findings(src)
    assert any("only below the grant" in f for f in got), got


def test_a_grant_outside_any_function_is_a_finding():
    assert any("<module>" in f for f in findings('grant_credits(None, "d", 1, "r", "x")\n'))


def test_an_exempt_function_is_silent_and_marked_used():
    src = '''
async def register_batch(request):
    await grant_credits(conn, "d", FREE_REGISTRATION_CREDITS, "batch_registration", "x")
'''
    got, used = c.check_source("app/main.py", src)
    assert got == [] and ("app/main.py", "register_batch") in used


def test_the_repo_has_no_finding():
    r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "check_credit_grant_sybil_gate.py"),
                        str(ROOT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip().splitlines()[-1] == "0"
