#!/usr/bin/env python3
"""A start of the API before PostgreSQL ends up like any other start.

The startup handlers that use the database pool do nothing while there is none.
app/main.py `_finish_db_start` repeats them once the database answers (ops
DEFEKT-API-START-OHNE-DB-1224). A handler added later and not repeated there
would be missing after such a start, without an error anywhere. This check reads
app/ (AST, nothing is imported or executed) and counts

- a startup handler that uses `db_pool` and is not called in `_finish_db_start`,
- a second place that creates the pool of app/main.py,
- a `startup` that does not hand a failed connect to `_retry_db_start`.

Seen is a use of `db_pool` in the handler itself. A handler that hides it in a
function of its own is not found.

Last line is the number of findings, or UNREADABLE with a reason. Exit 0 with
none, 1 with some, 2 when unreadable.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _own_nodes(func):
    """The nodes that run when `func` runs: not those of functions defined in it."""
    todo = list(func.body)
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (*FUNCTIONS, ast.Lambda)):
            todo += ast.iter_child_nodes(node)


def _names(nodes) -> set[str]:
    return {n.id if isinstance(n, ast.Name) else n.attr
            for n in nodes if isinstance(n, (ast.Name, ast.Attribute))}


def _calls(nodes) -> set[tuple[str, str]]:
    """(module, function) of each call; the module is "" for a plain name."""
    out = set()
    for n in nodes:
        if isinstance(n, ast.Call):
            if isinstance(n.func, ast.Name):
                out.add(("", n.func.id))
            elif isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name):
                out.add((n.func.value.id, n.func.attr))
    return out


def _is_startup_handler(func) -> bool:
    return any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "on_event"
               and d.args and getattr(d.args[0], "value", None) == "startup"
               for d in func.decorator_list)


def findings(app: Path) -> list[str]:
    handlers, main = [], {}
    for path in sorted(app.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        is_main = path == app / "main.py"
        if not is_main and "on_event" not in source:
            continue
        for node in ast.parse(source).body:
            if isinstance(node, FUNCTIONS):
                if is_main:
                    main[node.name] = node
                if _is_startup_handler(node):
                    handlers.append(("" if is_main else path.stem, node, path.relative_to(app.parent)))
    missing = {"startup", "_connect_db", "_finish_db_start"} - set(main)
    if missing or not handlers:
        raise LookupError(f"app/main.py has no {', '.join(sorted(missing)) or 'startup handler'}")

    out = []
    repeated = _calls(_own_nodes(main["_finish_db_start"]))
    for module, func, path in handlers:
        if "db_pool" in _names(_own_nodes(func)) and (module, func.name) not in repeated:
            out.append(f"{path}:{func.lineno}: {func.name} uses the pool at the start "
                       "and is not repeated in _finish_db_start")
    for name, func in main.items():
        if name != "_connect_db" and "create_pool" in _names(ast.walk(func)):
            out.append(f"app/main.py:{func.lineno}: {name} creates a pool besides _connect_db")
    caught = [n for h in _own_nodes(main["startup"]) if isinstance(h, ast.ExceptHandler) for n in ast.walk(h)]
    if ("", "_retry_db_start") not in _calls(caught):
        out.append(f"app/main.py:{main['startup'].lineno}: a failed connect in startup is not tried again")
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
