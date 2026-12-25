#!/usr/bin/env python3
"""Without the database no key is refused as wrong and none is handed out.

The API compares a key with the ones it read from the database at its start. When
that read had failed, a customer's key got 403 "Invalid API key", and
POST /auth/signup answered with a key that was stored nowhere (ops
FIX-SCHLUESSEL-503-1225). This check reads app/ (AST, nothing is imported or
executed) and counts

- a route that hands out an API key and does not refuse with 503 when there is no
  pool, before its first return. Handing out means the route, or a function it
  calls by name, builds a string that begins with `mt_`;
- a function other than `_known_api_key` that compares with the loaded keys;
- a `_known_api_key` that does not answer 503 while the keys are not loaded;
- a function other than `load_api_keys` that says they are, or a `load_api_keys`
  that does not.

A refusal inside an `if`, a `for` or a `try` does not count, because it does not
run on every call.

Last line is the number of findings, or UNREADABLE with a reason. Exit 0 with
none, 1 with some, 2 when unreadable.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
METHODS = {"get", "post", "put", "patch", "delete"}
KEYS = {"API_KEYS", "API_KEY_DIGESTS"}


def _name(node) -> str:
    return getattr(node, "id", None) or getattr(node, "attr", None) or ""


def _names(node) -> set[str]:
    return {_name(n) for n in ast.walk(node)}


def _called(node) -> set[str]:
    return {_name(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)}


def _route(func) -> str | None:
    """The path when `func` is a route."""
    for d in func.decorator_list:
        if (isinstance(d, ast.Call) and getattr(d.func, "attr", "") in METHODS
                and d.args and isinstance(d.args[0], ast.Constant)):
            return str(d.args[0].value)
    return None


def _builds_a_key(func) -> bool:
    for n in ast.walk(func):
        first = (n.values[0] if isinstance(n, ast.JoinedStr) and n.values
                 else n.left if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add) else None)
        if isinstance(first, ast.Constant) and str(first.value).startswith("mt_"):
            return True
    return False


def _raises_503(stmts) -> bool:
    return any(isinstance(s, ast.Raise) and isinstance(s.exc, ast.Call)
               and any(isinstance(a, ast.Constant) and a.value == 503
                       for a in [*s.exc.args, *(k.value for k in s.exc.keywords)])
               for s in stmts)


def _is_pool_refusal(stmt) -> bool:
    """`if not db_pool: raise ... 503`, or the same with `db_pool is None`."""
    if not isinstance(stmt, ast.If) or not _raises_503(stmt.body):
        return False
    t = stmt.test
    if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
        return _name(t.operand) == "db_pool"
    return (isinstance(t, ast.Compare) and _name(t.left) == "db_pool" and isinstance(t.ops[0], ast.Is)
            and isinstance(t.comparators[0], ast.Constant) and t.comparators[0].value is None)


def _refusal_line(stmts, module: dict) -> int | None:
    """Line of the first statement that runs on every call and refuses without a pool."""
    for s in stmts:
        if _is_pool_refusal(s):
            return s.lineno
        if isinstance(s, (ast.With, ast.AsyncWith)):
            runs = [i.context_expr for i in s.items]
        elif isinstance(s, (ast.Assign, ast.Expr)):
            runs = [s.value]
        else:
            continue
        helpers = {c for r in runs for c in _called(r)} & set(module)
        if any(_is_pool_refusal(x) for h in helpers for x in module[h].body):
            return s.lineno
        if isinstance(s, (ast.With, ast.AsyncWith)) and (line := _refusal_line(s.body, module)):
            return line
    return None


def _modules(app: Path) -> dict[Path, dict]:
    """path -> name -> function, for the functions at the top level of each file."""
    return {p: {n.name: n for n in ast.parse(p.read_text(encoding="utf-8")).body if isinstance(n, FUNCTIONS)}
            for p in sorted(app.rglob("*.py"))}


def issuing_routes(modules: dict[Path, dict]) -> dict[str, tuple]:
    """route path -> (file, function), for every route that hands out a key."""
    functions = [f for m in modules.values() for f in m.values()]
    builders = {f.name for f in functions if _builds_a_key(f) and _route(f) is None}
    while more := {f.name for f in functions if _route(f) is None and _called(f) & builders} - builders:
        builders |= more
    return {_route(f): (p, f) for p, m in modules.items() for f in m.values()
            if _route(f) is not None and (_builds_a_key(f) or _called(f) & builders)}


def _compares_with_keys(func) -> bool:
    for n in ast.walk(func):
        if isinstance(n, ast.Compare) or (isinstance(n, ast.Call) and _name(n.func) == "matches"):
            if _names(n) & KEYS:
                return True
        if isinstance(n, (ast.For, ast.comprehension)) and _names(n.iter) & KEYS:
            return True
    return False


def _says_loaded(func) -> bool:
    return any(isinstance(n, ast.Assign) and "_api_keys_loaded" in {_name(t) for t in n.targets}
               and not (isinstance(n.value, ast.Constant) and n.value.value is False)
               for n in ast.walk(func))


def findings(app: Path) -> list[str]:
    modules = _modules(app)
    main = modules.get(app / "main.py", {})
    missing = {"_known_api_key", "load_api_keys"} - set(main)
    if missing:
        raise LookupError(f"app/main.py has no {', '.join(sorted(missing))}")
    routes = issuing_routes(modules)
    if not routes:
        raise LookupError("no route hands out a key: the pattern no longer fits")

    out = []
    for route, (path, func) in routes.items():
        refused = _refusal_line(func.body, modules[path])
        first_return = min((n.lineno for n in ast.walk(func) if isinstance(n, ast.Return)), default=0)
        if refused is None or refused > first_return:
            out.append(f"{path.relative_to(app.parent)}:{func.lineno}: {route} hands out a key "
                       "and does not refuse with 503 without a database")
    for path, module in modules.items():
        for name, func in module.items():
            where = f"{path.relative_to(app.parent)}:{func.lineno}: {name}"
            if name != "_known_api_key" and _compares_with_keys(func):
                out.append(f"{where} compares with the loaded keys itself, not through _known_api_key")
            if name != "load_api_keys" and _says_loaded(func):
                out.append(f"{where} says the keys are loaded, and only load_api_keys knows")
    if not any(isinstance(s, ast.If) and "_api_keys_loaded" in _names(s.test) and _raises_503(s.body)
               for s in main["_known_api_key"].body):
        out.append(f"app/main.py:{main['_known_api_key'].lineno}: _known_api_key does not answer 503 "
                   "while the keys are not loaded")
    if not _says_loaded(main["load_api_keys"]):
        out.append(f"app/main.py:{main['load_api_keys'].lineno}: load_api_keys does not say when the keys are loaded")
    return out


def main(argv: list[str]) -> int:
    try:
        found = findings((Path(argv[1]) if len(argv) > 1 else REPO) / "app")
    except (LookupError, OSError, SyntaxError) as e:
        print(f"UNREADABLE: {e}")
        return 2
    for line in found:
        print(line)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
