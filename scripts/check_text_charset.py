#!/usr/bin/env python3
"""A response with text in it names its character set (ops FIX-ASVS-10, ASVS V4.1.1).

Until 23.12.2026 three SVG badges were sent as `image/svg+xml` without a
charset. Starlette adds `; charset=utf-8` to `text/*` passed as media_type and to
nothing else, so every XML type, and every content type set through a headers
dict, has to name it itself.

Read from the source of app/ with the AST:

  - every media_type= of a call, every argument that ends up as the media_type
    parameter of a function in app/, every `media_type = ...` in a class: a text
    type has to say charset=utf-8, or be text/* and say nothing;
  - every "content-type" key of a dict and every x["content-type"] = ...: a text
    type has to say charset=utf-8;
  - a media type that cannot be read from the source is a problem, not a pass.

JSON takes no charset parameter (RFC 8259, section 11) and is not text here.
Not seen: a content type handed through from an upstream response
(app/molcheck.py).

With --live, asked of the running API: the text pages without parameters and both
trust badges. The badge of a signal provider needs a provider, so only the source
and tests/test_text_charset.py cover it.

Last line is TEXT RESPONSES NAME UTF-8, or the number of problems. Exit 0, 1, and
2 when a source or the API cannot be read.
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
TEXT_CLASSES = {"HTMLResponse", "PlainTextResponse"}
MEDIA = re.compile(
    r"^(application|audio|font|image|message|model|multipart|text|video)/[\w.+-]+\s*(;.*)?$", re.I | re.S)
CHARSET = re.compile(r";\s*charset\s*=\s*\"?([\w.:-]+)", re.I)
TEXT_APPLICATION = {"application/xml", "application/javascript", "application/ecmascript",
                    "application/xml-dtd", "application/x-javascript"}
SYSTEM_DID = "did:moltrust:d34ed796a4dc4698"
LIVE_PATHS = ("/docs", "/redoc", "/llms.txt", "/robots.txt", "/.well-known/security.txt",
              f"/badge/{SYSTEM_DID}", f"/identity/badge/{SYSTEM_DID}.svg")


def is_text(media_type: str) -> bool:
    base = media_type.split(";")[0].strip().lower()
    return base.startswith("text/") or base.endswith("+xml") or base in TEXT_APPLICATION


def names_utf8(media_type: str, starlette_adds: bool) -> bool:
    """Whether a text type arrives with charset=utf-8."""
    m = CHARSET.search(media_type)
    if m:
        return m.group(1).lower() in ("utf-8", "utf8")
    return starlette_adds and media_type.strip().lower().startswith("text/")


class Module:
    def __init__(self, name: str, source: str, is_package: bool = False):
        self.name, self.tree = name, ast.parse(source)
        self.package = name if is_package else name.rpartition(".")[0]
        self.constants: dict[str, ast.AST] = {}
        for n in self.tree.body:
            if isinstance(n, ast.Assign):
                self.constants.update({t.id: n.value for t in n.targets if isinstance(t, ast.Name)})
            elif isinstance(n, ast.AnnAssign) and n.value is not None and isinstance(n.target, ast.Name):
                self.constants[n.target.id] = n.value
        # Local name -> dotted origin, imports inside functions included.
        self.imports: dict[str, str] = {}
        for n in ast.walk(self.tree):
            if isinstance(n, ast.Import):
                self.imports.update({a.asname: a.name for a in n.names if a.asname})
            elif isinstance(n, ast.ImportFrom):
                base = n.module or ""
                if n.level:
                    up = self.package.split(".")
                    base = ".".join([*up[:len(up) - n.level + 1], *([base] if base else [])])
                self.imports.update({a.asname or a.name: f"{base}.{a.name}" for a in n.names})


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


def _origin(module: Module, dotted: str) -> str:
    head, _, rest = dotted.partition(".")
    head = module.imports.get(head, head)
    return f"{head}.{rest}" if rest else head


def values(modules, module: Module, node: ast.AST, depth: int = 0) -> list[str] | None:
    """The strings an expression can be, or None when the source does not say."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else [] if node.value is None else None
    if isinstance(node, ast.IfExp):
        a = values(modules, module, node.body, depth)
        b = values(modules, module, node.orelse, depth)
        return None if a is None or b is None else a + b
    dotted = _dotted(node)
    if dotted is None or depth > 5:
        return None
    if dotted in module.constants:
        return values(modules, module, module.constants[dotted], depth + 1)
    owner, _, name = _origin(module, dotted).rpartition(".")
    if owner in modules and name in modules[owner].constants:
        return values(modules, modules[owner], modules[owner].constants[name], depth + 1)
    return None


def _params(fn) -> list[str]:
    return [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]


def forwarders(modules) -> dict[str, int]:
    """Function of app/ with a media_type parameter -> its position."""
    out = {}
    for m in modules.values():
        for n in m.tree.body:
            if isinstance(n, FUNC) and "media_type" in _params(n):
                out[f"{m.name}.{n.name}"] = _params(n).index("media_type")
    return out


def _is_content_type(node: ast.AST | None) -> bool:
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and node.value.lower() == "content-type")


