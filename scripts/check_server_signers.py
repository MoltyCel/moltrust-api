#!/usr/bin/env python3
"""Every function that reaches a server signer is budgeted or registered.

Class K1 (signing with a server key), ops KLASSEN-SWEEP-1219, 19.12.2026.

scripts/check_anchor_slot_before_signer.py guards one wallet under the names
it knew: BASE_WRITE_KEY behind ipr_anchor_signer and four more. Every gap in
this class so far was a signer under a name the check did not know:
anchor_single_calldata (kta1kri, 01.12.2026), post_reputation_feedback /
_WRITE_KEY (kta1kri, 19.12.2026), and the ERC-8004 identity register through
the KMS registry signer (sweep K1, 19.12.2026). This check widens the net to
every server signer in the repo and to every Python file in DIRS and the repo
root, not only app/main.py.

Two parts, both read with the AST (a name in a comment or a string is no
reference):

1. Gas. A function that refers to one of GAS_SIGNERS (key accessors, signing
   wrappers that take no slot themselves, the raw web3 primitives), reads one
   of GAS_KEY_VARS from the environment, hands a key to a subprocess as
   ETH_PRIVATE_KEY, or runs `cast send` must claim a budget slot first: a call
   to one of SLOTS whose result decides an `if` that returns or raises, above
   the first reference. A slot call whose result is ignored does not count.
   Otherwise the function stands in GAS_EXCEPTIONS with a reason whose first
   word is one of EXCEPTION_KINDS.

2. Signatures with a server key (no gas, so no budget). A function that calls
   one of SIG_ACCESSORS, or reads one of SIG_KEY_VARS from the environment,
   stands in SIG_INVENTORY with a reason whose first word is one of
   SUBJECT_KINDS: whose statement the server signs. A new one turns this red
   until somebody says so.

An entry in either table whose function no longer refers to a signer is a
finding too, so the tables cannot grow into allowlists nobody reads.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read.
"""
from __future__ import annotations

import ast
import os
import sys

DIRS = ("app", "scripts", "agents", "agent", "services")
# Top-level *.py files of the repo are read as well (anchor_publication.py).
MODULE = "<module>"

# name -> wallet. A reference by call, by attribute or as a bare name handed on.
GAS_SIGNERS = {
    # BASE_WRITE_KEY, 0xD63f
    "ipr_anchor_signer": "BASE_WRITE_KEY",
    "anchor_signer": "BASE_WRITE_KEY",
    "reputation_feedback_signer": "BASE_WRITE_KEY",
    "post_reputation_feedback": "BASE_WRITE_KEY",
    "_WRITE_KEY": "BASE_WRITE_KEY",
    # ERC-8004 registry owner, AWS KMS (app/chain_keys.py)
    "registry_write_signer": "registry KMS",
    "KmsSigner": "registry KMS",
    "register_onchain_agent": "registry KMS",
    "send_anchor": "registry KMS",
    # BASE_ANCHOR_KEY, 0xd8f5
    "vc_anchor_signer": "BASE_ANCHOR_KEY",
    "anchor_calldata_from_anchor_wallet": "BASE_ANCHOR_KEY",
    # The primitives themselves, whatever key they are handed.
    "sign_transaction": "raw transaction",
    "send_raw_transaction": "raw transaction",
    "send_transaction": "raw transaction",
    "sign_typed_data": "raw typed-data signature",
}
GAS_KEY_VARS = {
    "BASE_WRITE_KEY": "BASE_WRITE_KEY",
    "BASE_ANCHOR_KEY": "BASE_ANCHOR_KEY",
    "SIGNER_KMS_KEY_ID": "registry KMS",
    "SIGNER_AWS_SECRET_ACCESS_KEY": "registry KMS",
}
# Environment names a CLI signer (foundry cast) takes its key from.
TX_KEY_ENV = {"ETH_PRIVATE_KEY", "PRIVATE_KEY"}
SUBPROCESS_CALLS = {"create_subprocess_exec", "create_subprocess_shell", "Popen",
                    "check_call", "check_output"}
SUBPROCESS_MODULE_CALLS = {"run", "call", "system"}  # subprocess.run, os.system
SUBPROCESS_MODULES = {"subprocess", "os", "asyncio"}
SLOTS = {
    "_claim_anchor_slot",  # app/main.py, ANCHOR_DAILY_BUDGET
    "claim_budget",        # app/erc8004_reputation.py, its own daily cap
}

