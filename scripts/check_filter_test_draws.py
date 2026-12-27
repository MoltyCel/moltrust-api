#!/usr/bin/env python3
"""No test demands that the response filter leaves a freshly drawn base64url value alone
(ops FIX-TEST-ZUFALL-1223).

scrub_secrets() in app/main.py takes "sk-" and 20 letters or digits for an API key, and it
should. A random base64url value starts like that about twice in a million, so a test that
draws 5000 of them and wants every one back unchanged is red in about 1 % of all runs, with
no error in the change under test (run 51413493939, 23.12.2026).

Read from tests/ with the AST: every function that hands a value to the filter and makes
base64url, itself or through a function of the same file. It passes with a fixed seed,
random.Random(<constant>), or with an entry in EXEMPT that says why no draw can fail. An
entry without a place is a problem too, so the list can only shrink with the code. A value
that code under app/ encodes is not seen here; config/base64_outputs.json lists those.

Last line is FILTER TESTS DRAW FIXED VALUES, or the number of problems. Exit 0, 1, and 2
when tests/ cannot be read.
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
FILTERS = {"scrub_secrets", "through_filter"}
ENCODERS = {"urlsafe_b64encode", "token_urlsafe"}

EXEMPT = {
    "tests/test_registry_key_survives_scrub.py::"
    "test_control_each_fixed_key_is_one_the_filter_matches":
        "the keys come from fixed seeds, and the test wants them redacted",
    "tests/test_check_base64_outputs.py::test_the_exemption_an_entry_names_exists":
        "the values go into fields the filter skips by name",
    "tests/test_scrub_sweep.py::test_the_registry_signature_is_exempt_by_name":
        "registry_signature is a field the filter skips by name",
}


def _calls(node: ast.AST) -> set[str]:
    """The last part of the name of everything called inside."""
    return {getattr(n.func, "attr", getattr(n.func, "id", ""))
            for n in ast.walk(node) if isinstance(n, ast.Call)}


def _has_fixed_seed(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Call)
               and getattr(n.func, "attr", getattr(n.func, "id", "")) == "Random"
               and n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value is not None
               for n in ast.walk(node))


def find(rel: str, text: str) -> list[str]:
    """The functions of one test file that draw base64url afresh and ask the filter."""
    functions = [n for n in ast.walk(ast.parse(text))
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    makers = set(ENCODERS)
    while True:
        more = {f.name for f in functions if _calls(f) & makers} | makers
        if more == makers:
            break
        makers = more
    return [f"{rel}::{f.name}" for f in functions
            if _calls(f) & FILTERS and _calls(f) & makers and not _has_fixed_seed(f)]


def compare(places: list[str], known: dict[str, str]) -> list[str]:
    problems = [f"{p}: draws base64url afresh and wants it unchanged. Take random.Random(<n>) "
                "or a fixed value" for p in sorted(set(places) - known.keys())]
    problems += [f"{p}: listed in {pathlib.Path(__file__).name}, does it no more"
                 for p in sorted(known.keys() - set(places))]
    return problems


def check_tree(root: pathlib.Path) -> list[str]:
    files = sorted((root / "tests").rglob("*.py"))
    if not files:
        raise OSError("no source under tests/")
    places = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        if any(name in text for name in FILTERS):
            places += find(path.relative_to(root).as_posix(), text)
    return compare(places, EXEMPT)


def main() -> int:
    try:
        problems = check_tree(ROOT)
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"UNREADABLE: {type(exc).__name__}: {exc}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems) if problems else "FILTER TESTS DRAW FIXED VALUES")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
