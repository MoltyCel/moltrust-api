"""TOTP (RFC 6238, SHA1, 30 s, 6 digits), and the one place that accepts a code.

`spend` is the only way to find out whether a code is good, and it uses the
code up in the same step: the time step is written to admin_totp_used, and a
step that is already there is refused (RFC 6238 section 5.2, ASVS V6.5.1). It
does not matter which route saw the code first.

Until 23.12.2026 (ops FIX-ASVS-3) only /admin/login recorded its codes. The
three /admin/reseller routes had a second, stateless check and took the same
code again for as long as its window was open.

Reseller logins use it too (app/reseller_totp.py), under a name of their own.

The steps are kept per user, not per secret. After a re-enrollment the first
code of the new secret can therefore be refused as used if it falls into the
time step that authorised the re-enrollment; the next one works.

scripts/check_totp_single_path.py keeps it at one path.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP = 30

OK, MISSING, INVALID, REPLAYED = "ok", "missing", "invalid", "replayed"


def new_secret() -> str:
    """160 bits for an authenticator app, in the base32 it expects."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def otpauth_uri(issuer: str, account: str, secret_b32: str) -> str:
    return (f"otpauth://totp/{quote(f'{issuer}:{account}')}?secret={secret_b32}"
            f"&issuer={quote(issuer)}&digits=6&period=30")


def totp_at(secret_b32: str, ts: float, step: int = STEP, digits: int = 6) -> str:
    pad = "=" * ((8 - len(secret_b32) % 8) % 8)
    key = base64.b32decode(secret_b32.upper() + pad)
    counter = int(ts // step)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def matching_step(secret_b32: str, code: str, window: int = 1,
                  now: float | None = None) -> int | None:
    """The time step the code belongs to, or None. Says nothing about whether
    the code was used before; ask `spend`."""
    code = str(code or "").strip()
    if not (code.isascii() and code.isdigit() and len(code) <= 6):
        return None
    code = code.zfill(6)
    now = time.time() if now is None else now
    for w in range(-window, window + 1):
        ts = now + w * STEP
        if hmac.compare_digest(totp_at(secret_b32, ts), code):
            return int(ts // STEP)
    return None


async def ensure_table(conn) -> None:
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS admin_totp_used ("
        " username TEXT NOT NULL,"
        " step BIGINT NOT NULL,"
        " used_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
        " PRIMARY KEY (username, step))")


async def spend(conn, username: str, secret_b32: str, code: str | None) -> str:
    """Accept a code and use it up: OK once, REPLAYED after that; MISSING and
    INVALID use nothing up. A database error is raised, never read as OK."""
    if not code:
        return MISSING
    if not secret_b32:  # an empty key has codes too, and anybody can compute them
        return INVALID
    step = matching_step(secret_b32, code)
    if step is None:
        return INVALID
    await ensure_table(conn)
    # The insert is the check: a step already recorded returns nothing, also
    # when two requests bring the same code at the same moment.
    got = await conn.fetchval(
        "INSERT INTO admin_totp_used (username, step) VALUES ($1, $2) "
        "ON CONFLICT DO NOTHING RETURNING step", (username or "").lower(), step)
    if got is None:
        return REPLAYED
    await conn.execute(
        "DELETE FROM admin_totp_used WHERE used_at < now() - interval '1 day'")
    return OK