SIG_ACCESSORS = {
    "get_private_key": "registry Ed25519 key",                # app/registry_keys.py
    "get_decrypted_signing_key_hex": "did:web VC key",         # app/crypto/kms_signer.py
    "get_signer": "AER receipt key",                           # app/enforcement/receipt.py
}
SIG_KEY_VARS = {
    "MOLTRUST_REGISTRY_PRIVATE_KEY": "registry Ed25519 key",
    "MOLTRUST_RECEIPT_PRIVATE_KEY": "AER receipt key",
    "DID_PRIVATE_KEY_ENCRYPTED": "did:web VC key",
}

EXCEPTION_KINDS = ("accessor", "callers-checked", "admin-only", "cli-only",
                   "flag-gated", "import-time")
SUBJECT_KINDS = ("accessor", "caller", "new-did", "server-computed",
                 "third-party-by-design", "non-production-only", "operator")

# (path, function) -> "<kind>: reason". Kept short on purpose.
GAS_EXCEPTIONS = {
    ("app/chain_keys.py", "vc_anchor_signer"): "accessor: callers are checked by name",
    ("app/chain_keys.py", "ipr_anchor_signer"): "accessor: callers are checked by name",
    ("app/chain_keys.py", "reputation_feedback_signer"): "accessor: callers are checked by name",
    ("app/chain_keys.py", "registry_write_signer"): "accessor: callers are checked by name",
    ("app/erc8004.py", MODULE):
        "import-time: the _WRITE_KEY read (open PR #610); users of _WRITE_KEY are checked",
    ("app/erc8004.py", "post_reputation_feedback"):
        "callers-checked: its one door, reputation_feedback_for_agents, takes the slot",
    ("app/erc8004.py", "register_onchain_agent"):
        "callers-checked: its one door, erc8004_register_for_platform, takes the slot",
    ("app/erc8004_anchor.py", "send_anchor"):
        "flag-gated: BIND_CHECK_ANCHOR_ARMED=1 and armed=True, no caller in app/",
    ("app/provenance/anchor.py", "anchor_calldata_from_anchor_wallet"):
        "callers-checked: reached only from credentials_admin_anchor",
    ("app/main.py", "credentials_admin_anchor"):
        "admin-only: x-admin-key, one Merkle transaction per batch of at most 200",
    ("scripts/anchor_existing_keys.py", "anchor_did_public_key"):
        "cli-only: manual operator one-off outside the API",
    ("scripts/gate_proof.py", "main"):
        "cli-only: test wallet, address checked before signing, cap in wallet_reconcile BUDGETS",
    ("scripts/x402_self_payment.py", "main"):
        "cli-only: test wallet, own cap, booked in pool_spend",
    ("anchor_publication.py", "main"):
        "cli-only: publication run; signs through anchor_single_calldata, which takes the slot",
}

# (path, function) -> "<kind>: whose statement the server signs".
SIG_INVENTORY = {
    # Key loaders and public-key readers.
    ("app/registry_keys.py", "get_private_key"): "accessor: the reader of the registry key",
    ("app/registry_keys.py", "get_public_key_bytes"): "accessor: public key only, signs nothing",
    ("app/crypto/kms_signer.py", "get_decrypted_signing_key_hex"):
        "accessor: the reader of the did:web VC key",
    ("app/credentials.py", "get_signing_key"):
        "accessor: VC key for issue_credential / dual_sign; issuing routes are pinned by "
        "scripts/check_signing_routes_guarded.py",
    ("app/enforcement/receipt.py", "get_signer"): "accessor: the reader of the receipt key",
    ("app/enforcement/receipt.py", "trust_list"): "accessor: public keys only, signs nothing",
    # Signing helpers: they sign what their caller hands them.
    ("app/signature.py", "sign_payload"): "server-computed: trust-score payloads",
    ("app/signature.py", "build_registry_jws"): "server-computed: trust-score and gate attestations",
    ("app/signature.py", "sign_agent_card"): "server-computed: the agent card",
    ("app/enforcement/verdict_sign.py", "sign_verdict"): "server-computed: the evaluator's record",
    ("app/leak_canary.py", "sign_event"): "server-computed: leak event observed by the server",
    ("app/leak_canary.py", "build_aer"):
        "third-party-by-design: evidence about the counterparty a canary was issued to",
    ("app/delegation.py", "mint_ucan"):
        "caller: POST /delegation/create checks caller == delegator or admin",
    ("app/main.py", "enforce_check_with_evidence_endpoint"):
        "server-computed: receipt for the caller's own request",
}


def _name(n: ast.AST):
    if isinstance(n, ast.Name):
        return n.id
    if isinstance(n, ast.Attribute):
        return n.attr
    return None


def _call_name(n: ast.Call):
    return _name(n.func)


