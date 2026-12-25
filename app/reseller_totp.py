"""Second factor of the reseller portal (ops FIX-ASVS-3, ASVS 5.0 V6.3.3).

Until this module a password alone opened the portal, which shows the agents and
the invoice amounts of a reseller. Now no session starts without a code:

  1. The first login with the right password answers 403 "second factor setup
     required". POST /reseller/2fa/enroll, again with the password, returns a
     new secret for the authenticator app.
  2. A login with a code from the app confirms that secret and opens the session.
  3. From then on every login needs a code, and the secret is never shown or
     replaced again. When the phone is gone an admin resets the factor
     (POST /admin/reseller/tenant/{payer_ref}/2fa/reset).

Codes go through app/totp.py, so each one works once. The secrets are encrypted
at rest under the same key as those of the admins (RESELLER_ADMIN_TOTP_KEY).
Without that key no code can be checked and nobody gets in (503).
"""
from __future__ import annotations

import json
import os

from fastapi import HTTPException

from app import totp

ISSUER = "MolTrust Reseller"
SETUP = "setup"


def _key() -> str:
    key = os.getenv("RESELLER_ADMIN_TOTP_KEY")
    if not key:
        raise HTTPException(503, "second factor unavailable")
    return key


def spender(payer_ref: str) -> str:
    """The name under which this reseller's used codes are kept: apart from the
    admins, who have the same table."""
    return f"reseller:{payer_ref}"


async def ensure_table(conn) -> None:
    """Idempotent. Mirrors app/migrations/2026-12-25_reseller_2fa.sql (up)."""
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reseller_2fa (
            payer_ref       TEXT PRIMARY KEY REFERENCES reseller_accounts(payer_ref) ON DELETE CASCADE,
            totp_secret_enc BYTEA NOT NULL,
            confirmed       BOOLEAN NOT NULL DEFAULT false,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


async def _read_secret(conn, payer_ref: str, key: str) -> tuple[str | None, bool]:
    row = await conn.fetchrow(
        "SELECT pgp_sym_decrypt(totp_secret_enc, $2) AS secret, confirmed "
        "FROM reseller_2fa WHERE payer_ref = $1", payer_ref, key)
    return (row["secret"], row["confirmed"]) if row else (None, False)


async def enroll(conn, payer_ref: str) -> str:
    """A new secret, stored unconfirmed. Refused once a secret is confirmed: with
    the password alone nobody replaces the second factor."""
    secret = totp.new_secret()
    stored = await conn.fetchval(
        "INSERT INTO reseller_2fa (payer_ref, totp_secret_enc) VALUES ($1, pgp_sym_encrypt($2, $3)) "
        "ON CONFLICT (payer_ref) DO UPDATE SET totp_secret_enc = EXCLUDED.totp_secret_enc, "
        "updated_at = now() WHERE NOT reseller_2fa.confirmed RETURNING 1",
        payer_ref, secret, _key())
    if not stored:
        raise HTTPException(409, "second factor is already set up")
    return secret


async def check(conn, payer_ref: str, code: str | None) -> str:
    """totp.OK, or why there is no session: SETUP, totp.MISSING, totp.INVALID,
    totp.REPLAYED. The first good code confirms the secret it belongs to."""
    key = _key()
    secret, confirmed = await _read_secret(conn, payer_ref, key)
    if not secret or not (confirmed or code):
        return SETUP
    result = await totp.spend(conn, spender(payer_ref), secret, code)
    if result != totp.OK or confirmed:
        return result
    # The comparison with the secret read above: a second enrollment may have
    # replaced it in the meantime, and this code does not belong to that one.
    done = await conn.fetchval(
        "UPDATE reseller_2fa SET confirmed = true, updated_at = now() "
        "WHERE payer_ref = $1 AND pgp_sym_decrypt(totp_secret_enc, $2) = $3 RETURNING 1",
        payer_ref, key, secret)
    if not done:
        return totp.INVALID
    await _audit(conn, f"reseller:{payer_ref}", "reseller_2fa_confirmed", payer_ref, {})
    return totp.OK


async def require(conn, payer_ref: str, code: str | None) -> None:
    """Return only after a good code. Everything else is refused here."""
    result = await check(conn, payer_ref, code)
    if result == SETUP:
        raise HTTPException(403, "second factor setup required")
    if result == totp.MISSING:
        raise HTTPException(403, "second factor required")
    if result == totp.REPLAYED:
        raise HTTPException(401, "code already used, wait for the next one")
    if result != totp.OK:
        raise HTTPException(401, "invalid code")


async def reset(conn, payer_ref: str, actor: str) -> bool:
    """Remove the factor, for a reseller whose phone is gone. The next login with
    the password sets up a new one. False when there is none."""
    async with conn.transaction():
        gone = await conn.fetchval(
            "DELETE FROM reseller_2fa WHERE payer_ref = $1 RETURNING 1", payer_ref)
        if not gone:
            return False
        await _audit(conn, actor, "reseller_2fa_reset", payer_ref, {})
    return True


async def _audit(conn, actor: str, action: str, payer_ref: str, detail: dict) -> None:
    await conn.execute(
        "INSERT INTO reseller_admin_audit (actor, action, target_payer_ref, detail) "
        "VALUES ($1, $2, $3, $4)", actor, action, payer_ref, json.dumps(detail))
