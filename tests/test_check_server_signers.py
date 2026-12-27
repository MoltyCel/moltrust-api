"""scripts/check_server_signers.py: the repo passes, a new path to a server
signer without a claimed budget slot does not (class K1, ops
KLASSEN-SWEEP-1219, 19.12.2026)."""
import os
import subprocess
import sys
import textwrap

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import check_server_signers as c  # noqa: E402

# Variable names come from the check itself, so this file is no reader of
# them for scripts/key_purposes_check.py.
WRITE_VAR, ANCHOR_VAR = "BASE_WRITE" + "_KEY", "BASE_ANCHOR" + "_KEY"
assert {WRITE_VAR, ANCHOR_VAR} <= set(c.GAS_KEY_VARS)


def _check(src, path="app/new_route.py"):
    return c.check_source(path, textwrap.dedent(src))


def test_the_repo_passes():
    assert c.check_tree(ROOT) == []


def test_the_script_exits_zero_on_the_repo():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "check_server_signers.py")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip().splitlines()[-1] == "0"


def test_every_table_reason_names_its_kind():
    assert c.table_findings() == []
    for reason in c.GAS_EXCEPTIONS.values():
        assert reason.split(":", 1)[0] in c.EXCEPTION_KINDS, reason
    for reason in c.SIG_INVENTORY.values():
        assert reason.split(":", 1)[0] in c.SUBJECT_KINDS, reason


def test_the_listed_gas_exceptions_are_the_only_ones():
    assert set(c.GAS_EXCEPTIONS) == {
        ("app/chain_keys.py", "vc_anchor_signer"),
        ("app/chain_keys.py", "ipr_anchor_signer"),
        ("app/chain_keys.py", "reputation_feedback_signer"),
        ("app/chain_keys.py", "registry_write_signer"),
        ("app/erc8004.py", c.MODULE),
        ("app/erc8004.py", "post_reputation_feedback"),
        ("app/erc8004.py", "register_onchain_agent"),
        ("app/erc8004_anchor.py", "send_anchor"),
        ("app/provenance/anchor.py", "anchor_calldata_from_anchor_wallet"),
        ("app/main.py", "credentials_admin_anchor"),
        ("scripts/anchor_existing_keys.py", "anchor_did_public_key"),
        ("scripts/gate_proof.py", "main"),
        ("scripts/x402_self_payment.py", "main"),
        ("anchor_publication.py", "main"),
    }


# --- positive: the registry signer (K1-02) ---------------------------------------

BEFORE_K1_02 = """
    def erc8004_register_for_platform(platform, agent_did):
        if _anchor_guard.is_test_platform(platform):
            return {"agent_id": None, "tx_hash": None, "status": "skipped: platform=test"}
        from app.erc8004 import register_onchain_agent
        return register_onchain_agent(agent_did)
"""

AFTER_K1_02 = """
    async def erc8004_register_for_platform(platform, agent_did):
        if _anchor_guard.is_test_platform(platform):
            return {"agent_id": None, "tx_hash": None, "status": "skipped: platform=test"}
        allowed, used = await _claim_anchor_slot()
        if not allowed:
            return {"agent_id": None, "tx_hash": None,
                    "status": _anchor_guard.slot_refusal_reason(used)}
        from app.erc8004 import register_onchain_agent
        return register_onchain_agent(agent_did)
"""


def test_the_registry_register_without_a_slot_is_found():
    found = _check(BEFORE_K1_02, path="app/main.py")
    assert len(found) == 1, found
    assert "erc8004_register_for_platform" in found[0] and "registry KMS" in found[0]


def test_the_registry_register_after_a_slot_passes():
    assert _check(AFTER_K1_02, path="app/main.py") == []


def test_the_registry_accessor_in_a_router_outside_main_is_found():
    found = _check("""
        from fastapi import APIRouter
        router = APIRouter(prefix="/x")

        @router.post("/mint")
        async def mint(body):
            from app.chain_keys import registry_write_signer
            signer = registry_write_signer()
            return signer.sign_transaction(body.tx)
    """, path="app/new_router.py")
    assert len(found) == 1 and "mint" in found[0], found


# --- positive: the other wallets and forms ------------------------------------------

@pytest.mark.parametrize("call", ["ipr_anchor_signer()", "reputation_feedback_signer()",
                                  "vc_anchor_signer()", "ck.vc_anchor_signer()",
                                  "post_reputation_feedback(1, d, 5)",
                                  "anchor_calldata_from_anchor_wallet(d)",
                                  "send_anchor(1, d, 'a2a', armed=True)"])
def test_each_signer_without_a_slot_is_found(call):
    found = _check(f"""
        async def new_path(d):
            return {call}
    """)
    assert len(found) == 1 and "new_path" in found[0], found


@pytest.mark.parametrize("var", sorted(c.GAS_KEY_VARS))
def test_a_raw_read_of_a_gas_key_is_found(var):
    found = _check(f"""
        import os

        def pay(tx):
            key = os.environ.get("{var}", "")
            return key
    """)
    assert len(found) == 1 and "pay" in found[0] and var in found[0], found


def test_a_raw_transaction_with_any_key_is_found():
    found = _check("""
        def send(w3, tx, key):
            signed = w3.eth.account.sign_transaction(tx, key)
            return w3.eth.send_raw_transaction(signed.raw_transaction)
    """)
    assert len(found) == 1 and "send" in found[0], found