def _env_var(n: ast.AST, names) -> str | None:
    """The name if `n` reads it from the environment, else None.

    os.getenv("X"), getenv("X"), os.environ.get("X"), environ.get("X"),
    os.environ["X"]. A string that only mentions the name is not a read.
    """
    def const(a):
        return a.value if isinstance(a, ast.Constant) and a.value in names else None

    def is_environ(e):
        return (isinstance(e, ast.Name) and e.id == "environ") or (
            isinstance(e, ast.Attribute) and e.attr == "environ")

    if isinstance(n, ast.Call) and n.args:
        f = n.func
        name = _name(f)
        if name == "getenv" or (name == "get" and isinstance(f, ast.Attribute)
                                and is_environ(f.value)):
            return const(n.args[0])
    if isinstance(n, ast.Subscript) and is_environ(n.value):
        return const(n.slice)
    return None


def _sets_tx_key_env(n: ast.AST) -> str | None:
    """env["ETH_PRIVATE_KEY"] = ..., {"ETH_PRIVATE_KEY": ...}, f(ETH_PRIVATE_KEY=...)."""
    if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store) \
            and isinstance(n.slice, ast.Constant) and n.slice.value in TX_KEY_ENV:
        return n.slice.value
    if isinstance(n, ast.Dict):
        for k in n.keys:
            if isinstance(k, ast.Constant) and k.value in TX_KEY_ENV:
                return k.value
    if isinstance(n, ast.keyword) and n.arg in TX_KEY_ENV:
        return n.arg
    return None


def _is_subprocess(n: ast.AST) -> bool:
    if not isinstance(n, ast.Call):
        return False
    f = n.func
    if isinstance(f, ast.Name):
        return f.id in SUBPROCESS_CALLS
    if isinstance(f, ast.Attribute):
        if f.attr in SUBPROCESS_CALLS:
            return True
        return (f.attr in SUBPROCESS_MODULE_CALLS and isinstance(f.value, ast.Name)
                and f.value.id in SUBPROCESS_MODULES and not (
                    f.value.id == "asyncio" and f.attr == "run"))
    return False


def _strings(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _runs_cast_send(fn: ast.AST) -> bool:
    """The function names the foundry `cast` binary and its `send` command."""
    s = _strings(fn)
    cast = any(x == "cast" or x.endswith("/cast") or x.startswith("cast ") for x in s)
    send = any(x == "send" or "cast send" in x for x in s)
    return cast and send


def gas_refs(node: ast.AST, in_function: bool = True):
    """(lineno, what) for each reference to an on-chain signer under `node`."""
    cast = in_function and _runs_cast_send(node)
    for n in ast.walk(node):
        name = _name(n) if isinstance(n, (ast.Name, ast.Attribute)) else None
        if name in GAS_SIGNERS:
            yield n.lineno, name
            continue
        var = _env_var(n, GAS_KEY_VARS)
        if var:
            yield n.lineno, var
            continue
        env = _sets_tx_key_env(n)
        if env:
            yield getattr(n, "lineno", getattr(node, "lineno", 0)), env
            continue
        if cast and _is_subprocess(n):
            yield n.lineno, "cast send"


def sig_refs(node: ast.AST):
    """(lineno, what) for each use of a server signing key under `node`."""
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and _call_name(n) in SIG_ACCESSORS:
            yield n.lineno, _call_name(n)
            continue
        var = _env_var(n, SIG_KEY_VARS)
        if var:
            yield n.lineno, var


def _exits(body) -> bool:
    for stmt in body:
        for n in ast.walk(stmt):
            if isinstance(n, (ast.Return, ast.Raise)):
                return True
    return False


def _calls_slot(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Call) and _call_name(n) in SLOTS for n in ast.walk(node))


def _first_target(assign: ast.AST) -> str | None:
    targets = assign.targets if isinstance(assign, ast.Assign) else [assign.target]
    t = targets[0]
    if isinstance(t, (ast.Tuple, ast.List)) and t.elts:
        t = t.elts[0]
    return t.id if isinstance(t, ast.Name) else None


def guard_lines(fn: ast.AST) -> list[int]:
    """Lines of an `if` that leaves the function when no slot was granted.

    `if not await _claim_anchor_slot(): return` counts, and so does
    `allowed, used = await _claim_anchor_slot()` followed by an `if` on
    `allowed` that returns or raises. A slot call whose result nobody looks at
    is no guard.
    """
    out, assigned = [], []
    for n in ast.walk(fn):
        if isinstance(n, ast.If) and _calls_slot(n.test) and _exits(n.body):
            out.append(n.lineno)
        if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None \
                and _calls_slot(n.value):
            var = _first_target(n)
            if var:
                assigned.append((var, n.lineno))
    for n in ast.walk(fn):
        if not (isinstance(n, ast.If) and _exits(n.body)):
            continue
        used = {x.id for x in ast.walk(n.test) if isinstance(x, ast.Name)}
        if any(var in used and n.lineno > line for var, line in assigned):
            out.append(n.lineno)
    return out


