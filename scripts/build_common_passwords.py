#!/usr/bin/env python3
"""Build config/common_passwords.txt from public lists of leaked passwords.

  python3 scripts/build_common_passwords.py <folder with the three files>

The sources are three files of danielmiessler/SecLists (MIT), read at the commit
in SOURCE_COMMIT and checked against the SHA-256 below, so the same input always
gives the same list. The script downloads nothing:

  https://raw.githubusercontent.com/danielmiessler/SecLists/<commit>/Passwords/Common-Credentials/<file>

Only entries of at least MIN_LENGTH characters are kept. A shorter one is
refused for its length before the list is asked (app/password_policy.py).

The list holds the first 16 hex digits of the SHA-256 of each entry. Leaked
lists contain names and mail addresses of real people, and this repository is
public.
"""
from __future__ import annotations

import hashlib
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.password_policy import LIST_PATH, MIN_LENGTH, digest, normalise  # noqa: E402

SOURCE_COMMIT = "d3d6b5508b08e469e2e59560e6251b9f0fbf10f3"
SOURCES = {
    "Pwdb_top-1000000.txt":
        "e9a88f67aafe65496682dc374559ee714e978bee50314767494c3e37a18c9fc8",
    "xato-net-10-million-passwords-1000000.txt":
        "424a3e03a17df0a2bc2b3ca749d81b04e79d59cb7aeec8876a5a3f308d0caf51",
    "100k-most-used-passwords-NCSC.txt":
        "c2e5696882c603b76bb67a47ee970897e5a76fc4c3f5547abe3d0ca340c576e0",
}


def build(folder: pathlib.Path) -> str:
    digests: set[str] = set()
    for name, expected in SOURCES.items():
        raw = (folder / name).read_bytes()
        found = hashlib.sha256(raw).hexdigest()
        if found != expected:
            raise SystemExit(f"{name}: sha256 {found}, expected {expected}")
        for line in raw.decode("utf-8").split("\n"):
            entry = normalise(line.rstrip("\r"))
            if len(entry) >= MIN_LENGTH:
                digests.add(digest(entry))
    head = [
        "# Common and leaked passwords, first 16 hex digits of the SHA-256 of each.",
        "# Built by scripts/build_common_passwords.py; do not edit by hand.",
        f"# source: danielmiessler/SecLists (MIT) at {SOURCE_COMMIT}",
        f"# entries: {len(digests)}",
    ]
    return "\n".join([*head, *sorted(digests)]) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    LIST_PATH.write_text(build(pathlib.Path(argv[0])), encoding="ascii")
    print(f"wrote {LIST_PATH.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
