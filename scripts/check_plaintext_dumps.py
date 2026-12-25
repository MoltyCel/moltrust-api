#!/usr/bin/env python3
"""For the invariant c-no-plaintext-db-dump: is there a readable database dump
in ~/backups that is older than an hour?

A file is judged by its first bytes, so a renamed dump is found and a file that
only carries the name .age is not taken for an encrypted one:

  - it starts with the age header: encrypted. Its mode has to be 0600.
  - it starts like a pg_dump file (plain, custom format, or either inside
    gzip), or its name says dump (.sql, .dump, .pgdump): a finding.
  - anything else is not a dump and is left alone.

One hour of grace because a dump that is being written has no final name yet
and --encrypt-old works file by file. A file that cannot be read is a finding
too: this check must not turn green because it saw nothing.

Prints paths, sizes and modes, never content; the count is the last line. It
deletes nothing. `backup_db.sh --encrypt-old` encrypts what it names.

    check_plaintext_dumps.py [--max-age-min 60] [DIR ...]
"""
import argparse
import gzip
import os
import pathlib
import re
import stat
import sys
import time
import zlib

AGE = (b"age-encryption.org/v1", b"-----BEGIN AGE ENCRYPTED FILE-----")
PG_PLAIN = b"PostgreSQL database dump"
PG_CUSTOM = b"PGDMP"
NAME = re.compile(r"\.(sql|dump|pgdump)(\.|$)", re.IGNORECASE)
HEAD = 4096


def head(path: pathlib.Path) -> bytes:
    with open(path, "rb") as fh:
        raw = fh.read(HEAD)
    if raw[:2] == b"\x1f\x8b":
        try:
            with gzip.open(path, "rb") as fh:
                return fh.read(HEAD)
        except (OSError, EOFError, zlib.error):
            return raw
    return raw


def finding(path: pathlib.Path) -> str | None:
    """Why this file is a finding, or None."""
    st = path.lstat()
    try:
        first = head(path)
    except OSError as exc:
        return f"UNREADABLE {path}: {type(exc).__name__}"
    if first.startswith(AGE):
        if stat.S_IMODE(st.st_mode) & 0o077:
            return f"MODE {stat.S_IMODE(st.st_mode):04o} {path}"
        return None
    if first.startswith(PG_CUSTOM) or PG_PLAIN in first or NAME.search(path.name):
        return f"PLAINTEXT {path} ({st.st_size} bytes, mode {stat.S_IMODE(st.st_mode):04o})"
    return None


def scan(root: pathlib.Path, max_age_s: float, now: float) -> list:
    out = []

    def unreadable(exc: OSError):
        out.append(f"UNREADABLE {exc.filename}: {type(exc).__name__}")

    for d, _dirs, files in os.walk(root, onerror=unreadable):
        for name in sorted(files):
            p = pathlib.Path(d) / name
            try:
                st = p.lstat()
            except FileNotFoundError:
                continue  # gone since the listing, e.g. a finished .partial
            if not stat.S_ISREG(st.st_mode) or now - st.st_mtime <= max_age_s:
                continue
            why = finding(p)
            if why:
                out.append(why)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-age-min", type=float, default=60)
    ap.add_argument("dirs", nargs="*", type=pathlib.Path)
    a = ap.parse_args(argv)
    dirs = a.dirs or [pathlib.Path(os.environ.get("OFFSITE_DUMP_DIR")
                                   or pathlib.Path.home() / "backups")]
    found = []
    for d in dirs:
        if not d.is_dir():
            print(f"UNREADABLE {d}: no such directory", file=sys.stderr)
            print(-1)
            return 2
        found += scan(d, a.max_age_min * 60, time.time())
    for line in found:
        print(line)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
