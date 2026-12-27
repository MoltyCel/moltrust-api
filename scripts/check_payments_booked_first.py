#!/usr/bin/env python3
"""No script pays from our wallets without booking the payment itself.

f-abfluss-gebucht finds a transfer without a row the day after. This check
finds the script that would cause it, before it runs. It reads every Python,
JavaScript and shell file outside tests, packages and docs and reports:

  signs        a Python function signs a TransferWithAuthorization and does not
               hand the sending to payment_booking.pay(), or does so only in a
               branch. Booking under `if status == 200` was the defect: a 402
               can follow a payment that went through.
  own-insert   a file writes into pool_spend by itself. Two writers with their
               own idea of when to book is how it started.
  taskmarket   a file builds a paying taskmarket command that does not go
               through taskmarket_pay.py. The CLI pays and books nothing.
  hash-late    a JavaScript file broadcasts a transaction and waits for the
               receipt before it has written the hash down.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read or when none of the known payers was found: a check that
no longer recognises them would be green for the wrong reason.
"""
from __future__ import annotations

import ast
import os
import re
import sys

SKIP_DIRS = {".git", "node_modules", "tests", "packages", "sdk", "docs", "venv", ".venv", "__pycache__"}
SUFFIXES = (".py", ".js", ".cjs", ".mjs", ".sh")
THIS = "scripts/check_payments_booked_first.py"

# Writers of pool_spend, each with its reason.
WRITERS = {
    "scripts/payment_booking.py": "the one path for payments",
    "scripts/dauerrunde_auszahlung.py": "books the proof lines of dauerrunde_zahle.cjs, whatever its exit code",
}
# Files that sign the authorization and are known to do so.
KNOWN_PAYERS = {"scripts/x402_self_payment.py", "scripts/gate_proof.py", "scripts/dauerrunde_zahle.cjs"}

# Vectors, not payments: nothing here is ever sent.
NOT_PAYING = {"scripts/make_foreign_proof_vectors.py": "signs test vectors with throwaway keys"}

SIGNING_CALLS = {"sign_message", "sign_typed_data", "unsafe_sign_hash"}
INSERT = re.compile(r"insert\s+into\s+pool_spend", re.I)
VERBS = (r"(?:create|update|accept|accept-submissions|accept-bid|accept-pitch|cancel|refund-expired|"
         r"reject-submission|reject-all-submissions|rate|evaluator|top-up|settle|settler|pause|resume|close|finish)")
SHELL_CALL = re.compile(r"taskmarket(?:@[\w.\-]+)?\s+(?:task|campaign)\s+" + VERBS + r"\b")
LIST_CALL = re.compile(r"""["'](?:task|campaign)["']\s*,\s*["']""" + VERBS + r"""["']""")
BROADCAST = re.compile(r"\.(?:writeContract|sendTransaction|sendRawTransaction)\(")


def _strings(node: ast.AST) -> list[ast.Constant]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _docstrings(tree: ast.AST) -> set[int]:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
            first = n.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                out.add(id(first.value))
    return out


def _call_name(n: ast.AST) -> str:
    if not isinstance(n, ast.Call):
        return ""
    return n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")


def _is_pay(n: ast.AST) -> bool:
    return (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "pay"
            and isinstance(n.func.value, ast.Name) and n.func.value.id == "payment_booking")


def _unconditional(body: list[ast.stmt]) -> bool:
    """payment_booking.pay() is reached on every way through `body` that gets
    this far: in the body itself or in a try, never inside an if or a loop."""
    for st in body:
        if isinstance(st, ast.Try):
            if _unconditional(st.body):
                return True
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            if _unconditional(st.body):
                return True
        elif isinstance(st, (ast.Assign, ast.AnnAssign, ast.Expr, ast.Return)):
            if any(_is_pay(n) for n in ast.walk(st)):
                return True
    return False


def check_python(path: str, source: str) -> list[str]:
    tree = ast.parse(source, filename=path)
    out, docs = [], _docstrings(tree)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or path in NOT_PAYING:
            continue
        signs = [n.lineno for n in ast.walk(fn) if _call_name(n) in SIGNING_CALLS]
        typed = any(s.value == "TransferWithAuthorization" for s in _strings(fn))
        if signs and typed and not _unconditional(fn.body):
            out.append(f"{path}:{max(signs)} signs: {fn.name} signs a payment and does not send it "
                       f"through payment_booking.pay()")
    # Adjacent pieces of one text count together, so join what an f-string or a
    # `+` keeps apart before looking for a command in it.
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            if INSERT.search(n.value) and path not in WRITERS:
                out.append(f"{path}:{n.lineno} own-insert: writes pool_spend itself")
        if isinstance(n, (ast.JoinedStr, ast.Constant)) and id(n) not in docs:
            text = "".join(s.value for s in _strings(n)) if isinstance(n, ast.JoinedStr) else n.value
            if isinstance(text, str) and SHELL_CALL.search(text) and "taskmarket_pay.py" not in text:
                out.append(f"{path}:{n.lineno} taskmarket: paying command without taskmarket_pay.py")
    lines = source.splitlines()
    for i, line in enumerate(lines, 1):
        if LIST_CALL.search(line.split("#", 1)[0]) and path != "scripts/taskmarket_pay.py":
            out.append(f"{path}:{i} taskmarket: paying command without taskmarket_pay.py")
    return out


def check_text(path: str, source: str) -> list[str]:
    """JavaScript and shell, comments removed."""
    marker = r"^\s*#.*$" if path.endswith(".sh") else r"^\s*//.*$"
    code = re.sub(marker, "", source, flags=re.M)
    out = []

    def line(pos: int) -> int:
        return code.count("\n", 0, pos) + 1

    for m in INSERT.finditer(code):
        if path not in WRITERS:
            out.append(f"{path}:{line(m.start())} own-insert: writes pool_spend itself")
    for m in list(SHELL_CALL.finditer(code)) + list(LIST_CALL.finditer(code)):
        start = code.rfind("\n\n", 0, m.start()) + 1
        if "taskmarket_pay.py" not in code[start:m.start()]:
            out.append(f"{path}:{line(m.start())} taskmarket: paying command without taskmarket_pay.py")
    for m in BROADCAST.finditer(code):
        wait = code.find("waitForTransactionReceipt(", m.end())
        written = code.find("appendFileSync(", m.end())
        if wait != -1 and not (written != -1 and written < wait):
            out.append(f"{path}:{line(m.start())} hash-late: waits for the receipt before the hash is written down")
    return out


def check_tree(root: str) -> tuple[list[str], set[str]]:
    """(findings, files read)."""
    findings, seen = [], set()
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if not name.endswith(SUFFIXES):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if rel == THIS:
                continue
            with open(full, encoding="utf-8") as fh:
                source = fh.read()
            seen.add(rel)
            findings += check_python(rel, source) if name.endswith(".py") else check_text(rel, source)
    return findings, seen


def main(root: str | None = None) -> int:
    root = root or os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    try:
        findings, seen = check_tree(root)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"cannot read: {type(exc).__name__}: {exc}")
        print(2)
        return 2
    if not KNOWN_PAYERS <= seen:
        print(f"known payers not found: {sorted(KNOWN_PAYERS - seen)}")
        print(2)
        return 2
    for f in findings:
        print(f)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
