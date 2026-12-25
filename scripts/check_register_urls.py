#!/usr/bin/env python3
"""Every address we name for registering is a route of this API
(ops VORSCHLAG-7990734355).

Until 23.12.2026 /trust/gate/{did} and /wallet/{address} sent a caller without a
DID to https://moltrust.ch/register, a page that answers 404. The test asked only
that the address begins with https://moltrust.ch, so it stayed green.

Read from the source with the AST, and from the agent card:

  route  the value of every `register_url` and `register_endpoint` is
         https://api.moltrust.ch plus a path that app/ declares with @app.post
  page   no string in app/ names moltrust.ch/register, whatever its field

A value that cannot be followed to a string is a problem, not a pass. None is
allowed: it means there is nothing to register.

Last line is REGISTER URLS LEAD TO A ROUTE, or the number of problems.
Exit 0, 1, and 2 when a source cannot be read or no address is found.
"""
from __future__ import annotations

import ast
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
API = "https://api.moltrust.ch"
CARD = ".well-known/agent-card.json"
FIELDS = ("register_url", "register_endpoint")
PAGE = re.compile(r"(?<![\w.-])(?:www\.)?moltrust\.ch/register(?![\w-])")


def post_routes(tree: ast.AST) -> set[str]:
    """Paths declared with @app.post. Routers carry a prefix the decorator does
    not show, so they are left out: a route there is reported, never assumed."""
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for call in node.decorator_list:
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "post" and getattr(call.func.value, "id", "") == "app"
                    and call.args and isinstance(call.args[0], ast.Constant)):
                found.add(call.args[0].value)
    return found


def _constants(tree: ast.Module) -> dict[str, ast.AST]:
    return {t.id: node.value for node in tree.body if isinstance(node, ast.Assign)
            for t in node.targets if isinstance(t, ast.Name)}


def _values(node: ast.AST, names: dict[str, ast.AST], depth: int = 0) -> list[str | None]:
    """The strings an expression can become. None stands for one that cannot be
    followed; a literal None in the source gives no entry."""
    if isinstance(node, ast.Constant):
        return [] if node.value is None else [node.value if isinstance(node.value, str) else None]
    if isinstance(node, ast.JoinedStr):
        return ["".join(p.value if isinstance(p, ast.Constant) else "{}" for p in node.values)]
    if isinstance(node, ast.IfExp):
        return _values(node.body, names, depth) + _values(node.orelse, names, depth)
    if isinstance(node, ast.Name) and node.id in names and depth < 5:
        return _values(names[node.id], names, depth + 1)
    return [None]


def _fields(tree: ast.AST):
    """(line, field, value node) wherever one of FIELDS is given a value."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value in FIELDS:
                    yield value.lineno, key.value, value
        elif isinstance(node, ast.keyword) and node.arg in FIELDS:
            yield node.value.lineno, node.arg, node.value
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if (isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                        and t.slice.value in FIELDS):
                    yield node.lineno, t.slice.value, node.value


def judge(url: str | None, routes: set[str]) -> str | None:
    """What is wrong with one address, or None."""
    if url is None:
        return "has a value this check cannot follow to a string"
    path = url[len(API):].split("?", 1)[0].split("#", 1)[0]
    if not url.startswith(API + "/") or path not in routes:
        return f"names {url}, which is no POST route of this API"
    return None


def check_source(rel: str, source: str, routes: set[str]) -> tuple[list[str], int]:
    """Problems, and how many registration addresses were seen."""
    tree, problems, seen = ast.parse(source), [], 0
    names = _constants(tree)
    for line, field, node in _fields(tree):
        for url in _values(node, names):
            seen += 1
            wrong = judge(url, routes)
            if wrong:
                problems.append(f"{rel}:{line}: {field} {wrong}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and PAGE.search(node.value):
            problems.append(f"{rel}:{node.lineno}: names the page moltrust.ch/register, which does not exist")
    return problems, seen


def check_card(card: object, routes: set[str]) -> tuple[list[str], int]:
    problems, seen, todo = [], 0, [card]
    while todo:
        item = todo.pop()
        if isinstance(item, list):
            todo += item
        elif isinstance(item, dict):
            todo += item.values()
            for field in FIELDS:
                if field in item:
                    seen += 1
                    value = item[field]
                    wrong = judge(value if isinstance(value, str) else None, routes)
                    if wrong:
                        problems.append(f"{CARD}: {field} {wrong}")
    return problems, seen


def check_tree(root: pathlib.Path) -> tuple[list[str], int, int]:
    """Problems, addresses seen in app/, addresses seen in the agent card."""
    sources = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
               for p in sorted((root / "app").rglob("*.py"))}
    routes = set()
    for source in sources.values():
        if "@app.post" in source:
            routes |= post_routes(ast.parse(source))
    problems, in_app = [], 0
    for rel, source in sources.items():
        if "register" in source:
            found, seen = check_source(rel, source, routes)
            problems += found
            in_app += seen
    found, in_card = check_card(json.loads((root / CARD).read_text(encoding="utf-8")), routes)
    return problems + found, in_app, in_card


def main() -> int:
    try:
        problems, in_app, in_card = check_tree(ROOT)
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    if not in_app or not in_card:
        print(f"UNREADABLE: registration addresses found: {in_app} in app/, {in_card} in the agent card")
        return 2
    for p in problems:
        print(f"  {p}")
    print(f"registration addresses: {in_app} in app/, {in_card} in the agent card")
    print(len(problems) if problems else "REGISTER URLS LEAD TO A ROUTE")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