def uses(modules, module: Module, tree: ast.AST, forward: dict[str, int]):
    """(node, expression, kind) for every content type set below tree.

    kind is "media_type" where Starlette completes text/*, "header" where it
    does not.
    """
    def visit(n, own_params):
        if isinstance(n, FUNC):
            own_params = own_params | {"media_type"} if "media_type" in _params(n) else own_params
        elif isinstance(n, ast.Call):
            expr = next((k.value for k in n.keywords if k.arg == "media_type"), None)
            dotted = _dotted(n.func)
            if expr is None and dotted:
                origin = _origin(module, dotted)
                at = forward.get(origin, forward.get(f"{module.name}.{origin}"))
                if at is not None and len(n.args) > at:
                    expr = n.args[at]
            # A function that passes its own media_type on is judged at its callers.
            if expr is not None and not (isinstance(expr, ast.Name) and expr.id in own_params):
                yield n, expr, "media_type"
        elif isinstance(n, ast.ClassDef):
            for s in n.body:
                target = (s.targets[0] if isinstance(s, ast.Assign)
                          else s.target if isinstance(s, ast.AnnAssign) else None)
                if isinstance(target, ast.Name) and target.id == "media_type" and s.value is not None:
                    yield s, s.value, "media_type"
        elif isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if _is_content_type(k):
                    yield v, v, "header"
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Subscript) and _is_content_type(t.slice):
                    yield n, n.value, "header"
        for c in ast.iter_child_nodes(n):
            yield from visit(c, own_params)

    yield from visit(tree, frozenset())


def problems(modules) -> list[str]:
    out = []
    forward = forwarders(modules)
    for m in modules.values():
        for node, expr, kind in uses(modules, m, m.tree, forward):
            where = f"{m.name.replace('.', '/')}.py:{node.lineno}"
            found = values(modules, m, expr)
            if found is None:
                # A header of an outgoing request may be a variable; the media
                # type of a response may not.
                if kind == "media_type":
                    out.append(f"{where}: media type cannot be read from the source "
                               f"({ast.unparse(expr)[:60]})")
                continue
            for value in found:
                if MEDIA.match(value) and is_text(value) and not names_utf8(value, kind == "media_type"):
                    out.append(f"{where}: {value} without charset=utf-8")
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


def _routes(module: Module):
    """("GET /path", decorator, handler) for every route registered by a decorator."""
    prefixes = _prefixes(module)
    for fn in ast.walk(module.tree):
        if not isinstance(fn, FUNC):
            continue
        for d in fn.decorator_list:
            if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                    and (d.func.attr in METHODS or d.func.attr == "api_route")):
                continue
            path = d.args[0] if d.args else next((k.value for k in d.keywords if k.arg == "path"), None)
            path = path.value if isinstance(path, ast.Constant) else ast.unparse(path) if path else "?"
            verbs = [d.func.attr.upper()]
            if d.func.attr == "api_route":
                listed = next((k.value for k in d.keywords if k.arg == "methods"), None)
                verbs = ([e.value for e in listed.elts if isinstance(e, ast.Constant)]
                         if isinstance(listed, (ast.List, ast.Tuple, ast.Set)) else ["GET"])
            verb = "GET" if "GET" in verbs else (verbs or ["GET"])[0]
            yield f"{verb} {prefixes.get(_dotted(d.func.value) or '', '')}{path}", d, fn


def text_routes(modules) -> list[str]:
    """Every route whose handler builds a text response itself."""
    out = set()
    forward = forwarders(modules)
    for m in modules.values():
        for route, decorator, fn in _routes(m):
            for part in (decorator, *fn.body):
                names = {_origin(m, d).rpartition(".")[2] for n in ast.walk(part)
                         if isinstance(n, (ast.Name, ast.Attribute)) and (d := _dotted(n))}
                types = [v for _, expr, _ in uses(modules, m, part, forward)
                         for v in values(modules, m, expr) or []]
                if names & TEXT_CLASSES or any(MEDIA.match(v) and is_text(v) for v in types):
                    out.add(route)
    return sorted(out)


def _content_type(url: str) -> tuple[int, str]:
    # The base is checked to be http(s) in main(); nosec for that reason.
    req = urllib.request.Request(url, headers={"User-Agent": "MolTrust-Selftest/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310  # nosec B310
            return r.status, r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", "")


def live_problems(base: str, fetch=_content_type) -> list[str]:
    out = []
    for path in LIVE_PATHS:
        status, content_type = fetch(base.rstrip("/") + path)
        if status != 200:
            out.append(f"live {path}: status {status}, expected 200")
        elif not is_text(content_type):
            out.append(f"live {path}: {content_type or 'no content type'}, expected a text type")
        elif not names_utf8(content_type, starlette_adds=False):
            out.append(f"live {path}: {content_type} without charset=utf-8")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="URL", help="also ask the running API")
    ap.add_argument("--root", default=str(ROOT))
    args = ap.parse_args(argv)
    if args.live and not re.match(r"https?://", args.live):
        print("UNREADABLE: --live takes an http(s) URL")
        return 2
    try:
        modules = load(pathlib.Path(args.root))
        if not modules:
            raise OSError(f"no sources under {args.root}/app")
        found = problems(modules)
        routes = text_routes(modules)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    if args.live:
        try:
            found += live_problems(args.live)
        except OSError as exc:
            print(f"UNREADABLE: {args.live}: {type(exc).__name__}: {exc}")
            return 2
    print(f"{len(routes)} text routes read" + (f", {len(LIVE_PATHS)} asked live" if args.live else ""))
    for p in found:
        print(p)
    print("TEXT RESPONSES NAME UTF-8" if not found else f"{len(found)} problems")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
