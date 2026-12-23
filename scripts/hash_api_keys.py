#!/usr/bin/env python3
"""Convert the rows of api_keys that still hold a key to its digest (ops FIX-APIKEY-HASH).

app/api_key_store.py writes `sha256:<digest>` for every key issued since the
deploy and finds both kinds of row. This script converts the older ones. No key
changes and nobody needs a new one: a caller sends the same key as before and
the row is found by its digest. The running API needs no restart, it already
holds the digests of all rows.

    set -a; . ~/.moltrust_secrets; set +a; cd ~/moltstack
    venv/bin/python scripts/hash_api_keys.py                # dry run, read-only session
    venv/bin/python scripts/hash_api_keys.py --apply        # convert, one transaction
    venv/bin/python scripts/hash_api_keys.py --restore      # way back, dry run
    venv/bin/python scripts/hash_api_keys.py --restore --apply
    venv/bin/python scripts/hash_api_keys.py --drop-rescue --apply   # remove the way back

The way back. A digest cannot be turned into its key, so --apply first writes
the converted keys, encrypted (Fernet), to the rescue file, and the key that
opens it to a second file in another directory, both 0600. Neither directory is
in ~/backups or in the sources of scripts/offsite_backup.sh, and the script
refuses to put them there. As long as both files exist the old state can be
restored; --drop-rescue ends that, and only then is a key unreadable for
somebody with access to this account.

--restore is needed before the API goes back to a commit without
app/api_key_store.py: that code would load the digests as if they were keys.
Keys issued after the deploy exist as digests only and stay so.

Prints counts only, never a key, a digest or an address.
Exit 0: done, or nothing to do. Exit 1: refused, nothing was written.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app.api_key_store import STORED_PREFIX, is_stored_form, stored_form  # noqa: E402

HOME = pathlib.Path.home()
RESCUE_FILE = HOME / ".local/state/api-key-rescue/keys.enc"
RESCUE_KEY = HOME / ".config/api-key-rescue/open.key"
# Copied into backups (scripts/offsite_backup.sh) or served.
FORBIDDEN = tuple(HOME / d for d in ("backups", "moltstack", "moltguard")) + (
    pathlib.Path("/var/www"), pathlib.Path("/var/backups"))

# What every issuing path produces: 128 random bits. A key of another shape may
# be guessable, and a digest does not protect a guessable key.
ISSUED = re.compile(r"mt_[0-9a-f]{32}")

# The digest once more, computed by Postgres from the key: a second
# implementation has to agree before a row is overwritten.
SQL_DIGEST = ("%s || translate(rtrim(encode(sha256(convert_to(key, 'UTF8')), 'base64'), '='), "
              "'+/', '-_')")


class Refused(Exception):
    """Nothing was written; the message says why."""


def plan(values: list[str]) -> tuple[dict, dict]:
    """(counts, {key: digest}) for the values of api_keys.key."""
    present = set(values)
    changes = {v: stored_form(v) for v in values if not is_stored_form(v)}
    counts = {
        "rows": len(values),
        "digest": len(values) - len(changes),
        "to_convert": len(changes),
        "other_shape": sum(1 for v in changes if not ISSUED.fullmatch(v)),
        "both_forms": sum(1 for d in changes.values() if d in present),
    }
    return counts, changes


def _check_place(path: pathlib.Path) -> None:
    real = path.expanduser().resolve()
    for root in FORBIDDEN:
        if real.is_relative_to(root.resolve()):
            raise Refused(f"{path} lies under {root}, which is backed up or served")


def _write_new(path: pathlib.Path, data: bytes) -> None:
    """Create `path` with 0600 and get it to disk. Never overwrites."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Refused(f"{path} exists; it may be the only way back of an earlier run") from None
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def write_rescue(keys: list[str], rescue: pathlib.Path, rescue_key: pathlib.Path) -> None:
    from cryptography.fernet import Fernet
    _check_place(rescue)
    _check_place(rescue_key)
    if rescue.exists() or rescue_key.exists():
        raise Refused("a rescue file of an earlier run exists; --restore or --drop-rescue first")
    secret = Fernet.generate_key()
    _write_new(rescue_key, secret)
    _write_new(rescue, Fernet(secret).encrypt(json.dumps(keys).encode("utf-8")))
    if read_rescue(rescue, rescue_key) != keys:
        raise Refused("the rescue file does not read back")


def read_rescue(rescue: pathlib.Path, rescue_key: pathlib.Path) -> list[str]:
    from cryptography.fernet import Fernet, InvalidToken
    try:
        return json.loads(Fernet(rescue_key.read_bytes()).decrypt(rescue.read_bytes()))
    except FileNotFoundError as e:
        raise Refused(f"no way back: {e.filename} is missing") from None
    except (InvalidToken, ValueError):
        raise Refused("the rescue file cannot be opened with this key") from None