def _functions(tree: ast.AST):
    """Innermost first, so a nested def is judged on its own."""
    fns = [f for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]
    return sorted(fns, key=lambda f: (f.end_lineno or f.lineno) - f.lineno)


def scan_source(path: str, source: str):
    """(findings, gas functions seen, signature functions seen) for one file."""
    tree = ast.parse(source, filename=path)
    findings: list[str] = []
    gas_seen: set[tuple[str, str]] = set()
    sig_seen: set[tuple[str, str]] = set()
    gas_covered: set[int] = set()
    sig_covered: set[int] = set()
    for fn in _functions(tree):
        key = (path, fn.name)
        refs = sorted(r for r in gas_refs(fn) if r[0] not in gas_covered)
        if refs:
            gas_covered.update(line for line, _ in refs)
            gas_seen.add(key)
            if key not in GAS_EXCEPTIONS:
                first, what = refs[0]
                if not any(line < first for line in guard_lines(fn)):
                    wallet = GAS_SIGNERS.get(what) or GAS_KEY_VARS.get(what) or "subprocess signer"
                    findings.append(
                        f"{path}:{first} {fn.name} reaches {what} ({wallet}) without a "
                        f"claimed budget slot before it")
        srefs = sorted(r for r in sig_refs(fn) if r[0] not in sig_covered)
        if srefs:
            sig_covered.update(line for line, _ in srefs)
            sig_seen.add(key)
            if key not in SIG_INVENTORY:
                first, what = srefs[0]
                key_name = SIG_ACCESSORS.get(what) or SIG_KEY_VARS.get(what)
                findings.append(
                    f"{path}:{first} {fn.name} signs with the {key_name} and is not in "
                    f"SIG_INVENTORY")
    module_gas = [r for r in gas_refs(tree, in_function=False) if r[0] not in gas_covered]
    if module_gas:
        gas_seen.add((path, MODULE))
        if (path, MODULE) not in GAS_EXCEPTIONS:
            for line, what in sorted(module_gas):
                findings.append(f"{path}:{line} {what} referenced outside a function")
    module_sig = [r for r in sig_refs(tree) if r[0] not in sig_covered]
    if module_sig:
        sig_seen.add((path, MODULE))
        if (path, MODULE) not in SIG_INVENTORY:
            for line, what in sorted(module_sig):
                findings.append(f"{path}:{line} {what} used outside a function")
    return findings, gas_seen, sig_seen


def check_source(path: str, source: str) -> list[str]:
    return scan_source(path, source)[0]


def _files(root: str):
    for f in sorted(os.listdir(root)):
        if f.endswith(".py") and os.path.isfile(os.path.join(root, f)):
            yield f
    for d in DIRS:
        for dirpath, dirs, files in os.walk(os.path.join(root, d)):
            dirs[:] = sorted(x for x in dirs if x not in ("__pycache__", "node_modules"))
            for f in sorted(files):
                if f.endswith(".py"):
                    full = os.path.join(dirpath, f)
                    yield os.path.relpath(full, root).replace(os.sep, "/")


def table_findings() -> list[str]:
    out = []
    for key, reason in GAS_EXCEPTIONS.items():
        if reason.split(":", 1)[0] not in EXCEPTION_KINDS:
            out.append(f"GAS_EXCEPTIONS {key}: reason must start with one of {EXCEPTION_KINDS}")
    for key, reason in SIG_INVENTORY.items():
        if reason.split(":", 1)[0] not in SUBJECT_KINDS:
            out.append(f"SIG_INVENTORY {key}: reason must start with one of {SUBJECT_KINDS}")
    return out


def check_tree(root: str) -> list[str]:
    findings = table_findings()
    gas_seen: set = set()
    sig_seen: set = set()
    for rel in _files(root):
        with open(os.path.join(root, rel), encoding="utf-8") as fh:
            f, g, s = scan_source(rel, fh.read())
        findings.extend(f)
        gas_seen |= g
        sig_seen |= s
    for key in sorted(set(GAS_EXCEPTIONS) - gas_seen):
        findings.append(f"stale GAS_EXCEPTIONS entry {key}: it no longer reaches a signer")
    for key in sorted(set(SIG_INVENTORY) - sig_seen):
        findings.append(f"stale SIG_INVENTORY entry {key}: it no longer uses a server key")
    return findings


def main() -> int:
    root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    try:
        findings = check_tree(root)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"cannot read: {type(exc).__name__}: {exc}")
        print(2)
        return 2
    for line in findings:
        print(line)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
