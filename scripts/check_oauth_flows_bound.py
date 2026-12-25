#!/usr/bin/env python3
"""OAuth flows are finished only by whoever started them, and the LinkedIn token
is kept only for the expected member (ops FIX-ASVS-5, ASVS V10.1.2).

Until 23.12.2026 GET /oauth/linkedin/start answered anybody with a valid state,
and the callback stored whatever token came back. GET /auth/github handed out
its state the same way, and its callback took that state from any browser.

Read from the source with the AST:

  callback   every route whose path ends in /callback claims its flow with the
             browser's cookie before anything else happens
  start      the LinkedIn start asks for the admin session first
  store      save_tokens checks the member before it writes, and no other place
             writes the linkedin_oauth table

With --live, asked of the running API without credentials: the LinkedIn start
answers 401, and a GitHub callback with a fresh state but without the cookie of
the browser that started it answers 403. The code in that probe is made up and
the refusal comes before GitHub is called.

Last line is OAUTH FLOWS BOUND, or the number of problems. Exit 0, 1, and 2
when a source or the API cannot be read.
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[1]
STORE = "app/linkedin_oauth.py"
START_GUARDS = {"/oauth/linkedin/start": "_get_admin_session",
                "/admin/oauth/linkedin/start": "_get_admin_session"}
METHODS = {"get", "post", "put", "patch", "delete", "api_route"}
# Calls a handler may make before the claim: they refuse or read the request.
HARMLESS = {"HTTPException", "JSONResponse", "cookie_from"}
WRITES_STORE = re.compile(
    r"\b(?:insert\s+into|update|delete\s+from)\s+(?:public\.)?linkedin_oauth\b", re.I)


def _name(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _routes(tree: ast.AST):
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        for d in fn.decorator_list:
            if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                    and d.func.attr in METHODS and d.args
                    and isinstance(d.args[0], ast.Constant)):
                yield d.args[0].value, fn


def _calls(fn) -> list[ast.Call]:
    """Calls of the body in source order; decorators and defaults left out."""
    out = [c for stmt in fn.body for c in ast.walk(stmt) if isinstance(c, ast.Call)]
    return sorted(out, key=lambda c: (c.lineno, c.col_offset))


def check_routes(source: str) -> tuple[list[str], set[str]]:
    problems, seen = [], set()
    for path, fn in _routes(ast.parse(source)):
        calls = _calls(fn)
        if path.rstrip("/").endswith("/callback"):
            seen.add(path)
            claim = next((c for c in calls if _name(c) == "claim"), None)
            if claim is None:
                problems.append(f"{path}: no claim of the flow")
                continue
            if not any(isinstance(c, ast.Call) and _name(c) == "cookie_from"
                       for a in claim.args for c in ast.walk(a)):
                problems.append(f"{path}: the claim does not take the browser's cookie")
            early = next((c for c in calls if (c.lineno, c.col_offset) <
                          (claim.lineno, claim.col_offset)
                          and _name(c) not in HARMLESS), None)
            if early is not None:
                problems.append(f"{path}: {_name(early)} at line {early.lineno} "
                                "runs before the claim")
        if path in START_GUARDS:
            seen.add(path)
            if not calls or _name(calls[0]) != START_GUARDS[path]:
                problems.append(f"{path}: {START_GUARDS[path]} is not the first call")
    return problems, seen


def check_store(source: str) -> list[str]:
    fn = next((n for n in ast.walk(ast.parse(source))
               if isinstance(n, ast.FunctionDef) and n.name == "save_tokens"), None)
    if fn is None:
        return [f"{STORE}: save_tokens not found"]
    names = [_name(c) for c in _calls(fn)]
    if "member_check" not in names or "execute" not in names:
        return [f"{STORE}: save_tokens does not check the member"]
    if names.index("execute") < names.index("member_check"):
        return [f"{STORE}: save_tokens writes before it checks the member"]
    if not any(isinstance(n, ast.Raise) for n in ast.walk(fn)):
        return [f"{STORE}: save_tokens never refuses"]
    return []


def store_writers(rel: str, source: str) -> list[str]:
    """Statements that write the token row, outside save_tokens."""
    tree = ast.parse(source)
    allowed = set()
    if rel == STORE:
        allowed = {id(c) for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == "save_tokens"
                   for c in ast.walk(n)}
    return [f"{rel}:{n.lineno}: writes linkedin_oauth outside save_tokens"
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and WRITES_STORE.search(n.value) and id(n) not in allowed]


def check_tree(root: pathlib.Path) -> list[str]:
    problems, seen = [], set()
    for folder in ("app", "agents", "scripts", "monitor"):
        for p in sorted((root / folder).rglob("*.py")):
            source = p.read_text(encoding="utf-8")
            rel = p.relative_to(root).as_posix()
            if "/callback" in source or "/oauth/linkedin/start" in source:
                found, routes = check_routes(source)
                problems += [f"{rel}: {f}" for f in found]
                seen |= routes
            if "linkedin_oauth" in source:
                problems += store_writers(rel, source)
    for path in sorted({*START_GUARDS, "/oauth/linkedin/callback",
                        "/auth/github/callback"} - seen):
        problems.append(f"{path}: route not found")
    return problems + check_store((root / STORE).read_text(encoding="utf-8"))


def check_live(base: str, get) -> list[str]:
    problems = []
    r = get(f"{base}/oauth/linkedin/start")
    if r.status_code != 401:
        problems.append(f"live: LinkedIn start without a login answers {r.status_code}, not 401")
    r = get(f"{base}/auth/github")
    if r.status_code == 503:
        return problems  # switched off, nothing to finish
    url = r.json()["redirect_url"]
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
    r = get(f"{base}/auth/github/callback?code=invariant-probe&state={state}")
    if r.status_code != 403:
        problems.append("live: a GitHub callback without the starting browser's cookie "
                        f"answers {r.status_code}, not 403")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="BASE", help="also ask the API at this address")
    a = ap.parse_args(argv)
    try:
        problems = check_tree(ROOT)
        if a.live:
            import httpx
            # httpx.get keeps no cookies between calls: each is a new browser.
            problems += check_live(a.live.rstrip("/"),
                                   lambda url: httpx.get(url, timeout=20))
    except (OSError, SyntaxError, KeyError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    except Exception as exc:
        if type(exc).__module__.split(".")[0] != "httpx":
            raise
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "OAUTH FLOWS BOUND")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