def _lock(cur) -> None:
    # Writers wait until the commit, readers do not. Without it a key issued in
    # between would be missing from the plan.
    cur.execute("SET LOCAL lock_timeout = '10s'")
    cur.execute("LOCK TABLE api_keys IN SHARE ROW EXCLUSIVE MODE")


def _rewrite(cur, changes: dict[str, str]) -> None:
    for old, new in changes.items():
        cur.execute("UPDATE api_keys SET key = %s WHERE key = %s", (new, old))
        if cur.rowcount != 1:
            raise Refused(f"a row changed under the script ({cur.rowcount} rows matched)")


def convert(conn, apply: bool, rescue: pathlib.Path, rescue_key: pathlib.Path) -> dict:
    cur = conn.cursor()
    if apply:
        _lock(cur)
    cur.execute("SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'api_keys' AND column_name = 'key'")
    width = cur.fetchone()[0]
    if width is not None and width < len(stored_form("x")):
        raise Refused(f"api_keys.key holds {width} characters, a digest needs {len(stored_form('x'))}")
    cur.execute("SELECT count(*) FROM pg_constraint WHERE contype = 'f' AND confrelid = 'api_keys'::regclass")
    if cur.fetchone()[0]:
        raise Refused("another table references api_keys; its rows would lose their key")
    cur.execute("SELECT key FROM api_keys ORDER BY key")
    counts, changes = plan([r[0] for r in cur.fetchall()])
    if counts["both_forms"]:
        raise Refused(f"{counts['both_forms']} keys have two rows, one of each form")
    cur.execute(f"SELECT key, {SQL_DIGEST} FROM api_keys WHERE key NOT LIKE %s",  # nosec B608 - SQL_DIGEST is a constant above
                (STORED_PREFIX, STORED_PREFIX + "%"))
    if dict(cur.fetchall()) != changes:
        raise Refused("Postgres computes other digests than app/api_key_store.py")
    if apply and changes:
        write_rescue(sorted(changes), rescue, rescue_key)
        try:
            _rewrite(cur, changes)
            cur.execute("SELECT count(*) FROM api_keys WHERE key NOT LIKE %s", (STORED_PREFIX + "%",))
            if cur.fetchone()[0]:
                raise Refused("rows without a digest are left")
        except Exception:
            # Rolled back by the caller, so the table still holds the keys and
            # these two files, written a moment ago by this run, serve nothing.
            rescue.unlink()
            rescue_key.unlink()
            raise
    return counts


def restore(conn, apply: bool, rescue: pathlib.Path, rescue_key: pathlib.Path) -> dict:
    keys = read_rescue(rescue, rescue_key)
    cur = conn.cursor()
    if apply:
        _lock(cur)
    cur.execute("SELECT key FROM api_keys")
    present = {r[0] for r in cur.fetchall()}
    changes = {stored_form(k): k for k in keys if stored_form(k) in present}
    if apply:
        _rewrite(cur, changes)
    return {
        "in_rescue_file": len(keys),
        "to_restore": len(changes),
        "row_gone_or_restored": len(keys) - len(changes),
        "stay_digest": sum(1 for v in present if is_stored_form(v)) - len(changes),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Convert api_keys rows to digests. Dry run without --apply.")
    ap.add_argument("--apply", action="store_true", help="write; without it nothing is changed")
    what = ap.add_mutually_exclusive_group()
    what.add_argument("--restore", action="store_true", help="put the keys from the rescue file back")
    what.add_argument("--drop-rescue", action="store_true", help="delete the rescue file and its key")
    ap.add_argument("--rescue-file", type=pathlib.Path, default=RESCUE_FILE)
    ap.add_argument("--rescue-key", type=pathlib.Path, default=RESCUE_KEY)
    args = ap.parse_args(argv)

    if args.drop_rescue:
        gone = [p for p in (args.rescue_key, args.rescue_file) if p.exists()]
        for p in gone if args.apply else []:
            p.unlink()
        print(f"{'applied' if args.apply else 'dry run'}: rescue files to remove={len(gone)}")
        return 0

    import psycopg2

    conn = psycopg2.connect(host=os.environ.get("DB_HOST", "localhost"),
                            dbname=os.environ.get("DB_NAME", "moltstack"),
                            user="moltstack", password=os.environ.get("MOLTSTACK_DB_PW", ""))
    conn.set_session(readonly=not args.apply)
    try:
        counts = (restore if args.restore else convert)(conn, args.apply, args.rescue_file, args.rescue_key)
        conn.commit()
    except (Refused, psycopg2.Error) as e:
        conn.rollback()
        # A psycopg2 message can quote the row it failed on.
        print(f"refused, nothing written: {e if isinstance(e, Refused) else type(e).__name__}")
        return 1
    finally:
        conn.close()
    print(("applied: " if args.apply else "dry run: ") + ", ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
