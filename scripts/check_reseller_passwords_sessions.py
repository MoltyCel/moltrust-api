#!/usr/bin/env python3
"""Reseller passwords pass the policy, and idle portal sessions end
(ops FIX-ASVS-4, ASVS 5.0 V6.2.1, V6.2.4, V6.2.11, V6.2.12, V6.4.1, V7.3.1, V7.5.2;
start passwords: ops RESELLER-PW-RESET-1223, FIX-RESELLER-CREATE-FELDER-1224).

Until 23.12.2026 a reseller password could be one character long, nobody could
change it, and a login of the admin page or the reseller portal lasted 24 hours
whether it was used or not. Until 24.12.2026 an admin typed in the start password,
and it stayed valid until somebody used it. Until 25.12.2026 a typed one was dropped
without a word and another one set, and an admin password over 72 bytes was
answered with 500 (ops FIX-ADMIN-PASSWORT-72BYTE-1225).

Read from the source with the AST:

  writers    every statement that sets reseller_accounts.password_hash is in a
             function that calls password_policy.check before it, and records
             when a start password expires
  generated  every file that calls create_reseller takes the password from
             password_policy.new_start_password
  refused    every route that calls create_reseller calls ignored_fields.refuse
             before it, so a typed password is answered with 422
  sessions   _resolve_session (reseller) and verify_session (admin) ask
             session_policy.idle
  start      _authenticate refuses a session for a start password, and
             _account_for refuses an expired one
  compared   every bcrypt.checkpw of a password from outside stands in a try that
             catches ValueError: bcrypt 5 raises above 72 bytes

Run: the policy refuses a short, a common and a company-name password and takes
a good one, two generated passwords differ and pass, a start password is valid for
at most MAX_START_DAYS, the idle limit is at most MAX_IDLE_MINUTES, and the installed
bcrypt with verify_password (admin) and _password_matches (reseller) takes a
72-byte password and refuses the same one with a byte more.

With --live, without credentials: the new routes answer 401, and every admin
route the served admin page reloads on a timer is in admin_auth.POLLED_PATHS.
A timer outside that list would keep an open tab logged in for 24 hours.

Last line is RESELLER PASSWORDS AND SESSIONS HELD, or the number of problems.
Exit 0, 1, and 2 when a source, the page or the API cannot be read.
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import password_policy, session_policy  # noqa: E402

MAX_IDLE_MINUTES = 30
MAX_START_DAYS = 7
RESELLER, ADMIN = "app/reseller.py", "app/admin_auth.py"
SETS_HASH = re.compile(
    r"\binsert\s+into\s+(?:public\.)?reseller_accounts\b[^)]*\bpassword_hash\b"
    r"|\bupdate\s+(?:public\.)?reseller_accounts\s+set\b(?:(?!\bwhere\b).)*\bpassword_hash\s*=",
    re.I | re.S)
ROUTE_METHODS = {"post", "put", "patch", "api_route"}
CHOSEN = re.compile(r"\bpassword_change_required\s*=\s*false\b", re.I)
TIMER = re.compile(r"setInterval\(.*", re.M)
ADMIN_CALL = re.compile(r"""api\(\s*['"](/admin/[^'"?]*)""")


class Unreadable(Exception):
    pass


def _name(call: ast.Call) -> str:
    f = call.func
    return f"{getattr(f.value, 'id', '')}.{f.attr}" if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _functions(tree: ast.AST):
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def hash_writers(rel: str, source: str) -> tuple[list[str], int]:
    """Problems, and how many statements that set the password hash were seen."""
    tree, problems, seen = ast.parse(source), [], 0
    functions = _functions(tree)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and SETS_HASH.search(node.value)):
            continue
        seen += 1
        around = [f for f in functions if f.lineno <= node.lineno <= f.end_lineno]
        checked = any(_name(c) == "password_policy.check" and c.lineno < node.lineno
                      for f in around for c in ast.walk(f) if isinstance(c, ast.Call))
        if not checked:
            problems.append(f"{rel}:{node.lineno}: sets a reseller password without password_policy.check")
        if "start_password_expires_at" not in node.value and not CHOSEN.search(node.value):
            problems.append(f"{rel}:{node.lineno}: sets a start password without an expiry")
    return problems, seen


