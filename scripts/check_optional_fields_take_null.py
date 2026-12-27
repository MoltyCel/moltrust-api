#!/usr/bin/env python3
"""A body field that may be left out also takes null.

`genre: str = Field(default=None)` reads as optional and is not: pydantic does
not validate the default, so leaving the field out works and sending null is
refused with 422. POST /music/credential/issue had five such fields, and
mt_issue_music_credential sends null for every optional argument the caller
leaves out (ops FIX-MUSIK-FELDER-1226).

This check reads app/ with the AST and imports nothing. Every class field whose
default is None, written plainly or as Field(None) / Field(default=None), must
have a type that admits None: `X | None`, Optional[X], Union[..., None] or Any.
A type hidden behind an alias is reported, because the check cannot see into it.

Last line is the number of findings. Exit 0 with none, 1 with some, 2 when a
file cannot be read or when no field with the default None was found at all (a
check that sees nothing proves nothing).
"""
from __future__ import annotations

import ast
import os
import sys


def _name(node: ast.AST) -> str:
    """The last part of a dotted name: Optional for typing.Optional."""
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _is_none(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def default_is_none(value: ast.AST | None) -> bool:
    if _is_none(value):
        return True
    if not (isinstance(value, ast.Call) and _name(value.func) == "Field"):
        return False
    if value.args:
        return _is_none(value.args[0])
    return any(k.arg == "default" and _is_none(k.value) for k in value.keywords)


def admits_none(node: ast.AST) -> bool:
    """Whether the type itself may be None; list[str | None] may not."""
    if _is_none(node) or _name(node) in ("Any", "object", "None"):
        return True
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return admits_none(ast.parse(node.value, mode="eval").body)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return admits_none(node.left) or admits_none(node.right)
    if isinstance(node, ast.Subscript):
        outer = _name(node.value)
        parts = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        if outer == "Optional":
            return True
        if outer in ("Union", "Literal"):
            return any(admits_none(p) if outer == "Union" else _is_none(p) for p in parts)
        if outer in ("Annotated", "ClassVar"):
            return admits_none(parts[0])
    return False


def check_source(rel: str, src: str) -> tuple[list[str], int]:
    """Findings for one file and the number of fields with the default None."""
    findings: list[str] = []
    seen = 0
    for cls in ast.walk(ast.parse(src, filename=rel)):
        if not isinstance(cls, ast.ClassDef):
            continue
        for field in cls.body:
            if not (isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
                    and default_is_none(field.value)):
                continue
            seen += 1
            if not admits_none(field.annotation):
                findings.append(f"{rel}:{field.lineno} {cls.name}.{field.target.id}: default None, "
                                f"but the type {ast.unparse(field.annotation)} refuses null")
    return findings, seen


def main(root: str = ".") -> int:
    findings: list[str] = []
    seen = 0
    for base, _dirs, files in os.walk(os.path.join(root, "app")):
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            path = os.path.join(base, f)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            try:
                with open(path, encoding="utf-8") as fh:
                    got, n = check_source(rel, fh.read())
            except (OSError, SyntaxError, UnicodeDecodeError) as e:
                print(f"{rel}: cannot read: {type(e).__name__}: {e}")
                print("unreadable")
                return 2
            findings += got
            seen += n
    if not seen:
        print("no field with the default None found under app/")
        print("unreadable")
        return 2
    for line in findings:
        print(line)
    print(len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
