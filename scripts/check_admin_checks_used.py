#!/usr/bin/env python3
"""Every admin-key check under app/ stands in front of a route
(ops ADMIN-STUFEN-UNGENUTZT-1224).

app/admin_rbac.py held admin keys in three tiers from 09.05.2026 to
December 2026, and no route ever called it: the routes compared the header
with the one ADMIN_KEY themselves. A security review that reads the module
takes the tiers for the rule in force.

Read from app/ with the AST: a top-level function or class that reads the
header x-admin-key has to be reached from a route handler, from the module
level of app/main.py, or through functions and classes that are. References
are followed through the imports, so a function of the same name in another
file does not count.

Last line is ADMIN CHECKS USED, or the number of problems. Exit 0, 1, and 2
when a source cannot be read, or when no route or no admin check was found.
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_openapi_public import ADMIN_HEADER, METHODS, OTHER_APP  # noqa: E402

MAIN = "app/main.py"
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
Node = tuple[str, str]  # (file, top-level name)


def _file_of(module: str, files) -> str | None:
    base = module.replace(".", "/")
    return next((f for f in (f"{base}.py", f"{base}/__init__.py") if f in files), None)


def _imports(rel: str, tree: ast.AST, files) -> tuple[dict[str, Node], dict[str, str]]:
    """Local names of imported functions, and local names of imported modules."""
    names: dict[str, Node] = {}
    modules: dict[str, str] = {}
    package = rel.rsplit("/", 1)[0].split("/")
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            up = package[:len(package) - n.level + 1] if n.level else []
            base = ".".join([*up, *([n.module] if n.module else [])])
            for a in n.names:
                local = a.asname or a.name
                module = _file_of(f"{base}.{a.name}", files)
                source = _file_of(base, files)
                if module:
                    modules[local] = module
                elif source:
                    names[local] = (source, a.name)
        elif isinstance(n, ast.Import):
            for a in n.names:
                module = _file_of(a.name, files)
                if module:
                    modules[a.asname or a.name] = module
    return names, modules


def _is_route(call: ast.AST) -> bool:
    return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr in METHODS)


def _reads_header(node: ast.AST) -> bool:
    return any(isinstance(c, ast.Call) and any(
        isinstance(a, ast.Constant) and isinstance(a.value, str)
        and a.value.lower() == ADMIN_HEADER for a in c.args) for c in ast.walk(node))


def graph(sources: dict[str, str]):
    """(references per node, roots, nodes that read the admin header with their line)."""
    refs: dict[Node, set[Node]] = {}
    roots: set[Node] = set()
    checks: dict[Node, int] = {}
    for rel, text in sources.items():
        tree = ast.parse(text)
        names, modules = _imports(rel, tree, sources)
        own = {n.name for n in tree.body if isinstance(n, DEFS)}

        def used(node) -> set[Node]:
            out = set()
            for x in ast.walk(node):
                if isinstance(x, ast.Name):
                    if x.id in names:
                        out.add(names[x.id])
                    elif x.id in own:
                        out.add((rel, x.id))
                elif isinstance(x, ast.Attribute):
                    module = modules.get(ast.unparse(x.value))
                    if module:
                        out.add((module, x.attr))
            return out

        for n in tree.body:
            if isinstance(n, DEFS):
                refs[rel, n.name] = used(n)
                if any(_is_route(d) for d in n.decorator_list):
                    roots.add((rel, n.name))
                if _reads_header(n):
                    checks[rel, n.name] = n.lineno
            else:
                if rel == MAIN:
                    roots |= used(n)
                for c in ast.walk(n):
                    if _is_route(c):
                        roots |= used(c)
    return refs, roots, checks


def reached(refs: dict[Node, set[Node]], roots: set[Node]) -> set[Node]:
    seen, todo = set(), list(roots)
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo += refs.get(node, ())
    return seen


def check(sources: dict[str, str]) -> tuple[list[str], int, int]:
    """Problems, number of roots, number of admin checks."""
    refs, roots, checks = graph(sources)
    seen = reached(refs, roots)
    problems = [f"{rel}:{line} {name}: reads {ADMIN_HEADER}, and no route reaches it"
                for (rel, name), line in sorted(checks.items()) if (rel, name) not in seen]
    return problems, len(roots), len(checks)


def read_tree(root: pathlib.Path) -> dict[str, str]:
    return {rel: p.read_text(encoding="utf-8")
            for p in sorted((root / "app").rglob("*.py"))
            if (rel := p.relative_to(root).as_posix()) not in OTHER_APP}


def main() -> int:
    try:
        problems, roots, checks = check(read_tree(ROOT))
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    if not roots or not checks:
        print("UNREADABLE: no routes, or no admin-key check, found under app/")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "ADMIN CHECKS USED")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