def typed_start_password(rel: str, source: str) -> list[str]:
    """A caller of create_reseller that does not generate the password."""
    called = {_name(c).rsplit(".", 1)[-1] for c in ast.walk(ast.parse(source)) if isinstance(c, ast.Call)}
    if "create_reseller" in called and "new_start_password" not in called:
        return [f"{rel}: calls create_reseller without password_policy.new_start_password"]
    return []


def drops_unknown_fields(rel: str, source: str) -> list[str]:
    """A route that calls create_reseller and does not refuse unknown fields before it."""
    problems = []
    for fn in _functions(ast.parse(source)):
        if not any(isinstance(d, ast.Call) and _name(d).rsplit(".", 1)[-1] in ROUTE_METHODS
                   for d in fn.decorator_list):
            continue
        calls = [(c.lineno, _name(c)) for c in ast.walk(fn) if isinstance(c, ast.Call)]
        creates = [line for line, name in calls if name.rsplit(".", 1)[-1] == "create_reseller"]
        if creates and not any(name == "ignored_fields.refuse" and line < min(creates)
                               for line, name in calls):
            problems.append(f"{rel}:{fn.lineno}: {fn.name} creates a reseller without ignored_fields.refuse")
    return problems


def function_calls(rel: str, source: str, function: str, call: str) -> list[str]:
    fn = next((f for f in _functions(ast.parse(source)) if f.name == function), None)
    if fn is None:
        return [f"{rel}: {function} not found"]
    if not any(_name(c) == call for c in ast.walk(fn) if isinstance(c, ast.Call)):
        return [f"{rel}: {function} does not call {call}"]
    return []


def uncaught_compares(rel: str, source: str) -> tuple[list[str], int]:
    """Problems, and how many bcrypt.checkpw calls with a password from outside were seen."""
    tree = ast.parse(source)
    caught = {id(c) for t in ast.walk(tree) if isinstance(t, ast.Try)
              and any("ValueError" in {getattr(n, "id", "") for n in ast.walk(h.type)}
                      for h in t.handlers if h.type)
              for part in t.body for c in ast.walk(part)}
    calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call)
             and _name(c).rsplit(".", 1)[-1] == "checkpw"
             and not (c.args and isinstance(c.args[0], ast.Constant))]
    return [f"{rel}:{c.lineno}: bcrypt.checkpw without a ValueError handler"
            for c in calls if id(c) not in caught], len(calls)


def check_tree(root: pathlib.Path) -> list[str]:
    problems, writers, compares = [], 0, 0
    for folder in ("app", "agents", "scripts", "monitor"):
        for p in sorted((root / folder).rglob("*.py")):
            source = p.read_text(encoding="utf-8")
            if "password_hash" in source:
                found, seen = hash_writers(p.relative_to(root).as_posix(), source)
                problems += found
                writers += seen
            if "checkpw" in source:
                found, seen = uncaught_compares(p.relative_to(root).as_posix(), source)
                problems += found
                compares += seen
            if "create_reseller" in source:
                problems += typed_start_password(p.relative_to(root).as_posix(), source)
                problems += drops_unknown_fields(p.relative_to(root).as_posix(), source)
    if not writers:
        problems.append("no statement that sets a reseller password found")
    if not compares:
        problems.append("no bcrypt.checkpw of a password found")
    reseller = (root / RESELLER).read_text(encoding="utf-8")
    problems += function_calls(RESELLER, reseller, "_resolve_session", "session_policy.idle")
    problems += function_calls(RESELLER, reseller, "_authenticate", "PasswordChangeRequired")
    problems += function_calls(RESELLER, reseller, "_account_for", "StartPasswordExpired")
    problems += function_calls(ADMIN, (root / ADMIN).read_text(encoding="utf-8"),
                               "verify_session", "session_policy.idle")
    return problems


