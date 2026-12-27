#!/usr/bin/env python3
"""No GET route writes to the database without an entry that says why
(ops FIX-ASVS-6, ASVS V3.5.3).

Until 23.12.2026 GET /swarm/propagate/{did} deleted the DID's trust_score_cache
row and recomputed the score, for anybody and as often as asked. A GET is sent
by crawlers, link previews and scanners walking the OpenAPI, and nobody expects
it to change anything.

Read from the source with the AST: every handler under app/ registered for GET
or HEAD, together with the functions of app/ it calls (same module, `from app.x
import f`, `module.f`), is searched for INSERT, UPDATE, DELETE and TRUNCATE.
Each statement found has to be listed for that route in
config/get_route_writes.json as "VERB table", with a reason. An entry the
source no longer needs is a problem too, so the list cannot outlive its cause.

A route in MAILED takes no entry at all: its link goes out by mail, and some mail
servers open every link of a mail to check it. Until 25.12.2026 GET
/billing/confirm-email confirmed the address that way, with an entry in the list
(ops FIX-MAILLINK-KLICK-1225).

Not seen: a write behind a method of an object, a callable handed over as a
value, a table name put together at run time (reported as "?"), or middleware.

With --live, asked of the running API without credentials: GET
/swarm/propagate/<did> answers 405 and POST 403. Neither reaches the database.

Last line is GET ROUTES READ ONLY, or the number of problems. Exit 0, 1, and 2
when a source or the API cannot be read.
"""
from __future__ import annotations

import argparse
import ast
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXCEPTIONS = "config/get_route_writes.json"
MAILED = frozenset({"/billing/confirm-email"})
PROBE = "/swarm/propagate/did:moltrust:0000000000000000"
WRITE = re.compile(
    r"\b(?:(INSERT)\s+INTO|(DELETE)\s+FROM|(TRUNCATE)(?:\s+TABLE)?|(UPDATE)(?=\s+(?:ONLY\s+)?[\w.\"{}]+"
    r"(?:\s+(?:AS\s+)?\w+)?\s+SET\b))\s+(?:ONLY\s+)?(?:public\.)?\"?(\w+|\{\})", re.I)
FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)


def _text(node: ast.AST) -> str | None:
    """The text of a string literal; {} stands for a value put in at run time."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _text(node.left), _text(node.right)
        if left is not None or right is not None:
            return (left if left is not None else "{}") + (right if right is not None else "{}")
    return None


def writes_in(node: ast.AST) -> set[str]:
    """"VERB table" for every write statement in the string literals of a node."""
    out: set[str] = set()

    def visit(n):
        text = _text(n)
        if text is not None:
            for m in WRITE.finditer(text):
                verb = next(g for g in m.groups()[:4] if g).upper()
                table = m.group(5).lower()
                out.add(f"{verb} {'?' if table == '{}' else table}")
            return
        body = list(ast.iter_child_nodes(n))
        if isinstance(n, (*FUNC, ast.ClassDef)) and ast.get_docstring(n, clean=False) is not None:
            body.remove(n.body[0])
        for c in body:
            visit(c)

    visit(node)
    return out


class Module:
    def __init__(self, name: str, source: str, is_package: bool = False):
        self.name, self.tree = name, ast.parse(source)
        self.package = name if is_package else name.rpartition(".")[0]
        self.functions = {n.name: n for n in self.tree.body if isinstance(n, FUNC)}
        self.imports = self._imports(self.tree.body)
        # Module-level statements such as SQL = "DELETE ...", used by name.
        self.constants: dict[str, set[str]] = {}
        for n in self.tree.body:
            if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
                found = writes_in(n.value)
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                    if found and isinstance(t, ast.Name):
                        self.constants[t.id] = found

    def _imports(self, nodes) -> dict[str, tuple[str, str | None]]:
        """Local name -> (module, attribute), attribute None for a module."""
        out: dict[str, tuple[str, str | None]] = {}
        for top in nodes:
            # A function's own imports are read when the function is followed.
            if isinstance(top, (*FUNC, ast.ClassDef)):
                continue
            for n in ast.walk(top):
                if isinstance(n, ast.Import):
                    for a in n.names:
                        if a.asname:
                            out[a.asname] = (a.name, None)
                elif isinstance(n, ast.ImportFrom):
                    base = n.module or ""
                    if n.level:
                        up = self.package.split(".")
                        up = up[:len(up) - n.level + 1]
                        base = ".".join([*up, *([base] if base else [])])
                    for a in n.names:
                        out[a.asname or a.name] = (base, a.name)
        return out


def load(root: pathlib.Path) -> dict[str, Module]:
    modules = {}
    for p in sorted((root / "app").rglob("*.py")):
        parts = p.relative_to(root).with_suffix("").parts
        package = parts[-1] == "__init__"
        name = ".".join(parts[:-1] if package else parts)
        modules[name] = Module(name, p.read_text(encoding="utf-8"), package)
    return modules


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _resolve(modules, module: Module, imports, dotted: str):
    """(module, name) of app/ that a dotted name in this module stands for."""
    head, _, rest = dotted.partition(".")
    if not rest and (head in module.functions or head in module.constants) and head not in imports:
        return module, head
    if head in imports:
        base, attr = imports[head]
        full = ".".join(x for x in (base, attr, rest) if x)
    else:
        full = dotted
    owner, _, name = full.rpartition(".")
    if owner in modules:
        target = modules[owner]
        if name in target.functions or name in target.constants:
            return target, name
        if name in target.imports:  # re-exported
            b, a = target.imports[name]
            if a and b in modules and (a in modules[b].functions or a in modules[b].constants):
                return modules[b], a
    return None


def writes_of(modules, module: Module, fn: ast.AST, seen=None) -> dict[str, str]:
    """"VERB table" -> the function it stands in, for fn and what it calls."""
    seen = set() if seen is None else seen
    if (module.name, fn.name) in seen:
        return {}
    seen.add((module.name, fn.name))
    out = {w: f"{module.name}.{fn.name}" for stmt in fn.body for w in writes_in(stmt)
           if not (stmt is fn.body[0] and ast.get_docstring(fn) is not None)}
    imports = {**module.imports, **module._imports(fn.body)}
    for n in ast.walk(fn):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            imports.update(module._imports([n]))
    names = {d for stmt in [*fn.body, *fn.decorator_list, fn.args] for n in ast.walk(stmt)
             if isinstance(n, (ast.Name, ast.Attribute)) and (d := _dotted(n))}
    for dotted in sorted(names):
        hit = _resolve(modules, module, imports, dotted)
        if hit is None:
            continue
        target, name = hit
        if name in target.constants:
            for w in target.constants[name]:
                out.setdefault(w, f"{module.name}.{fn.name}")
        else:
            for w, where in writes_of(modules, target, target.functions[name], seen).items():
                out.setdefault(w, where)
    return out


def _prefixes(module: Module) -> dict[str, str]:
    """Router name -> its prefix, for APIRouter(prefix="/x")."""
    out = {}
    for n in ast.walk(module.tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
            for k in n.value.keywords:
                if k.arg == "prefix" and isinstance(k.value, ast.Constant):
                    out.update({t.id: k.value.value for t in n.targets if isinstance(t, ast.Name)})
    return out


def _answers_get(call: ast.Call) -> bool:
    """Whether methods=[...] names GET or HEAD; a list that cannot be read counts as yes."""
    methods = next((k.value for k in call.keywords if k.arg == "methods"), None)
    if not (isinstance(methods, (ast.List, ast.Tuple, ast.Set))
            and all(isinstance(e, ast.Constant) for e in methods.elts)):
        return True
    return bool({e.value.upper() for e in methods.elts} & {"GET", "HEAD"})


def _path(module: Module, call: ast.Call, prefixes) -> str:
    """The route's path; <source> when it is not a literal, so it is never dropped."""
    node = call.args[0] if call.args else next(
        (k.value for k in call.keywords if k.arg == "path"), None)
    text = _text(node) if node is not None else ""
    if text is None:
        text = f"<{ast.unparse(node)}>"
    return prefixes.get(_dotted(call.func.value) or "", "") + text


