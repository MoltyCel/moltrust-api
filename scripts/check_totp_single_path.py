#!/usr/bin/env python3
"""A TOTP code is accepted in one place and once, and no admin session starts
without one (ops FIX-ASVS-3, ASVS V6.5.1 and V6.3.3).

Until 23.12.2026 /admin/login recorded the codes it accepted and the three
/admin/reseller routes had a second check that did not, so one code worked
there as often as it was sent. The login itself took a password alone as long
as ADMIN_TOTP_REQUIRED was not "1", which was the default.

Read from the source with the AST:

  one path   totp_at and matching_step are called in app/totp.py only, and
             nothing else in app/ hands SHA-1 to an HMAC
  once       totp.spend inserts the time step with ON CONFLICT DO NOTHING
             RETURNING and refuses when nothing comes back
  routes     every function that reads a TOTP secret uses the code up before it
             writes anything; the status route, which takes no code, is exempt
  login      create_session is called in admin_login only, after a refusal that
             depends on the second factor and on nothing else
  portal     _issue_session is called in reseller_login only, after
             reseller_totp.require at the same level, and require returns for
             totp.OK alone
  no switch  ADMIN_TOTP_REQUIRED is not read anywhere

The portal rule is from 25.12.2026: until then a password alone opened the
reseller portal, which shows the invoice amounts (ASVS V6.3.3).

Last line is TOTP SINGLE PATH, or the number of problems. Exit 0, 1, and 2
when a source cannot be read.
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
HOME = "app/totp.py"
PRIMITIVES = {"totp_at", "matching_step"}
SPENDERS = {"spend", "_spend_code"}
WRITES = {"execute", "executemany", "_store_secret", "create_session"}
# Reads whether a secret exists and answers yes or no; it takes no code.
NO_CODE = {("app/reseller_admin.py", "totp_status")}
# The functions the rule is about. One that is renamed or gone is a problem,
# so the check cannot pass by finding nothing.
EXPECTED = {("app/admin_totp.py", "_check"), ("app/reseller_admin.py", "totp_enroll"),
            ("app/reseller_admin.py", "totp_confirm"), ("app/reseller_admin.py", "elevate"),
            ("app/reseller_totp.py", "check"), ("app/reseller_totp.py", "require"),
            ("app/reseller.py", "reseller_login")}
SWITCH = "ADMIN_TOTP_" + "REQUIRED"
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _name(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _calls(node: ast.AST) -> list[ast.Call]:
    found = [c for c in ast.walk(node) if isinstance(c, ast.Call)]
    return sorted(found, key=lambda c: (c.lineno, c.col_offset))


def _functions(tree: ast.AST):
    return [n for n in ast.walk(tree) if isinstance(n, FUNCS)]


def check_home(source: str) -> list[str]:
    fn = next((f for f in _functions(ast.parse(source)) if f.name == "spend"), None)
    if fn is None:
        return [f"{HOME}: spend not found"]
    problems = []
    names = [_name(c) for c in _calls(fn)]
    if "matching_step" not in names:
        problems.append(f"{HOME}: spend does not compare the code")
    sql = " ".join(n.value for n in ast.walk(fn)
                   if isinstance(n, ast.Constant) and isinstance(n.value, str)).upper()
    if not all(w in sql for w in ("INSERT INTO ADMIN_TOTP_USED",
                                  "ON CONFLICT DO NOTHING RETURNING")):
        problems.append(f"{HOME}: spend does not record the time step")
    # if got is None: return REPLAYED
    refuses = any(
        isinstance(n, ast.If) and isinstance(n.test, ast.Compare)
        and isinstance(n.test.ops[0], ast.Is)
        and any(isinstance(b, ast.Return) and getattr(b.value, "id", "") == "REPLAYED"
                for b in n.body)
        for n in ast.walk(fn))
    if not refuses:
        problems.append(f"{HOME}: spend does not refuse a recorded step")
    return problems


def check_file(rel: str, source: str) -> tuple[list[str], set[tuple[str, str]]]:
    """Problems in one file outside app/totp.py, and the EXPECTED functions seen."""
    tree = ast.parse(source)
    problems, seen = [], set()
    for c in _calls(tree):
        if _name(c) in PRIMITIVES:
            problems.append(f"{rel}:{c.lineno}: {_name(c)} is called outside {HOME}")
        if _name(c) == "new" and any(isinstance(a, ast.Attribute) and a.attr == "sha1"
                                     for a in [*c.args, *(k.value for k in c.keywords)]):
            problems.append(f"{rel}:{c.lineno}: a second HMAC-SHA1 outside {HOME}")
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and n.value == SWITCH:
            problems.append(f"{rel}:{n.lineno}: {SWITCH} is read again")
    for fn in _functions(tree):
        calls = _calls(fn)
        names = [_name(c) for c in calls]
        if "_read_secret" in names and (rel, fn.name) not in NO_CODE:
            seen.add((rel, fn.name))
            spent = next((i for i, n in enumerate(names) if n in SPENDERS), None)
            wrote = next((i for i, n in enumerate(names) if n in WRITES), None)
            if spent is None:
                problems.append(f"{rel}: {fn.name} reads a TOTP secret and spends no code")
            elif wrote is not None and wrote < spent:
                problems.append(f"{rel}: {fn.name} writes before the code is spent")
        if fn.name == "_spend_code":
            raises = sum(isinstance(n, ast.Raise) for n in ast.walk(fn))
            if "spend" not in names or raises < 2:
                problems.append(f"{rel}: _spend_code does not refuse used and wrong codes")
        if (rel, fn.name) == ("app/reseller_totp.py", "require"):
            seen.add((rel, fn.name))
            problems += check_require(rel, fn)
        if "_issue_session" in names:
            if (rel, fn.name) != ("app/reseller.py", "reseller_login"):
                problems.append(f"{rel}: {fn.name} starts a reseller session")
            else:
                seen.add((rel, fn.name))
                problems += check_portal_login(rel, fn)
        if "create_session" in names and fn.name != "create_session":
            if fn.name != "admin_login":
                problems.append(f"{rel}: {fn.name} starts an admin session")
            else:
                seen.add((rel, fn.name))
                problems += check_login(rel, fn)
    return problems, seen


def check_portal_login(rel: str, fn) -> list[str]:
    """`await reseller_totp.require(...)` as a statement of the block that also
    issues the session, before it: not under an if, not in a try."""
    def is_require(s):
        return (isinstance(s, ast.Expr) and isinstance(s.value, ast.Await)
                and isinstance(s.value.value, ast.Call) and _name(s.value.value) == "require")

    for block in [n.body for n in ast.walk(fn) if isinstance(n, (ast.AsyncWith, *FUNCS))]:
        issues = [i for i, s in enumerate(block)
                  if not isinstance(s, (ast.AsyncWith, ast.With))
                  and any(_name(c) == "_issue_session" for c in _calls(s))]
        if issues:
            if any(is_require(s) for s in block[:min(issues)]):
                return []
            break
    return [f"{rel}: reseller_login starts a session without the second factor"]


def check_require(rel: str, fn) -> list[str]:
    """result = await check(...), and the last statement refuses all but totp.OK."""
    last = fn.body[-1]
    good = (isinstance(last, ast.If) and isinstance(last.test, ast.Compare)
            and isinstance(last.test.ops[0], ast.NotEq)
            and getattr(last.test.comparators[0], "attr", "") == "OK"
            and isinstance(last.body[-1], ast.Raise))
    asks = any(_name(c) == "check" for c in _calls(fn))
    returns = any(isinstance(n, ast.Return) for n in ast.walk(fn))
    return [] if good and asks and not returns else [f"{rel}: require lets a login pass without a good code"]


def check_login(rel: str, fn) -> list[str]:
    """`ok, _ = await admin_totp.check(...)` then `if not ok:` ending in raise,
    both before create_session."""
    session = next(c.lineno for c in _calls(fn) if _name(c) == "create_session")
    for a in fn.body:
        if not (isinstance(a, ast.Assign) and isinstance(a.value, ast.Await)
                and isinstance(a.value.value, ast.Call) and _name(a.value.value) == "check"
                and isinstance(a.targets[0], ast.Tuple)):
            continue
        ok = getattr(a.targets[0].elts[0], "id", None)
        for i in fn.body:
            if (isinstance(i, ast.If) and a.lineno < i.lineno < session
                    and isinstance(i.test, ast.UnaryOp) and isinstance(i.test.op, ast.Not)
                    and getattr(i.test.operand, "id", "") == ok
                    and isinstance(i.body[-1], ast.Raise)):
                return []
        return [f"{rel}: admin_login does not refuse on the second factor alone"]
    return [f"{rel}: admin_login does not check the second factor"]


def check_tree(root: pathlib.Path) -> list[str]:
    home = root / HOME
    problems = (check_home(home.read_text(encoding="utf-8")) if home.exists()
                else [f"{HOME} not found"])
    seen: set[tuple[str, str]] = set()
    for p in sorted((root / "app").rglob("*.py")):
        rel = p.relative_to(root).as_posix()
        if rel == HOME:
            continue
        found, here = check_file(rel, p.read_text(encoding="utf-8"))
        problems += found
        seen |= here
    for rel, name in sorted({*EXPECTED, ("app/main.py", "admin_login")} - seen):
        problems.append(f"{rel}: {name} not found")
    return problems


def main() -> int:
    try:
        problems = check_tree(ROOT)
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "TOTP SINGLE PATH")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
