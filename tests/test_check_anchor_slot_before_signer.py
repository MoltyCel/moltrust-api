"""scripts/check_anchor_slot_before_signer.py: the repo passes, a new signing
path without the budget slot does not (kta1kri, 01.12.2026)."""
import os
import subprocess
import sys
import textwrap

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import check_anchor_slot_before_signer as c  # noqa: E402


def _check(src, path="app/new_route.py"):
    return c.check_source(path, textwrap.dedent(src))


def test_the_repo_passes():
    assert c.check_tree(ROOT) == []


def test_the_script_exits_zero_on_the_repo():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "check_anchor_slot_before_signer.py")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip().splitlines()[-1] == "0"


def test_a_new_signing_function_without_the_slot_is_found():
    found = _check("""
        from app.chain_keys import ipr_anchor_signer

        async def anchor_something(data):
            key, addr = ipr_anchor_signer()
            return sign(key, data)
    """)
    assert len(found) == 1 and "anchor_something" in found[0], found


def test_the_slot_after_the_signer_does_not_count():
    found = _check("""
        async def late(data):
            key, addr = ipr_anchor_signer()
            allowed, used = await _claim_anchor_slot()
    """)
    assert len(found) == 1 and "late" in found[0], found


def test_handing_the_signer_on_by_name_is_found():
    found = _check("""
        def pick():
            return ipr_anchor_signer
    """)
    assert len(found) == 1 and "pick" in found[0], found


def test_an_attribute_reference_and_the_alias_name_are_found():
    found = _check("""
        import app.chain_keys as ck

        async def via_module():
            return ck.ipr_anchor_signer()

        async def via_alias():
            return anchor_signer()
    """)
    assert sorted(f.split()[1] for f in found) == ["via_alias", "via_module"], found


def test_a_reference_outside_any_function_is_found():
    found = _check("""
        KEY = ipr_anchor_signer()
    """)
    assert len(found) == 1 and "outside a function" in found[0], found


def test_a_function_that_takes_the_slot_first_passes():
    assert _check("""
        async def anchor_something(data):
            allowed, used = await _claim_anchor_slot()
            if not allowed:
                return None
            key, addr = ipr_anchor_signer()
            return key

        async def via_module_slot(data):
            allowed, used = await _main._claim_anchor_slot()
            key, addr = ipr_anchor_signer()
    """) == []


def test_a_mention_in_a_string_or_an_import_is_not_a_reference():
    assert _check('''
        from app.chain_keys import ipr_anchor_signer
        NOTE = "ipr_anchor_signer signs IPR anchors"

        def doc():
            """Uses ipr_anchor_signer elsewhere."""
            return NOTE
    ''') == []


def test_a_nested_function_is_judged_on_its_own():
    found = _check("""
        async def outer():
            allowed, used = await _claim_anchor_slot()

            async def inner():
                return ipr_anchor_signer()
            return inner
    """)
    assert len(found) == 1 and "inner" in found[0], found


def test_the_listed_exceptions_are_the_only_ones():
    assert set(c.EXCEPTIONS) == {
        ("scripts/anchor_existing_keys.py", "anchor_did_public_key"),
        ("app/chain_keys.py", "ipr_anchor_signer"),
        ("app/chain_keys.py", "reputation_feedback_signer"),
        ("app/erc8004.py", "post_reputation_feedback"),
        ("app/erc8004_reputation.py", "publish_verdict"),
        ("app/erc8004.py", c.MODULE),
    }


# --- the same wallet under other names (kta1kri, 19.12.2026) ----------------------
# POST /reputation/rate reached erc8004.post_reputation_feedback, which signs
# giveFeedback with BASE_WRITE_KEY read straight from the environment
# (`_WRITE_KEY`), and the check above knew only ipr_anchor_signer and
# anchor_signer, so it stayed at 0.

def test_calling_post_reputation_feedback_without_the_slot_is_found():
    found = _check("""
        async def reputation_feedback_for_agents(conn, dids, agent_id, did, score):
            if await _skip_for_test_agents(conn, dids):
                return {}
            from app.erc8004 import post_reputation_feedback
            return post_reputation_feedback(agent_id, did, score)
    """, path="app/main.py")
    assert len(found) == 1 and "reputation_feedback_for_agents" in found[0], found


def test_calling_post_reputation_feedback_after_the_slot_passes():
    assert _check("""
        async def reputation_feedback_for_agents(conn, dids, agent_id, did, score):
            allowed, used = await _claim_anchor_slot()
            if not allowed:
                return {}
            from app.erc8004 import post_reputation_feedback
            return post_reputation_feedback(agent_id, did, score)
    """, path="app/main.py") == []


# The variable name comes from the check itself, so this file is no reader of
# it for scripts/key_purposes_check.py.
VAR = sorted(c.KEY_VARS)[0]


@pytest.mark.parametrize("read", [
    f'os.getenv("{VAR}", "")',
    f'os.environ.get("{VAR}")',
    f'os.environ["{VAR}"]',
    f'getenv("{VAR}")',
])
def test_a_raw_read_of_the_key_in_a_function_is_found(read):
    found = _check(f"""
        def sign_something(tx):
            key = {read}
            return sign(tx, key)
    """)
    assert len(found) == 1 and "sign_something" in found[0] and VAR in found[0], found


def test_a_raw_read_of_the_key_at_module_level_is_found():
    found = _check(f"""
        import os
        KEY = os.getenv("{VAR}", "")
    """)
    assert len(found) == 1 and "outside a function" in found[0], found


def test_using_the_imported_write_key_without_the_slot_is_found():
    found = _check("""
        async def give(tx):
            from app.erc8004 import _WRITE_KEY
            return sign(tx, _WRITE_KEY)
    """)
    assert len(found) == 1 and "give" in found[0], found


def test_reputation_feedback_signer_without_the_slot_is_found():
    found = _check("""
        def give(tx):
            key, addr = reputation_feedback_signer()
            return sign(tx, key)
    """)
    assert len(found) == 1 and "give" in found[0], found


def test_another_variable_and_a_mention_of_the_name_are_not_reads():
    assert _check('''
        import os

        def other():
            """Reads BASE_WRITE_KEY elsewhere."""
            rpc = os.getenv("BASE_RPC")
            note = "BASE_WRITE_KEY="
            return rpc, note, os.environ.get("BASE_RPC_URL")
    ''') == []