def test_cast_send_with_a_key_from_the_environment_is_found():
    found = _check(f"""
        import asyncio, os

        async def cli_anchor(data):
            env = os.environ.copy()
            env["ETH_PRIVATE_KEY"] = os.getenv("{ANCHOR_VAR}", "")
            cmd = ["/opt/foundry/bin/cast", "send", "0x0", "--", data]
            return await asyncio.create_subprocess_exec(*cmd, env=env)
    """)
    assert len(found) == 1 and "cli_anchor" in found[0], found


def test_cast_send_alone_is_found():
    """The subprocess form, with the key coming from somewhere unnamed."""
    found = _check("""
        import subprocess

        def cli_anchor(data, key_file):
            return subprocess.run(["cast", "send", "--private-key", open(key_file).read(), data])
    """)
    assert len(found) == 1 and "cli_anchor" in found[0], found


def test_a_slot_whose_result_is_ignored_does_not_count():
    found = _check("""
        async def ignores(data):
            allowed, _ = await _claim_anchor_slot()
            key, addr = ipr_anchor_signer()
            return key
    """)
    assert len(found) == 1 and "ignores" in found[0], found


def test_a_slot_checked_without_leaving_does_not_count():
    found = _check("""
        async def logs_only(data):
            allowed, used = await _claim_anchor_slot()
            if not allowed:
                print("over budget")
            return register_onchain_agent(data)
    """)
    assert len(found) == 1 and "logs_only" in found[0], found


def test_the_slot_after_the_signer_does_not_count():
    found = _check("""
        async def late(data):
            key, addr = vc_anchor_signer()
            allowed, used = await _claim_anchor_slot()
            if not allowed:
                return None
    """)
    assert len(found) == 1 and "late" in found[0], found


def test_a_reference_outside_any_function_is_found():
    found = _check("""
        SIGNER = registry_write_signer()
    """)
    assert len(found) == 1 and "outside a function" in found[0], found


def test_a_nested_function_is_judged_on_its_own():
    found = _check("""
        async def outer():
            allowed, used = await _claim_anchor_slot()
            if not allowed:
                return None

            async def inner():
                return register_onchain_agent("d")
            return inner
    """)
    assert len(found) == 1 and "inner" in found[0], found


# --- positive: signatures with a server key -----------------------------------------

def test_a_new_signer_with_the_registry_key_is_found():
    found = _check("""
        from app.registry_keys import get_private_key

        def sign_anything(body):
            return get_private_key().sign(body)
    """)
    assert len(found) == 1 and "sign_anything" in found[0] and "SIG_INVENTORY" in found[0]


def test_a_new_signer_with_the_vc_key_is_found():
    found = _check("""
        def issue_for(did):
            return SigningKey(bytes.fromhex(get_decrypted_signing_key_hex())).sign(did.encode())
    """)
    assert len(found) == 1 and "issue_for" in found[0], found


# --- negative: compliant and negated forms stay green -------------------------------

def test_the_slot_forms_that_leave_pass():
    assert _check("""
        async def returns(d):
            allowed, used = await _claim_anchor_slot()
            if not allowed:
                return None
            return register_onchain_agent(d)

        async def raises(d):
            allowed, used = await _main._claim_anchor_slot()
            if not allowed:
                raise AnchorSlotRefused("daily_anchor_budget", used)
            key, addr = ipr_anchor_signer()
            return key

        async def inline(conn, d):
            if not await claim_budget(conn):
                return {"status": "budget-exhausted"}
            return post_reputation_feedback(1, d, 5)
    """) == []


def test_names_in_comments_strings_imports_and_lookalikes_are_not_references():
    assert _check(f'''
        import asyncio
        import os
        import subprocess
        from app.chain_keys import registry_write_signer, vc_anchor_signer
        from app.erc8004 import register_onchain_agent
        NOTE = "register_onchain_agent signs with registry_write_signer"
        # ipr_anchor_signer() would sign here, send_raw_transaction too

        def doc():
            """Calls vc_anchor_signer and cast send elsewhere."""
            hint = os.getenv("{WRITE_VAR}_HINT")
            rpc = os.environ.get("BASE_RPC")
            text = "{ANCHOR_VAR}= ETH_PRIVATE_KEY="
            return NOTE, hint, rpc, text

        def tools():
            subprocess.run(["git", "send-pack"])
            return asyncio.run(doc())
    ''') == []


def test_a_listed_function_is_not_reported():
    assert _check("""
        def anchor_did_public_key(did):
            key, addr = ipr_anchor_signer()
            return key
    """, path="scripts/anchor_existing_keys.py") == []


def test_a_listed_signature_function_is_not_reported():
    assert _check("""
        def mint_ucan(claims):
            return get_private_key().sign(claims)
    """, path="app/delegation.py") == []


def test_an_entry_whose_function_is_gone_is_stale(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "chain_keys.py").write_text("def ipr_anchor_signer():\n    return None\n")
    found = c.check_tree(str(tmp_path))
    assert any("stale GAS_EXCEPTIONS entry ('app/chain_keys.py', 'ipr_anchor_signer')" in f
               for f in found), found
    assert any("stale SIG_INVENTORY entry" in f for f in found), found
