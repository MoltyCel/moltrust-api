#!/usr/bin/env python3
"""Set up the second factor of an admin on the server. Ops tool, run by hand.

/admin/login needs a confirmed TOTP secret (app/admin_totp.py), and the page
that creates one needs a login. This is the way in for a new admin, and the way
back for one whose authenticator is gone or whose re-enrollment was cut off
between the new secret and its first code.

Usage:
  source ~/.moltrust_secrets  # RESELLER_ADMIN_TOTP_KEY, MOLTRUST_ADMIN_USERS
  python3 scripts/enroll_admin_totp.py --user lars [--replace]

The secret is printed once, to a terminal only, for the authenticator app.
Nothing is stored until a code from the app has been entered, so breaking off
leaves the old state. --replace is needed when the user has a confirmed secret.
"""
import argparse
import asyncio
import getpass
import os
import sys

import asyncpg

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import reseller_admin as ra  # noqa: E402
from app import totp  # noqa: E402
from app.admin_auth import ADMIN_USERS  # noqa: E402
from app.db_login import db_login  # noqa: E402


async def enroll(conn, user: str, key: str, replace: bool, ask) -> str:
    """'ok', or why nothing was stored. ask(secret) shows it and returns a code."""
    user = user.strip().lower()
    if user not in {u.lower() for u in ADMIN_USERS}:
        return "not an admin user (MOLTRUST_ADMIN_USERS)"
    await ra.ensure_reseller_admin_tables(conn)
    _, confirmed = await ra._read_secret(conn, user, key)
    if confirmed and not replace:
        return "this user has a confirmed second factor; --replace makes a new one"
    secret = totp.new_secret()
    code = ask(secret)
    async with conn.transaction():
        result = await totp.spend(conn, user, secret, code)
        if result != totp.OK:
            return f"code {result}, nothing changed"
        await ra._store_secret(conn, user, secret, key)
        await conn.execute(
            "UPDATE reseller_admin_2fa SET confirmed = true, updated_at = now() "
            "WHERE username = $1", user)
        await ra._audit(conn, user, "2fa_enrolled_on_server", detail={"replaced": confirmed})
    return "ok"


def _ask(user: str):
    def ask(secret: str) -> str:
        print(f"Secret: {secret}\n{ra.otpauth_uri(user, secret)}\n")
        return getpass.getpass("Code from the app: ").strip()
    return ask


async def _run(args, key: str) -> str:
    conn = await asyncpg.connect(**db_login())
    try:
        return await enroll(conn, args.user, key, args.replace, _ask(args.user))
    finally:
        await conn.close()


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--user", required=True, help="name as in MOLTRUST_ADMIN_USERS")
    p.add_argument("--replace", action="store_true", help="replace a confirmed secret")
    args = p.parse_args()
    key = ra._totp_key()
    if not key:
        print("error: RESELLER_ADMIN_TOTP_KEY is not set", file=sys.stderr)
        return 2
    if not sys.stdout.isatty():
        print("error: the secret is shown on a terminal only", file=sys.stderr)
        return 2
    result = asyncio.run(_run(args, key))
    print(f"second factor for {args.user}: {result}")
    return 0 if result == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
