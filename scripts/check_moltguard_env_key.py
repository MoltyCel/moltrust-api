#!/usr/bin/env python3
"""Does the wallet key stand in MoltGuard's directory?

Runs on the server as moltstack (ops FIX-MOLTGUARD-ANKERSCHLUESSEL-1224).
MoltGuard signs nothing with BASE_WRITE_KEY: the API sends the anchor of a skill
credential (app/skill_anchor.py). Asked of .env and of every copy of it (.env*).

The key counts under its own name, also in a comment, and by value under any
other name. An empty line is no key.

Prints one line per finding (file name and reason, never a value) and the number
of findings last. UNREADABLE and exit 2 when a question had no answer.
"""
from __future__ import annotations

import pathlib
import re
import sys

HOME = pathlib.Path("/home/moltstack")
MOLTGUARD = HOME / "moltguard"
SECRETS = HOME / ".moltrust_secrets"
KEY = "BASE_WRITE_KEY"


class Unreadable(Exception):
    pass


def values(text: str, name: str, comments: bool = False) -> list[str]:
    """Every value the text gives `name`, without quotes and trailing comment."""
    lead = r"[\s#]*" if comments else r"\s*"
    found = re.findall(rf"^{lead}(?:export\s+)?{name}[ \t]*=(.*)$", text, re.M)
    return [re.sub(r"\s+#.*$|^\s*#.*$", "", v).strip().strip("\"'`").strip() for v in found]


def holds_key(text: str, key: str) -> bool:
    return any(values(text, KEY, comments=True)) or key in text


def findings() -> list[str]:
    known = [v.removeprefix("0x") for v in values(SECRETS.read_text(), KEY)]
    if not known or len(known[-1]) != 64:
        raise Unreadable(f"{SECRETS} has no usable {KEY} to compare with")
    env = MOLTGUARD / ".env"
    copies = [p for p in sorted(MOLTGUARD.glob(".env*")) if p != env and p.is_file()]
    return [f"{path} holds the wallet key" for path in [env, *copies]
            if holds_key(path.read_text(errors="replace"), known[-1])]


def main() -> int:
    try:
        found = findings()
    except (Unreadable, OSError, ValueError) as e:
        print(f"UNREADABLE: {e}")
        return 2
    for f in found:
        print(f)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
