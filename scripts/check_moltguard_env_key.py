#!/usr/bin/env python3
"""Does a wallet key stand in MoltGuard's directory without being needed there?

Runs on the server as moltstack (ops FIX-MOLTGUARD-ANKERSCHLUESSEL-1224).
MoltGuard signs with BASE_WRITE_KEY for one purpose, the anchor of a skill
credential, and only while SKILL_ANCHOR_ENABLED is on. Its .env.example says the
key never stands in .env. Asked of every .env* file in the directory:

1. .env holds the key while anchoring is off.
2. A copy of .env holds the key. No service reads a copy, so the switch does not
   matter there.

The key counts under its own name, also in a comment, and by value under any
other name. An empty line is no key.

Prints one line per finding (file name and reason, never a value) and the number
of findings last. UNREADABLE and exit 2 when a question had no answer.
"""
from __future__ import annotations

import pathlib
import re
import shlex
import subprocess
import sys

HOME = pathlib.Path("/home/moltstack")
MOLTGUARD = HOME / "moltguard"
SECRETS = HOME / ".moltrust_secrets"
KEY = "BASE_WRITE_KEY"
SWITCH = "SKILL_ANCHOR_ENABLED"
# The values anchorEnabled() in moltguard src/services/skill.ts takes for on.
ON = re.compile(r"(1|true|yes|on)", re.I)


class Unreadable(Exception):
    pass


def values(text: str, name: str, comments: bool = False) -> list[str]:
    """Every value the text gives `name`, without quotes and trailing comment."""
    lead = r"[\s#]*" if comments else r"\s*"
    found = re.findall(rf"^{lead}(?:export\s+)?{name}[ \t]*=(.*)$", text, re.M)
    return [re.sub(r"\s+#.*$|^\s*#.*$", "", v).strip().strip("\"'`").strip() for v in found]


def unit_environment() -> str:
    r = subprocess.run(["systemctl", "show", "moltguard", "-p", "Environment", "--value"],
                       capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise Unreadable("systemctl show moltguard")
    return "\n".join(shlex.split(r.stdout))


def anchoring_on(env_text: str) -> bool:
    # dotenv leaves a variable alone that the unit already sets.
    found = values(unit_environment(), SWITCH) or values(env_text, SWITCH)
    return bool(found and ON.fullmatch(found[-1]))


def holds_key(text: str, key: str) -> bool:
    return any(values(text, KEY, comments=True)) or key in text


def findings() -> list[str]:
    known = [v.removeprefix("0x") for v in values(SECRETS.read_text(), KEY)]
    if not known or len(known[-1]) != 64:
        raise Unreadable(f"{SECRETS} has no usable {KEY} to compare with")
    env = MOLTGUARD / ".env"
    env_text = env.read_text(errors="replace")
    out = []
    if holds_key(env_text, known[-1]) and not anchoring_on(env_text):
        out.append(f"{env} holds the wallet key while {SWITCH} is off")
    for path in sorted(MOLTGUARD.glob(".env*")):
        if path != env and path.is_file() and holds_key(path.read_text(errors="replace"), known[-1]):
            out.append(f"{path} holds the wallet key, no service reads this copy")
    return out


def main() -> int:
    try:
        found = findings()
    except (Unreadable, OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"UNREADABLE: {e}")
        return 2
    for f in found:
        print(f)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
