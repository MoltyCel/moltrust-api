#!/usr/bin/env python3
"""Every parameter a changelog names for a function exists in that function's signature.

    python3 scripts/check_changelog_params.py [repo root]

Prints one line per claim it checked and a last line
``geschlossen <n> von <n>`` when every claim holds, or ``OFFEN <k> von <n>: ...``
with the broken claims. Exit 0 / 1. Invariant c-changelog-params-exist.

A claim is a backticked parameter followed in the same bullet by ``on``, ``to`` or
``for`` and one or more backticked function names, the form the changelogs use:

    - **`expected_resource`** on `require_moltrust_verdict` and `check_payment`: ...
    - passes `accept_legacy_v1=True` to `require_moltrust_verdict` or `check_payment`.
    - `expectedResource` on `requireMoltrustVerdict` (required).

The parameter is taken up to ``=`` or ``:``. The function is looked up in the
package the changelog belongs to (``def name(`` in Python, ``function name(`` in
JavaScript); its signature is the text up to the closing parenthesis, and the
parameter must appear there as a whole word. A function the package does not
define is reported too: a changelog that names it promises it.

Only the release sections are read (``## [x.y.z]`` / ``## x.y.z``, newest first,
and ``[Unreleased]``) whose version is at or above ``SINCE``: older entries describe
code that later releases changed on purpose, and their own release notes say so.

Origin: external report of 16.12.2026 (ops X402-RESOURCE-HOOK-1216). The changelog
of moltrust-enforce 0.10.0 said `expected_resource` on `require_moltrust_verdict`;
the function had no such parameter, and the hook bound no payment to the resource
the server delivered.
"""
from __future__ import annotations

import pathlib
import re
import sys

# changelog -> (source files, language, first version checked)
CHANGELOGS = {
    "sdk/python/CHANGELOG.md": (["sdk/python/src/moltrust_enforce"], "py", (0, 10, 0)),
    "packages/x402-py/CHANGELOG.md": (["packages/x402-py/src/moltrust_x402",
                                       "sdk/python/src/moltrust_enforce"], "py", (2, 2, 0)),
    "packages/x402/CHANGELOG.md": (["packages/x402"], "js", (2, 4, 0)),
}

HEADING = re.compile(r"^##\s+\[?(Unreleased|\d+\.\d+\.\d+)\]?", re.IGNORECASE)
TICK = r"`([^`\n]+)`"
CLAIM = re.compile(
    r"\*{0,2}`(?P<param>[A-Za-z_][A-Za-z0-9_]*)(?:\s*[=:][^`]*)?`\*{0,2}"
    r"[^`.;]{0,40}?\b(?:on|to|for)\s+"
    r"(?P<funcs>`[A-Za-z_][A-Za-z0-9_]*`(?:(?:\s*,\s*|\s+(?:and|or)\s+)`[A-Za-z_][A-Za-z0-9_]*`)*)")
FUNC = re.compile(TICK)


def _version(label: str) -> tuple:
    if label.lower() == "unreleased":
        return (10 ** 6,)
    return tuple(int(x) for x in label.split("."))


def bullets(text: str, since: tuple) -> list[tuple[str, str]]:
    """(section label, bullet text) for every bullet in sections at or above `since`."""
    out, label, keep, cur = [], None, False, None
    for line in text.splitlines():
        m = HEADING.match(line)
        if m:
            if cur:
                out.append((label, cur))
            cur = None
            label = m.group(1)
            keep = _version(label) >= since
            continue
        if not keep:
            continue
        if re.match(r"^\s*[-*]\s", line):
            if cur:
                out.append((label, cur))
            cur = line.strip()
        elif cur is not None and line.strip():
            cur += " " + line.strip()
        elif cur is not None:
            out.append((label, cur))
            cur = None
    if cur:
        out.append((label, cur))
    return out


def sources(root: pathlib.Path, paths: list[str], lang: str) -> str:
    suffix = ".py" if lang == "py" else ".js"
    text = []
    for rel in paths:
        base = root / rel
        files = [base] if base.is_file() else sorted(
            p for p in base.glob(f"*{suffix}") if p.is_file())
        text += [p.read_text(encoding="utf-8") for p in files]
    return "\n".join(text)


def signature(src: str, func: str, lang: str) -> str | None:
    head = (rf"^\s*def\s+{func}\s*\(" if lang == "py"
            else rf"\bfunction\s+{func}\s*\(")
    m = re.search(head, src, re.MULTILINE)
    if not m:
        return None
    depth, i = 1, m.end()
    while i < len(src) and depth:
        depth += {"(": 1, ")": -1}.get(src[i], 0)
        i += 1
    return src[m.end():i - 1]


def check(root: pathlib.Path) -> tuple[list[str], list[str]]:
    lines, broken = [], []
    for log, (paths, lang, since) in CHANGELOGS.items():
        src = sources(root, paths, lang)
        for label, bullet in bullets((root / log).read_text(encoding="utf-8"), since):
            for m in CLAIM.finditer(bullet):
                param = m.group("param")
                for func in FUNC.findall(m.group("funcs")):
                    sig = signature(src, func, lang)
                    ok = sig is not None and re.search(rf"\b{param}\b", sig) is not None
                    why = "" if ok else (" (function not found)" if sig is None
                                         else " (not in signature)")
                    row = f"{log} [{label}]: {param} on {func}: {'ok' if ok else 'FEHLT'}{why}"
                    lines.append(row)
                    if not ok:
                        broken.append(row)
    return lines, broken


def main(argv: list[str]) -> int:
    root = pathlib.Path(argv[1] if len(argv) > 1 else ".").resolve()
    lines, broken = check(root)
    for row in lines:
        print(row)
    n = len(lines)
    if n == 0:
        print("OFFEN 0 von 0: no claim found, the parser no longer matches the changelogs")
        return 1
    if broken:
        print(f"OFFEN {len(broken)} von {n}: " + " | ".join(broken))
        return 1
    print(f"geschlossen {n} von {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
