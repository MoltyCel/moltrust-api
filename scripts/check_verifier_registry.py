#!/usr/bin/env python3
"""Every verifier is registered, and every field it trusts is bound.

A verifier checks a signature or a proof and then hands on fields of its
input as if they had been checked. A field that is neither covered by the
signature nor compared to something the verifier already knows is trusted
for free: the signature holds, and the field says whatever the caller wrote.
Instances of the class (ops KLASSEN-SWEEP-1219, class K6): POST
/identity/bridge verified the bound wallet over a message without the
external DID it then recorded; @moltrust/verify verifyOutput did not
recompute the leaf (DEFEKT-VERIFY-1219); the x402 hook did not compare
resource.url to the served resource (X402-RESOURCE-HOOK-1216).

docs/verifiers/registry.yaml declares each verifier: file, function, the
fields the signature covers (`signed`), and for each field the function
trusts one binding:

  signed              the field is in `signed`
  compared:<where>    compared to a value the verifier holds already
  leave:<reason>      deliberately not bound, with the reason

This check
  (a) reads app/, packages/x402-py and sdk/python with the AST and finds
      every function that calls a signature or proof primitive (PRIMITIVES,
      JWT_ROOTS) or a registered wrapper (`wrapper: true`); one that is not
      in the registry is a finding;
  (b) reports a registry entry whose trusted field has no binding, or says
      `signed` for a field that is not in `signed`;
  (c) reports an entry whose file or function no longer exists.

It does not check cryptography and it does not prove a binding holds; the
tests per verifier do that. It makes "what does this verifier trust" a
declared table, so a new verifier or a new trusted field is a review item.
scripts/check_verifier_one_source.py is a different question (two copies of
the public registry-proof verifier are byte-identical) and stays.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read or the scan sees no file.
"""
from __future__ import annotations

import ast
import os
import re
import sys

import yaml

REGISTRY = "docs/verifiers/registry.yaml"
DIRS = ("app", "packages/x402-py", "sdk/python")
SKIP_DIRS = {"tests", "test", "__pycache__", "node_modules", ".venv", "venv", "build", "dist"}
MODULE = "<module>"

# Calls that check a signature or recover a signer, by the name the code
# uses: a bare name or the last attribute (`Account.recover_message`,
# `key.verify`, `nacl VerifyKey(...).verify`).
PRIMITIVES = {
    "verify",                               # Ed25519 / ECDSA / RSA / VerifyKey / ML-DSA
    "recover_message",                      # eth_account
    "recover_typed_data",
    "recover_transaction",
    "recover_public_key_from_msg_hash",     # eth_keys
    "_recover_hash",
    "ecrecover",
    "verify_jws_signature",                 # app/foreign_proof/common.py
}
# `<root>....decode(...)` with one of these roots is a JWS/JWT verification.
JWT_ROOTS = {"jwt", "jws", "jose", "jwcrypto"}
JWT_CALLS = {"decode", "decode_complete"}

BINDING = re.compile(r"^(signed|compared:\S.*|leave:\S.*)$")


class Unreadable(Exception):
    """The check could not be made. Not a verdict."""


def _call_name(func: ast.AST) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _root(node: ast.AST) -> str | None:
    while True:
        if isinstance(node, ast.Attribute):
            node = node.value
        elif isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Name):
            return node.id
        else:
            return None


def _is_check(call: ast.Call, wrappers: set[str]) -> str | None:
    """The name under which `call` counts as a signature check, else None."""
    name = _call_name(call.func)
    if name is None:
        return None
    if name in PRIMITIVES or name in wrappers:
        # A bare `verify(...)` is a local function of that name as often as a
        # primitive; only the attribute form is the primitive. Wrappers and
        # the other names count in both forms.
        if name == "verify" and not isinstance(call.func, ast.Attribute):
            return None
        return name
    if (name in JWT_CALLS and isinstance(call.func, ast.Attribute)
            and (_root(call.func.value) or "").lower() in JWT_ROOTS):
        return f"{_root(call.func.value)}...{name}"
    return None


def discover_source(path: str, source: str, wrappers: set[str] = frozenset()) -> list[tuple[str, str, int, str]]:
    """(path, function, line, callee) for each check call in one file.

    The function is the innermost def around the call; a call outside any
    def is reported under MODULE.
    """
    tree = ast.parse(source, filename=path)
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = _is_check(node, set(wrappers))
        if callee is None:
            continue
        around = [f for f in funcs if f.lineno <= node.lineno <= (f.end_lineno or f.lineno)]
        if around:
            fn = min(around, key=lambda f: (f.end_lineno or f.lineno) - f.lineno).name
        else:
            fn = MODULE
        # A wrapper calling itself is no new verifier.
        if fn == callee:
            continue
        out.append((path, fn, node.lineno, callee))
    return out