def check_policy() -> list[str]:
    def refused(password):
        try:
            password_policy.check(password, "acme-login", "Acme Trading AG", "it@acme.example")
        except password_policy.WeakPassword:
            return True
        return False

    problems = []
    for label, password in (("a 14-character password", "kv7-Tbn2-qLw9x"),
                            ("a common password", "passwordpassword"),
                            ("a password made of the company name", "AcmeTrading2026!")):
        if not refused(password):
            problems.append(f"policy: {label} is accepted")
    if refused("seven grey herons cross the canal"):
        problems.append("policy: a long passphrase is refused")
    first, second = password_policy.new_start_password(), password_policy.new_start_password()
    if first == second or refused(first):
        problems.append("policy: generated start passwords repeat or are refused")
    if password_policy.START_PASSWORD_VALID.days > MAX_START_DAYS:
        problems.append(f"a start password is valid for {password_policy.START_PASSWORD_VALID.days} days, "
                        f"more than {MAX_START_DAYS}")
    if session_policy.IDLE_MINUTES > MAX_IDLE_MINUTES:
        problems.append(f"idle limit is {session_policy.IDLE_MINUTES} minutes, more than {MAX_IDLE_MINUTES}")
    return problems


def check_long_password() -> list[str]:
    """Both password checks with the installed bcrypt, on a user that exists only in this process."""
    import bcrypt
    from app import admin_auth, reseller
    user, longest = "invariant-probe", "x" * 72
    hashed = bcrypt.hashpw(longest.encode(), bcrypt.gensalt(rounds=4)).decode()
    admin_auth.ADMIN_USERS[user] = {"hash": hashed, "role": "none"}
    problems = []
    try:
        for label, matches in (("admin", lambda pw: admin_auth.verify_password(user, pw)),
                               ("reseller", lambda pw: reseller._password_matches(pw, hashed))):
            for password, wanted in ((longest, True), (longest + "x", False)):
                try:
                    got = matches(password)
                except ValueError as exc:
                    got = type(exc).__name__
                if got is not wanted:
                    problems.append(f"{label}: a password of {len(password)} bytes gives {got}, not {wanted}")
    finally:
        del admin_auth.ADMIN_USERS[user]
    return problems


def polled_paths(script: str) -> set[str]:
    """The admin routes the page's timers load, read through the functions they call."""
    timers = TIMER.findall(script)
    if not timers:
        raise Unreadable("no timer found in the admin page script")
    paths = set()
    for timer in timers:
        for name in set(re.findall(r"\b(load\w+)\(", timer)):
            body = re.search(rf"^async function {name}\(.*?^}}", script, re.M | re.S)
            if body is None:
                raise Unreadable(f"{name} not found in the admin page script")
            paths |= set(ADMIN_CALL.findall(body.group(0)))
    if not paths:
        raise Unreadable("no admin route found behind the timers of the admin page")
    return paths


def check_live(api: str, web: str, request) -> list[str]:
    from app.admin_auth import POLLED_PATHS
    problems = []
    nobody = {"login": "invariant-probe-no-such-login", "password": "x", "new_password": "x"}
    for method, path, body in (("GET", "/reseller/sessions", None),
                               ("GET", "/admin/sessions", None),
                               ("POST", "/admin/reseller/tenant/invariant-probe/password", None),
                               ("POST", "/reseller/password", nobody)):
        status = request(method, api + path, json=body).status_code
        if status != 401:
            problems.append(f"live: {method} {path} without a login answers {status}, not 401")
    page = request("GET", f"{web}/admin/")
    src = re.search(r'src="(/assets/js/admin\.js[^"]*)"', page.text)
    if page.status_code != 200 or src is None:
        raise Unreadable(f"admin page answers {page.status_code}, script {'found' if src else 'missing'}")
    script = request("GET", web + src.group(1))
    if script.status_code != 200:
        raise Unreadable(f"admin page script answers {script.status_code}")
    return problems + [f"live: the admin page reloads {p} on a timer, POLLED_PATHS lacks it"
                       for p in sorted(polled_paths(script.text) - POLLED_PATHS)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", nargs=2, metavar=("API", "WEB"), help="also ask these addresses")
    a = ap.parse_args(argv)
    try:
        problems = check_tree(ROOT) + check_policy() + check_long_password()
        if a.live:
            import httpx
            with httpx.Client(timeout=20, headers={"User-Agent": "moltrust-selftest/1.0"}) as client:
                problems += check_live(a.live[0].rstrip("/"), a.live[1].rstrip("/"), client.request)
    except (OSError, SyntaxError, Unreadable, password_policy.ListUnavailable) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    except Exception as exc:
        if type(exc).__module__.split(".")[0] != "httpx":
            raise
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "RESELLER PASSWORDS AND SESSIONS HELD")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
