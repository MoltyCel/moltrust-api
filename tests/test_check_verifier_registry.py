"""scripts/check_verifier_registry.py: the repo passes; a new verifier that is
not registered, or a registered one with a trusted field that has no binding,
does not (class K6, ops KLASSEN-SWEEP-1219). DB-free."""
import os
import subprocess
import sys
import textwrap

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import check_verifier_registry as c  # noqa: E402


def _found(src, path="app/new_verifier.py", wrappers=()):
    return c.discover_source(path, textwrap.dedent(src), set(wrappers))


def _entry(**kw):
    e = {"id": "x-new", "file": "app/new_verifier.py", "function": "verify_thing",
         "signed": ["did", "nonce"], "trusted": {"did": "signed"}}
    e.update(kw)
    return e


# --- the repo ---------------------------------------------------------------

def test_the_repo_passes():
    assert c.check_tree(ROOT) == []


def test_the_script_exits_zero_on_the_repo():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "check_verifier_registry.py")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip().splitlines()[-1] == "0"


def test_the_scan_sees_the_known_verifiers():
    """Schweigeprobe against a scan that finds nothing: the known ones are found."""
    entries = c.load_registry(os.path.join(ROOT, c.REGISTRY))
    found = {(p, f) for p, f, _l, _c in c.discover_tree(ROOT, c.wrappers_of(entries))}
    for key in [("app/main.py", "_verify_wallet_signature"),
                ("app/main.py", "bridge_did"),
                ("app/main.py", "bind_wallet"),
                ("app/enforcement/request_signature.py", "verify_request"),
                ("app/enforcement/acceptance_gate.py", "_verify_envelope_core"),
                ("sdk/python/src/moltrust_enforce/gate.py", "gate")]:
        assert key in found, key


def test_the_bridge_entry_binds_the_external_did():
    """K6-01: the registry says the bridge signature covers external_did."""
    entries = {e["id"]: e for e in c.load_registry(os.path.join(ROOT, c.REGISTRY))}
    bridge = entries["api-identity-bridge"]
    assert bridge["function"] == "bridge_did"
    assert bridge["trusted"]["external_did"] == "signed"
    assert "external_did" in bridge["signed"]


# --- (a) discovery: a new verifier must be registered -------------------------

@pytest.mark.parametrize("src", [
    """
    from nacl.signing import VerifyKey
    def verify_thing(pk, msg, sig):
        VerifyKey(pk).verify(msg, sig)
        return True
    """,
    """
    from eth_account import Account
    def verify_thing(msg, sig):
        return Account.recover_message(msg, signature=sig)
    """,
    """
    import jwt
    def verify_thing(token, key):
        return jwt.api_jws.PyJWS().decode(token, key=key, algorithms=["EdDSA"])
    """,
    """
    from app.foreign_proof.common import verify_jws_signature
    async def verify_thing(jws, key):
        verify_jws_signature(jws, key)
    """,
])
def test_an_unregistered_verifier_is_found(src):
    found = _found(src)
    assert [f for _p, f, _l, _c in found] == ["verify_thing"], found
    findings = c.check_registered(found, [])
    assert len(findings) == 1 and "verify_thing" in findings[0], findings


def test_a_caller_of_a_registered_wrapper_is_a_verifier_too():
    src = """
    def new_route(body):
        if not _verify_wallet_signature(body.did, body.wallet, body.chain, body.nonce, body.sig):
            raise ValueError
    """
    assert [f for _p, f, _l, _c in _found(src, wrappers={"_verify_wallet_signature"})] == ["new_route"]
    assert _found(src) == []


def test_a_call_outside_any_function_is_found():
    found = _found("""
        from nacl.signing import VerifyKey
        VerifyKey(b"k" * 32).verify(b"m", b"s")
    """)
    assert [f for _p, f, _l, _c in found] == [c.MODULE]


def test_a_registered_verifier_passes():
    found = _found("""
        def verify_thing(key, msg, sig):
            key.verify(sig, msg)
    """)
    assert found and c.check_registered(found, [_entry()]) == []