def _py_files(root: str):
    seen = 0
    for d in DIRS:
        base = os.path.join(root, d)
        for dirpath, dirnames, files in os.walk(base):
            dirnames[:] = sorted(x for x in dirnames if x not in SKIP_DIRS)
            for f in sorted(files):
                if not f.endswith(".py") or f.startswith("test_") or f == "conftest.py":
                    continue
                seen += 1
                full = os.path.join(dirpath, f)
                yield os.path.relpath(full, root).replace(os.sep, "/"), full
    if not seen:
        raise Unreadable(f"no Python file under {', '.join(DIRS)}")


def discover_tree(root: str, wrappers: set[str] = frozenset()) -> list[tuple[str, str, int, str]]:
    found = []
    for rel, full in _py_files(root):
        with open(full, encoding="utf-8") as fh:
            found.extend(discover_source(rel, fh.read(), wrappers))
    return found


def load_registry(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except (OSError, yaml.YAMLError) as exc:
        raise Unreadable(f"{path}: {type(exc).__name__}: {exc}") from exc
    entries = (data or {}).get("verifiers") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise Unreadable(f"{path}: no `verifiers` list")
    return entries


def wrappers_of(entries: list[dict]) -> set[str]:
    return {e["function"] for e in entries
            if isinstance(e, dict) and e.get("wrapper") is True and isinstance(e.get("function"), str)}


def check_entries(entries: list[dict]) -> list[str]:
    """(b): shape, and a binding for every trusted field."""
    findings = []
    seen_ids: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()
    for i, e in enumerate(entries):
        where = f"registry[{i}]"
        if not isinstance(e, dict):
            findings.append(f"{where} is not a mapping")
            continue
        vid, file, fn = e.get("id"), e.get("file"), e.get("function")
        if not (isinstance(vid, str) and isinstance(file, str) and isinstance(fn, str)):
            findings.append(f"{where} needs id, file and function as strings")
            continue
        where = f"{vid} ({file}:{fn})"
        if vid in seen_ids:
            findings.append(f"{where}: duplicate id")
        if (file, fn) in seen_keys:
            findings.append(f"{where}: duplicate file/function")
        seen_ids.add(vid)
        seen_keys.add((file, fn))
        signed = e.get("signed")
        trusted = e.get("trusted")
        if not isinstance(signed, list) or not all(isinstance(s, str) for s in signed):
            findings.append(f"{where}: `signed` must be a list of field names")
            signed = []
        if not isinstance(trusted, dict):
            findings.append(f"{where}: `trusted` must be a mapping field -> binding")
            continue
        for field, binding in trusted.items():
            if not isinstance(binding, str) or not BINDING.match(binding.strip()):
                findings.append(f"{where}: trusted field {field!r} has no binding "
                                f"(signed | compared:<where> | leave:<reason>), got {binding!r}")
            elif binding.strip() == "signed" and field not in signed:
                findings.append(f"{where}: trusted field {field!r} says signed, but `signed` does not list it")
    return findings


def _defined(root: str, file: str, fn: str) -> bool | None:
    """Whether `fn` is defined in `file`; None when the file is missing."""
    full = os.path.join(root, file)
    if not os.path.isfile(full):
        return None
    with open(full, encoding="utf-8") as fh:
        src = fh.read()
    if file.endswith(".py"):
        tree = ast.parse(src, filename=file)
        return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fn
                   for n in ast.walk(tree))
    # JavaScript / TypeScript: a declaration or an assignment of the name.
    pat = re.compile(rf"(\bfunction\s+{re.escape(fn)}\s*\(|\b{re.escape(fn)}\s*[=:]\s*(async\s*)?(function\b|\())")
    return bool(pat.search(src))


def check_stale(root: str, entries: list[dict]) -> list[str]:
    """(c): every entry still points at a function that exists."""
    findings = []
    for e in entries:
        if not isinstance(e, dict) or not isinstance(e.get("file"), str) or not isinstance(e.get("function"), str):
            continue
        state = _defined(root, e["file"], e["function"])
        if state is None:
            findings.append(f"{e.get('id')}: stale entry, file {e['file']} does not exist")
        elif not state:
            findings.append(f"{e.get('id')}: stale entry, {e['file']} defines no {e['function']}")
    return findings


def check_registered(found: list[tuple[str, str, int, str]], entries: list[dict]) -> list[str]:
    """(a): every discovered verifier has an entry."""
    keys = {(e.get("file"), e.get("function")) for e in entries if isinstance(e, dict)}
    findings = []
    reported: set[tuple[str, str]] = set()
    for path, fn, line, callee in sorted(found):
        if (path, fn) in keys or (path, fn) in reported:
            continue
        reported.add((path, fn))
        findings.append(f"{path}:{line} {fn} calls {callee} and is not in {REGISTRY}")
    return findings


def check_tree(root: str, registry: str | None = None) -> list[str]:
    entries = load_registry(registry or os.path.join(root, REGISTRY))
    found = discover_tree(root, wrappers_of(entries))
    return check_entries(entries) + check_stale(root, entries) + check_registered(found, entries)


def main() -> int:
    root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    try:
        findings = check_tree(root)
    except (Unreadable, OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"UNREADABLE {type(exc).__name__}: {exc}")
        print(2)
        return 2
    for line in findings:
        print(line)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