def get_routes(module: Module):
    """(path, handler) for every route in the module that answers GET or HEAD."""
    prefixes = _prefixes(module)
    functions = [n for n in ast.walk(module.tree) if isinstance(n, FUNC)]
    for fn in functions:
        for d in fn.decorator_list:
            if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)):
                continue
            kind = d.func.attr
            if kind in ("get", "head") or (kind in ("api_route", "route") and _answers_get(d)):
                yield _path(module, d, prefixes), fn
    for n in ast.walk(module.tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in ("add_api_route", "add_route") and _answers_get(n)):
            handler = n.args[1] if len(n.args) > 1 else next(
                (k.value for k in n.keywords if k.arg == "endpoint"), None)
            for fn in functions:
                if isinstance(handler, ast.Name) and fn.name == handler.id:
                    yield _path(module, n, prefixes), fn


def found_writes(modules) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for module in modules.values():
        for path, fn in get_routes(module):
            hits = writes_of(modules, module, fn)
            if hits:
                out.setdefault(path, {}).update(hits)
    return out


def compare(found: dict[str, dict[str, str]], entries: list[dict]) -> list[str]:
    problems, allowed = [], set()
    for e in entries:
        if not str(e.get("reason", "")).strip():
            problems.append(f"{EXCEPTIONS}: no reason for {', '.join(e['routes'])}")
            continue
        for path in sorted(MAILED & set(e["routes"])):
            problems.append(f"{EXCEPTIONS}: GET {path} is a link sent by mail and may not write")
        allowed |= {(path, w) for path in e["routes"] for w in e["writes"]}
    present = {(path, w): where for path, hits in found.items() for w, where in hits.items()}
    for path, w in sorted(set(present) - allowed):
        problems.append(f"GET {path}: {w} in {present[path, w]}, not listed in {EXCEPTIONS}")
    for path, w in sorted(allowed - set(present)):
        problems.append(f"{EXCEPTIONS}: GET {path} no longer does {w}, remove the entry")
    return problems


def check_live(base: str, request) -> list[str]:
    problems = []
    for method, want in (("GET", 405), ("POST", 403)):
        got = request(method, base + PROBE)
        if got != want:
            problems.append(f"live: {method} /swarm/propagate without a key answers {got}, not {want}")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="BASE", help="also ask the API at this address")
    ap.add_argument("--list", action="store_true", help="print every write found and stop")
    a = ap.parse_args(argv)
    try:
        modules = load(ROOT)
        routes = sum(1 for m in modules.values() for _ in get_routes(m))
        if not routes:
            print("UNREADABLE: no GET route found under app/")
            return 2
        found = found_writes(modules)
        if a.list:
            print(json.dumps(found, indent=1, sort_keys=True))
            print(f"{routes} GET routes, {len(found)} write")
            return 0
        problems = compare(found, json.loads((ROOT / EXCEPTIONS).read_text(encoding="utf-8")))
        if a.live:
            import httpx
            problems += check_live(a.live.rstrip("/"), lambda method, url: httpx.request(
                method, url, timeout=20).status_code)
    except (OSError, SyntaxError, ValueError, KeyError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    except Exception as exc:
        if type(exc).__module__.split(".")[0] != "httpx":
            raise
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(f"{routes} GET routes read")
    print(len(problems) if problems else "GET ROUTES READ ONLY")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
