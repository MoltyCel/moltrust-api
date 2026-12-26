#!/usr/bin/env python3
"""Every place in app/ that makes base64 says how the value gets past the response
filter (ops DEFEKT-SCHLUESSELFILTER-1223).

scrub_secrets() in app/main.py redacted any run of 40 base64 characters between two
others. A random value in base64 contains such a run by chance: about 9 % of 32-byte
keys in standard base64, 2 to 3 % of base64url tags and signatures. The caller then
got "[REDACTED]" inside a value that no longer decodes, and the tests stayed green
until one of them drew an unlucky key. That happened five times up to 23.12.2026.
Since ops OPENAPI-FILTER-1209 only a value that is 40 characters as a whole is taken
for an AWS key, such as 30 bytes in base64. This register stays the second line.

Read from the source with the AST: every call that encodes to base64 or draws a
base64url token, and every call of a function that only wraps one. Each is counted per
file and function against config/base64_outputs.json. A place that is not listed, a
second one in a listed function and an entry without a place are all problems.

`reach` of an entry says where the value goes:

  none            not into a response body, or only in a form the filter cannot match
  field:<name>    a field in _KNOWN_PUBLIC_CREDENTIAL_FIELDS
  public_key      a field `public_key` with 32 bytes in standard base64
  envelope:<type> a DSSE envelope of a payloadType in _PUBLIC_ENVELOPE_TYPES
  verbatim:<path> a path in _VERBATIM_PATHS; read from app/main.py here, because a
                  path that goes missing shows only when a key is matched, which
                  can be a rotation later (ops DEFEKT-REGISTRY-JWK-1223)

"The value in use is not matched" is no reach: the next one can be.

tests/test_check_base64_outputs.py holds the other entries against app/main.py.

With --live, the documents that publish our keys are fetched and must not contain
"[REDACTED]".

Last line is BASE64 OUTPUTS DECLARED, or the number of problems. Exit 0, 1, and 2 when
a source or the API cannot be read.
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIG = "config/base64_outputs.json"
ENCODERS = {"b64encode", "standard_b64encode", "urlsafe_b64encode", "encodebytes",
            "b2a_base64", "token_urlsafe"}
PUBLISHED = ("/.well-known/registry-key.json", "/enforce/trust-list", "/canary/trust-list")
REACHES = ("none", "public_key", "field:", "envelope:", "verbatim:")


def _imports(tree: ast.AST, module: str) -> dict[str, tuple[str, str | None]]:
    """Local name -> (module, name in it), or (module, None) for a module itself."""
    out: dict[str, tuple[str, str | None]] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                out[a.asname or a.name] = (a.name, None)
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                parent = module.split(".")[:-n.level]
                base = ".".join(parent + ([n.module] if n.module else []))
            for a in n.names:
                out[a.asname or a.name] = (base, a.name)
    return out


def _target(call: ast.Call, module: str, imports: dict) -> tuple[str, str] | None:
    """(module, function) a call goes to, as far as the source says."""
    f = call.func
    if isinstance(f, ast.Name):
        mod, name = imports.get(f.id, (module, f.id))
        return (mod, name or f.id)
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in imports:
        mod, name = imports[f.value.id]
        return (f"{mod}.{name}" if name else mod, f.attr)
    return None


def _encodes(call: ast.Call, module: str, imports: dict, wrappers: set) -> bool:
    target = _target(call, module, imports)
    name = call.func.attr if isinstance(call.func, ast.Attribute) else (target or ("", ""))[1]
    return name in ENCODERS or target in wrappers


def _innermost(node: ast.AST) -> ast.AST:
    """base64.b64encode(x).rstrip(b"=").decode() -> the call of b64encode."""
    while (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
           and isinstance(node.func.value, ast.Call)):
        node = node.func.value
    return node


def _functions(tree: ast.AST):
    """(qualified name, node) of every function; nested ones and methods by dotted name."""
    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                if not isinstance(child, ast.ClassDef):
                    yield name, child
                yield from walk(child, name + ".")
            else:
                yield from walk(child, prefix)
    yield from walk(tree, "")


def _returned_call(fn) -> ast.Call | None:
    """The call a function hands through, when returning it is all the function does."""
    body = [s for s in fn.body
            if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return None
    call = _innermost(body[0].value)
    return call if isinstance(call, ast.Call) else None


def find(sources: dict[str, str]) -> collections.Counter:
    """{"app/x.py::function": number of base64 values made there}."""
    mods: dict = {}
    wrappers: set = set()
    while True:
        # Only a file that names an encoder or a wrapper can hold a place; an alias is
        # named in its import. A new wrapper can bring in further files.
        names = ENCODERS | {name.rsplit(".", 1)[-1] for _module, name in wrappers}
        for rel, text in sources.items():
            if rel not in mods and any(name in text for name in names):
                module = rel[:-3].replace("/", ".").removesuffix(".__init__")
                tree = ast.parse(text)
                mods[rel] = (module, tree, _imports(tree, module))
        found = {(module, name) for module, tree, imports in mods.values()
                 for name, fn in _functions(tree)
                 if (call := _returned_call(fn)) is not None
                 and _encodes(call, module, imports, wrappers)}
        if found == wrappers:
            break
        wrappers = found
    places: collections.Counter = collections.Counter()
    for rel, (module, tree, imports) in mods.items():
        calls = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and _encodes(n, module, imports, wrappers)]
        if not calls:
            continue
        owner: dict[int, str] = {}
        for name, fn in _functions(tree):  # outer before inner, so the innermost wins
            for n in ast.walk(fn):
                owner[id(n)] = name
        for n in calls:
            name = owner.get(id(n), "<module>")
            if (module, name) not in wrappers:
                places[f"{rel}::{name}"] += 1
    return places


def compare(places: dict, declared: dict) -> list[str]:
    problems = []
    for place in sorted(places.keys() - declared.keys()):
        problems.append(f"{place}: makes base64 and is not in {CONFIG}. Use hex, or say there "
                        "how the value gets past scrub_secrets()")
    for place in sorted(declared.keys() - places.keys()):
        problems.append(f"{place}: listed in {CONFIG}, makes no base64 any more")
    for place in sorted(places.keys() & declared.keys()):
        entry = declared[place]
        if places[place] != entry.get("count"):
            problems.append(f"{place}: {places[place]} base64 values, {entry.get('count')} listed")
        if not str(entry.get("reach", "")).startswith(REACHES) or not entry.get("why"):
            problems.append(f"{place}: reach or why is missing")
    return problems


def verbatim_paths(main_source: str) -> set[str]:
    """The paths written out in _VERBATIM_PATHS of app/main.py."""
    for node in ast.parse(main_source).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_VERBATIM_PATHS" for t in node.targets):
            return {n.value for n in ast.walk(node.value)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    raise ValueError("no _VERBATIM_PATHS in app/main.py")


def check_verbatim(declared: dict, paths: set[str]) -> list[str]:
    problems = []
    for place, entry in sorted(declared.items()):
        kind, _, path = str(entry.get("reach", "")).partition(":")
        if kind == "verbatim" and path not in paths:
            problems.append(f"{place}: {path} is not in _VERBATIM_PATHS, so the filter can "
                            "redact the value")
    return problems


def check_tree(root: pathlib.Path) -> list[str]:
    sources = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
               for p in sorted((root / "app").rglob("*.py"))}
    if not sources:
        raise OSError("no source under app/")
    declared = json.loads((root / CONFIG).read_text(encoding="utf-8"))["places"]
    return (compare(find(sources), declared)
            + check_verbatim(declared, verbatim_paths(sources["app/main.py"])))


def check_live(base: str, get) -> list[str]:
    problems = []
    for path in PUBLISHED:
        r = get(base + path)
        if r.status_code != 200:
            raise OSError(f"{path} answers {r.status_code}")
        if "[REDACTED]" in r.text:
            problems.append(f"live: {path} publishes a key with [REDACTED] in it")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="BASE", help="also read the published keys here")
    a = ap.parse_args(argv)
    try:
        problems = check_tree(ROOT)
        if a.live:
            import httpx
            problems += check_live(a.live.rstrip("/"), lambda url: httpx.get(url, timeout=20))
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
    print(len(problems) if problems else "BASE64 OUTPUTS DECLARED")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