def test_mentions_and_lookalikes_are_not_verifiers():
    """Negative cases: a string, a docstring, a keyword argument, a local
    function called verify, and bytes.decode are no signature checks."""
    assert _found('''
        import httpx
        NOTE = "key.verify(sig, msg) and Account.recover_message"

        def fetch(url, verify):
            """Calls key.verify elsewhere."""
            r = httpx.get(url, verify=False)
            return verify(r), r.content.decode("utf-8"), NOTE
    ''') == []


def test_a_wrapper_calling_itself_is_not_a_new_verifier():
    assert _found("""
        def _verify_sig(x, depth=0):
            return _verify_sig(x, depth + 1) if depth < 1 else True
    """, wrappers={"_verify_sig"}) == []


# --- (b) a trusted field needs a binding ----------------------------------------

@pytest.mark.parametrize("binding", [None, "", "none", "yes", "compared:", "leave:", "signed but later"])
def test_a_trusted_field_without_binding_is_found(binding):
    findings = c.check_entries([_entry(trusted={"did": "signed", "external_did": binding})])
    assert len(findings) == 1 and "external_did" in findings[0], findings


def test_signed_must_name_a_field_the_signature_covers():
    """The K6-01 shape: external_did trusted as signed, but not in the signed message."""
    findings = c.check_entries([_entry(signed=["moltrust_did", "wallet_address", "nonce", "chain"],
                                       trusted={"external_did": "signed"})])
    assert len(findings) == 1 and "external_did" in findings[0] and "signed" in findings[0], findings


@pytest.mark.parametrize("binding", [
    "signed",
    "compared:agents.wallet_address",
    "leave:pending decision (ops KLASSEN-SWEEP-1219)",
])
def test_a_bound_field_passes(binding):
    assert c.check_entries([_entry(trusted={"did": binding})]) == []


def test_duplicates_and_missing_keys_are_found():
    findings = c.check_entries([_entry(), _entry(), {"id": "y", "file": "app/x.py"}])
    assert any("duplicate id" in f for f in findings)
    assert any("duplicate file/function" in f for f in findings)
    assert any("needs id, file and function" in f for f in findings)


# --- (c) stale entries ----------------------------------------------------------------

def test_a_stale_entry_is_found(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "v.py").write_text("def verify_thing():\n    return True\n")
    (tmp_path / "pkg.js").write_text("function checkPayment(p) { return p; }\n")
    entries = [
        _entry(id="ok", file="app/v.py", function="verify_thing"),
        _entry(id="gone-fn", file="app/v.py", function="verify_removed"),
        _entry(id="gone-file", file="app/missing.py", function="verify_thing"),
        _entry(id="js-ok", file="pkg.js", function="checkPayment"),
        _entry(id="js-gone", file="pkg.js", function="x402Transaction"),
    ]
    findings = c.check_stale(str(tmp_path), entries)
    assert sorted(f.split(":")[0] for f in findings) == ["gone-file", "gone-fn", "js-gone"], findings


def test_an_unreadable_registry_is_not_green(tmp_path):
    bad = tmp_path / "registry.yaml"
    bad.write_text("verifiers: [unclosed\n")
    with pytest.raises(c.Unreadable):
        c.load_registry(str(bad))
    empty = tmp_path / "empty.yaml"
    empty.write_text("verifiers: []\n")
    with pytest.raises(c.Unreadable):
        c.load_registry(str(empty))


def test_the_invariant_file_reads():
    from pathlib import Path
    import yaml
    path = Path(ROOT) / "docs" / "invariants" / "c-verifier-binds-input.yaml"
    inv = yaml.safe_load(path.read_text())
    assert inv["id"] == path.stem
    assert inv["abfrage"]["art"] == "shell"
    assert "check_verifier_registry.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
    assert "19.12.2026" in inv["herkunft"] and "KLASSEN-SWEEP-1219" in inv["herkunft"]
