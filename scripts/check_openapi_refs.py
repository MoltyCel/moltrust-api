#!/usr/bin/env python3
"""/openapi.json arrives whole: every $ref in it points at something that is there, and
the response filter has cut nothing out (ops OPENAPI-FILTER-1209).

scrub_secrets() in app/main.py took "#/components/schemas/<name>" for a 40-character AWS
key whenever the name had 20, 21, 32 or 40 characters, and served "#[REDACTED]". On
23.12.2026 there were 18 such references; a client generator fails on each of them. The
schema the app builds was right all the time, only the served document shows it.

FastAPI gives a route one operationId for all its methods. On 23.12.2026 GET and HEAD of
four paths shared one each; OpenAPI wants every operationId once, and a client generator
stops there or drops a method (ops FIX-OPENAPI-OPERATIONID-1223). The same day /api/search
gave its q the default "" beside minLength 2, which openapi-spec-validator refuses.

Problems are:

  - "[REDACTED]" anywhere in the document, in a key or a value
  - a $ref, or a target in a discriminator mapping, that does not resolve in it
  - an operationId that more than one operation has
  - a default that breaks a limit or the enum of its own schema

Last line is OPENAPI REFS RESOLVE, or the number of problems. Exit 0, 1, and 2 when the
document cannot be read or has no paths, no $ref or no operationId: then nothing was
checked.
"""
from __future__ import annotations

import argparse
import sys

MARK = "[REDACTED]"
METHODS = ("get", "head", "post", "put", "patch", "delete", "options", "trace")


def texts(node, at=""):
    """(place, string) of every key and every string value."""
    if isinstance(node, str):
        yield at, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield at, k
            yield from texts(v, f"{at}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from texts(v, f"{at}/{i}")


def refs(node, at=""):
    """(place, target) of every $ref and every discriminator mapping."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str):
                yield f"{at}/{k}", v
            elif (k == "discriminator" and isinstance(v, dict)
                    and isinstance(v.get("mapping"), dict)):
                for name, target in v["mapping"].items():
                    yield f"{at}/{k}/mapping/{name}", target
            else:
                yield from refs(v, f"{at}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from refs(v, f"{at}/{i}")


def resolves(doc: dict, target) -> bool:
    if not isinstance(target, str) or not target.startswith("#/"):
        return False
    node = doc
    for part in target[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def operation_ids(doc: dict) -> dict:
    """operationId -> the operations that have it."""
    ids: dict = {}
    for path, item in doc["paths"].items():
        for method in METHODS:
            op = item.get(method)
            if isinstance(op, dict) and "operationId" in op:
                ids.setdefault(op["operationId"], []).append(f"{method.upper()} {path}")
    return ids


def bad_defaults(node, at=""):
    """(place, default, rule) of every default its own schema refuses."""
    if isinstance(node, dict):
        value = node.get("default")
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        for rule, applies, broken in (
                ("minLength", isinstance(value, str), lambda limit: len(value) < limit),
                ("maxLength", isinstance(value, str), lambda limit: len(value) > limit),
                ("minimum", number, lambda limit: value < limit),
                ("maximum", number, lambda limit: value > limit),
                ("enum", isinstance(value, (str, int, float)), lambda some: value not in some)):
            limit = node.get(rule)
            # Under "properties" these words are names of fields, their values are schemas.
            if applies and limit is not None and not isinstance(limit, dict) and broken(limit):
                yield at, value, f"{rule} {limit}"
        for k, v in node.items():
            if k not in ("example", "examples"):
                yield from bad_defaults(v, f"{at}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from bad_defaults(v, f"{at}/{i}")


def check(doc: dict) -> list[str]:
    if not doc["paths"]:
        raise ValueError("the document names no path")
    found = list(refs(doc))
    if not found:
        raise ValueError("the document has no $ref")
    ids = operation_ids(doc)
    if not ids:
        raise ValueError("the document has no operationId")
    problems = [f"{at or '/'}: {MARK} in the document" for at, text in texts(doc) if MARK in text]
    problems += [f"{at}: {target} does not resolve" for at, target in found
                 if not resolves(doc, target)]
    problems += [f"operationId {op_id} is shared by {', '.join(ops)}"
                 for op_id, ops in ids.items() if len(ops) > 1]
    problems += [f"{at}: default {value!r} breaks {rule}" for at, value, rule in bad_defaults(doc)]
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--live", metavar="BASE", required=True,
                    help="read /openapi.json at this address")
    a = ap.parse_args(argv)
    import httpx
    try:
        r = httpx.get(a.live.rstrip("/") + "/openapi.json", timeout=20)
        r.raise_for_status()
        problems = check(r.json())
    except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError) as exc:
        print(" ".join(f"UNREADABLE: {type(exc).__name__}: {exc}".split()))
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "OPENAPI REFS RESOLVE")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
