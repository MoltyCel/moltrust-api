"""Second factor for /admin/login (2026-10-08).

Uses the TOTP secret a user already confirmed for reseller-admin elevation
(reseller_admin_2fa), so nobody enrolls twice. The code goes through
app/totp.py like every other one: accepted once, whichever route saw it first.

There is no login without the second factor and no setting that changes that
(ops FIX-ASVS-3, 23.12.2026). A user without a confirmed secret cannot log in;
scripts/enroll_admin_totp.py sets one up on the server. Without
RESELLER_ADMIN_TOTP_KEY no code can be checked and nobody gets in, the same as
on the elevation path.
"""
from __future__ import annotations

from app import reseller_admin as ra
from app import totp


async def check(username: str, code: str | None) -> tuple[bool, str]:
    """(accepted, reason). reason: ok, no-key, not-enrolled, missing, invalid,
    replayed, or error (database not reachable — treated like a failed factor)."""
    try:
        return await _check(username, code)
    except Exception as e:  # noqa: BLE001 - the caller decides; never a 500
        return False, f"error-{type(e).__name__}"


async def _check(username: str, code: str | None) -> tuple[bool, str]:
    key = ra._totp_key()
    if not key:
        return False, "no-key"
    user = (username or "").lower()
    async with ra._pool().acquire() as conn:
        secret, confirmed = await ra._read_secret(conn, user, key)
        if not (secret and confirmed):
            return False, "not-enrolled"
        result = await totp.spend(conn, user, secret, code)
    return result == totp.OK, result
