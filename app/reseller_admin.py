"""Reseller-portal ADMIN access (Phase 2, 2026-07-19).

One cross-tenant admin role (Lars) that deliberately bypasses reseller tenant
isolation to see/operate ALL resellers. Because it is all-powerful it is gated
harder than any reseller login, on THREE independent factors:

  1. A valid moltrust.ch/admin session (username/password → app.admin_auth,
     in-memory SESSIONS). No second password — this is the existing admin login.
  2. The session username is on the RESELLER_ADMIN_USERS allowlist (env).
     **Fail-closed:** empty/unset allowlist => nobody. Set it to a comma-separated
     list of admin usernames exactly as they appear in MOLTRUST_ADMIN_USERS (the
     part before the first colon), e.g. RESELLER_ADMIN_USERS="lars". Comparison is
     case-insensitive.
  3. A confirmed TOTP second factor, verified at a step-up (POST .../elevate) that
     mints a short-lived elevated token. The data/action endpoints require that
     elevated token — there is NO path to reseller-admin data without TOTP. A code
     works once: used at /admin/login or on one of the routes here, it is refused
     with 401 everywhere after that (app/totp.py). The elevated token works only
     while the admin session it was made from is live, so a logout, an ended or an
     idle session takes it along.

Enrollment (first time, no secret yet) is protected by factors (1)+(2) only — the
verified existing admin auth + allowlist — because TOTP cannot yet exist. Since
23.12.2026 factor (1) itself needs a confirmed secret, so a new admin gets the
first one on the server: scripts/enroll_admin_totp.py. RE-enrollment (a confirmed
secret already exists) additionally requires a valid current TOTP code, so a
password-only attacker cannot overwrite the secret.

TOTP secret is encrypted at rest (pgcrypto pgp_sym_encrypt) under
RESELLER_ADMIN_TOTP_KEY (env). **Fail-closed:** if that key is unset, enrollment
and verification are impossible → no reseller-admin access at all.
"""
import os
import re
import hashlib
import secrets
import logging
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Request, Response, HTTPException, Depends

from app.admin_auth import admin_token_from, session_from, session_ref, session_ref_live
from app import ignored_fields
from app import password_policy
from app.finite_model import FiniteModel as BaseModel  # finite numbers only (ops K4)
from app import reseller as R
from app import reseller_totp
from app.reseller_invoice import create_reseller_invoice
from app import totp
from app.totp import totp_at  # noqa: F401 - the test suites reach it through this module

log = logging.getLogger("reseller_admin")

ELEVATED_TTL_MIN = int(os.getenv("RESELLER_ADMIN_ELEVATED_TTL_MIN", "30"))
_ISSUER = "MolTrust Reseller Admin"


def _pool():
    import app.main as _m
    return _m.db_pool


# ---------------------------------------------------------------------------
# Config gates (fail-closed)
# ---------------------------------------------------------------------------
def admin_allowlist() -> set:
    """Lowercased usernames allowed into reseller-admin. Empty => nobody."""
    raw = os.getenv("RESELLER_ADMIN_USERS", "")
    return {u.strip().lower() for u in raw.split(",") if u.strip()}


def _totp_key() -> str | None:
    return os.getenv("RESELLER_ADMIN_TOTP_KEY") or None


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------------------
# TOTP: codes are computed and accepted in app/totp.py, nowhere else
# ---------------------------------------------------------------------------
def otpauth_uri(username: str, secret_b32: str) -> str:
    return totp.otpauth_uri(_ISSUER, username, secret_b32)


# ---------------------------------------------------------------------------
# Schema (mirrors 2026-07-19_reseller_admin.sql up)
# ---------------------------------------------------------------------------
async def ensure_reseller_admin_tables(conn):
    await conn.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public")
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reseller_admin_2fa (
            username        TEXT PRIMARY KEY,
            totp_secret_enc BYTEA NOT NULL,
            confirmed       BOOLEAN NOT NULL DEFAULT false,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reseller_admin_sessions (
            token_sha256 TEXT PRIMARY KEY,
            username     TEXT NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at   TIMESTAMPTZ NOT NULL,
            revoked      BOOLEAN NOT NULL DEFAULT false
        )
        """
    )
    # sha256 of the admin session token the elevation was made from (ops FIX-ASVS-4).
    await conn.execute("ALTER TABLE reseller_admin_sessions ADD COLUMN IF NOT EXISTS admin_session_sha256 TEXT")
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_reseller_admin_sessions_user ON reseller_admin_sessions(username)")
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reseller_admin_audit (
            id BIGSERIAL PRIMARY KEY, ts TIMESTAMPTZ NOT NULL DEFAULT now(),
            actor TEXT NOT NULL, action TEXT NOT NULL, target_payer_ref TEXT,
            detail JSONB, row_hash TEXT
        )
        """
    )
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_reseller_admin_audit_actor ON reseller_admin_audit(actor)")
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_reseller_admin_audit_target ON reseller_admin_audit(target_payer_ref)")
    await conn.execute(
        """
        CREATE OR REPLACE FUNCTION reseller_admin_audit_bind_hash() RETURNS trigger AS $$
        BEGIN
          NEW.row_hash := 'sha256:' || encode(digest(
            coalesce(to_char(NEW.ts, 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'), '') || '|' ||
            NEW.actor || '|' || NEW.action || '|' || coalesce(NEW.target_payer_ref,'') || '|' ||
            coalesce(NEW.detail::text,''), 'sha256'), 'hex');
          RETURN NEW;
        END; $$ LANGUAGE plpgsql
        """
    )
    await conn.execute("DROP TRIGGER IF EXISTS trg_reseller_admin_audit_bind ON reseller_admin_audit")
    await conn.execute(
        "CREATE TRIGGER trg_reseller_admin_audit_bind BEFORE INSERT ON reseller_admin_audit "
        "FOR EACH ROW EXECUTE FUNCTION reseller_admin_audit_bind_hash()"
    )
    await conn.execute(
        """
        CREATE OR REPLACE FUNCTION reseller_admin_audit_immutable() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'reseller_admin_audit is append-only: % forbidden', TG_OP; END;
        $$ LANGUAGE plpgsql
        """
    )
    await conn.execute("DROP TRIGGER IF EXISTS trg_reseller_admin_audit_immutable ON reseller_admin_audit")
    await conn.execute(
        "CREATE TRIGGER trg_reseller_admin_audit_immutable BEFORE UPDATE OR DELETE ON reseller_admin_audit "
        "FOR EACH ROW EXECUTE FUNCTION reseller_admin_audit_immutable()"
    )


async def _audit(conn, actor, action, target_payer_ref=None, detail=None):
    import json
    await conn.execute(
        "INSERT INTO reseller_admin_audit (actor, action, target_payer_ref, detail) VALUES ($1,$2,$3,$4)",
        actor, action, target_payer_ref, json.dumps(detail) if detail is not None else None,
    )


# ---------------------------------------------------------------------------
# TOTP storage (encrypted at rest)
# ---------------------------------------------------------------------------
async def _store_secret(conn, username, secret_b32, key):
    await conn.execute(
        "INSERT INTO reseller_admin_2fa (username, totp_secret_enc, confirmed, updated_at) "
        "VALUES ($1, pgp_sym_encrypt($2, $3), false, now()) "
        "ON CONFLICT (username) DO UPDATE SET "
        "totp_secret_enc = pgp_sym_encrypt($2, $3), confirmed = false, updated_at = now()",
        username, secret_b32, key,
    )


async def _read_secret(conn, username, key):
    """Return (secret_b32, confirmed) or (None, False). Decrypt failures => (None,False)."""
    row = await conn.fetchrow("SELECT totp_secret_enc, confirmed FROM reseller_admin_2fa WHERE username = $1", username)
    if not row:
        return None, False
    try:
        secret = await conn.fetchval("SELECT pgp_sym_decrypt($1, $2)", row["totp_secret_enc"], key)
    except Exception:
        return None, False
    return secret, bool(row["confirmed"])


async def _spend_code(conn, username, secret, code, wrong="invalid TOTP code"):
    """Use up a TOTP code or refuse: 401 when it was used before on any route,
    403 when it is missing or wrong."""
    result = await totp.spend(conn, username, secret, code)
    if result == totp.REPLAYED:
        raise HTTPException(401, "TOTP code already used, wait for the next one")
    if result != totp.OK:
        raise HTTPException(403, wrong)


# ---------------------------------------------------------------------------
# Auth dependencies
# ---------------------------------------------------------------------------
def _admin_session(request: Request):
    """Existing moltrust.ch/admin session (Bearer or admin_token cookie).

    A cookie without the admin web client header and origin is refused with 403
    (app/admin_auth.py)."""
    return session_from(request)


async def require_listed_admin(request: Request) -> str:
    """Factors (1)+(2): valid admin session AND username on the allowlist.

    Gates ENROLLMENT / step-up. 401 if no admin session, 403 if not allowlisted.
    Fail-closed: empty allowlist => 403 for everyone.
    """
    sess = _admin_session(request)
    if not sess:
        raise HTTPException(401, "admin authentication required")
    username = (sess.get("username") or "").lower()
    if username not in admin_allowlist():
        raise HTTPException(403, "not authorized for reseller admin")
    return username


async def require_reseller_admin(request: Request) -> str:
    """Full gate for data/actions: a valid elevated (TOTP-verified) token whose
    username is STILL on the allowlist. The elevated token only exists if TOTP
    was verified at /elevate, so this cannot be reached without the second factor.
    """
    if not _totp_key():
        raise HTTPException(503, "RESELLER_ADMIN_TOTP_KEY not configured (fail-closed)")
    token = request.headers.get("x-reseller-admin-token", "").strip()
    if not token:
        raise HTTPException(401, "reseller-admin elevation required")
    async with _pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT username, expires_at, revoked, admin_session_sha256 "
            "FROM reseller_admin_sessions WHERE token_sha256 = $1",
            _hash_token(token),
        )
    if not row or row["revoked"] or datetime.now(timezone.utc) > row["expires_at"]:
        raise HTTPException(401, "reseller-admin elevation required")
    if not session_ref_live(row["admin_session_sha256"], touch=True):
        raise HTTPException(401, "reseller-admin elevation required")
    if (row["username"] or "").lower() not in admin_allowlist():
        raise HTTPException(403, "not authorized for reseller admin")
    return row["username"]


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
router = APIRouter(prefix="/admin/reseller", tags=["reseller-admin"],
                   include_in_schema=False)


class CodeBody(BaseModel):
    code: str


class CreateBody(ignored_fields.NamesIgnoredFields):
    login: str
    wholesale_price_cents: int
    display_name: str | None = None
    email: str | None = None
    vat_id: str | None = None


class AssignBody(BaseModel):
    did: str


class InvoiceBody(BaseModel):
    finalize: bool = False   # default draft-only; live faktura stays flag-off elsewhere


class StatusChangeBody(BaseModel):
    reason: str   # mandatory; validated (non-empty, single line, bounded) in R.clean_reason


@router.get("/2fa/status")
async def totp_status(username: str = Depends(require_listed_admin)):
    key = _totp_key()
    if not key:
        return {"enrolled": False, "confirmed": False, "key_configured": False}
    async with _pool().acquire() as conn:
        secret, confirmed = await _read_secret(conn, username, key)
    return {"enrolled": secret is not None, "confirmed": confirmed, "key_configured": True}


@router.post("/2fa/enroll")
async def totp_enroll(request: Request, username: str = Depends(require_listed_admin)):
    key = _totp_key()
    if not key:
        raise HTTPException(503, "RESELLER_ADMIN_TOTP_KEY not configured (fail-closed)")
    async with _pool().acquire() as conn:
        cur_secret, cur_confirmed = await _read_secret(conn, username, key)
        # Re-enrollment of a CONFIRMED secret requires a valid current code.
        if cur_confirmed:
            body = {}
            try:
                body = await request.json()
            except Exception:
                body = {}
            code = body.get("code") if isinstance(body, dict) else None
            await _spend_code(conn, username, cur_secret, code,
                              wrong="current TOTP code required to re-enroll")
        new_secret = totp.new_secret()
        await _store_secret(conn, username, new_secret, key)
        await _audit(conn, username, "2fa_enroll_start")
    return {"secret": new_secret, "otpauth_uri": otpauth_uri(username, new_secret),
            "note": "Add to an authenticator app, then POST /admin/reseller/2fa/confirm with a code."}


@router.post("/2fa/confirm")
async def totp_confirm(body: CodeBody, username: str = Depends(require_listed_admin)):
    key = _totp_key()
    if not key:
        raise HTTPException(503, "RESELLER_ADMIN_TOTP_KEY not configured (fail-closed)")
    async with _pool().acquire() as conn:
        secret, _ = await _read_secret(conn, username, key)
        if not secret:
            raise HTTPException(400, "no enrollment in progress")
        await _spend_code(conn, username, secret, body.code)
        await conn.execute("UPDATE reseller_admin_2fa SET confirmed = true, updated_at = now() WHERE username = $1", username)
        await _audit(conn, username, "2fa_confirmed")
    return {"confirmed": True}


@router.post("/elevate")
async def elevate(body: CodeBody, request: Request, username: str = Depends(require_listed_admin)):
    key = _totp_key()
    if not key:
        raise HTTPException(503, "RESELLER_ADMIN_TOTP_KEY not configured (fail-closed)")
    async with _pool().acquire() as conn:
        secret, confirmed = await _read_secret(conn, username, key)
        if not (secret and confirmed):
            raise HTTPException(403, "TOTP enrollment required before elevation")
        await _spend_code(conn, username, secret, body.code)
        # Hex, not token_urlsafe: the response scrubber in app/main.py
        # (SENSITIVE_PATTERNS) redacts any run of exactly 40 base64 characters and
        # "sk-" followed by 20 alphanumerics. About 1.8 % of token_urlsafe(32)
        # values contain one, and the caller then received a token with
        # "[REDACTED]" in the middle that matched no session. Hex cannot match
        # either pattern; the entropy is the same 256 bits.
        token = secrets.token_hex(32)
        expires = datetime.now(timezone.utc) + timedelta(minutes=ELEVATED_TTL_MIN)
        await conn.execute(
            "INSERT INTO reseller_admin_sessions (token_sha256, username, expires_at, admin_session_sha256) "
            "VALUES ($1,$2,$3,$4)",
            _hash_token(token), username, expires, session_ref(admin_token_from(request)),
        )
        await _audit(conn, username, "elevate")
    return {"token": token, "expires_at": expires.isoformat()}


# ---- data / actions (require elevated token) ------------------------------
@router.get("/list")
async def list_resellers(actor: str = Depends(require_reseller_admin)):
    async with _pool().acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT r.payer_ref, r.login, r.display_name, r.wholesale_price_cents, r.currency,
                   r.customer_vat_id, r.active, r.status, r.suspended_at, r.suspend_reason,
                   EXISTS(SELECT 1 FROM reseller_2fa f WHERE f.payer_ref = r.payer_ref
                      AND f.confirmed) AS second_factor,
                   (SELECT count(*) FROM agent_payer ap WHERE ap.payer_ref = r.payer_ref
                      AND EXISTS(SELECT 1 FROM agents a WHERE a.did = ap.did)) AS active_count,
                   (SELECT count(*) FROM agent_payer ap WHERE ap.payer_ref = r.payer_ref
                      AND NOT EXISTS(SELECT 1 FROM agents a WHERE a.did = ap.did)) AS pending_count
            FROM reseller_accounts r ORDER BY r.created_at
            """
        )
    return {"resellers": [{
        "payer_ref": x["payer_ref"], "login": x["login"], "display_name": x["display_name"],
        "wholesale_price_cents": int(x["wholesale_price_cents"]), "currency": x["currency"],
        "customer_vat_id": x["customer_vat_id"], "active": x["active"],
        "status": x["status"],
        "suspended_at": x["suspended_at"].isoformat() if x["suspended_at"] else None,
        "suspend_reason": x["suspend_reason"],
        "second_factor": x["second_factor"],
        "active_count": int(x["active_count"]),
        "pending_count": int(x["pending_count"]),
        "month_total_cents": int(x["active_count"]) * int(x["wholesale_price_cents"]),
    } for x in rows]}


@router.get("/tenant/{payer_ref}")
async def reseller_detail(payer_ref: str, actor: str = Depends(require_reseller_admin)):
    async with _pool().acquire() as conn:
        return await R.billing_summary(conn, payer_ref)


@router.post("/create")
async def admin_create_reseller(body: CreateBody, response: Response,
                                actor: str = Depends(require_reseller_admin)):
    """The answer is the only place that shows the start password. A body with a
    field this route does not know, `password` above all, creates nothing."""
    ignored_fields.refuse(body, "No reseller was created. The server generates the "
                                "start password and shows it in the answer.")
    start_password = password_policy.new_start_password()
    async with _pool().acquire() as conn:
        try:
            payer_ref = await R.create_reseller(
                conn, body.login, start_password, body.wholesale_price_cents,
                display_name=body.display_name, email=body.email, vat_id=body.vat_id,
            )
        except password_policy.WeakPassword as e:
            raise HTTPException(422, str(e))
        except password_policy.ListUnavailable as e:
            log.error("create_reseller refused: %s", e)
            raise HTTPException(503, "password check unavailable")
        except ValueError as e:
            raise HTTPException(409, str(e))
        await _audit(conn, actor, "create_reseller", target_payer_ref=payer_ref,
                     detail={"login": (body.login or "").strip().lower()})
        expires = await conn.fetchval(
            "SELECT start_password_expires_at FROM reseller_accounts WHERE payer_ref = $1", payer_ref)
    response.headers["Cache-Control"] = "no-store"
    return {"payer_ref": payer_ref, "login": (body.login or "").strip().lower(),
            "start_password": start_password, "start_password_expires_at": expires.isoformat()}


@router.post("/tenant/{payer_ref}/password")
async def admin_reset_password(payer_ref: str, response: Response,
                               actor: str = Depends(require_reseller_admin)):
    """A new start password for a reseller who forgot theirs. Ends all sessions.
    The answer is the only place that shows it."""
    async with _pool().acquire() as conn:
        try:
            result = await R.reset_password(conn, payer_ref, actor)
        except R.ResellerNotFound:
            raise HTTPException(404, "reseller not found")
        except password_policy.ListUnavailable as e:
            log.error("reseller password reset refused: %s", e)
            raise HTTPException(503, "password check unavailable")
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/tenant/{payer_ref}/2fa/reset")
async def admin_reset_second_factor(payer_ref: str, actor: str = Depends(require_reseller_admin)):
    """For a reseller whose phone is gone: removes the second factor and ends all
    sessions. The next login with the password sets up a new one."""
    async with _pool().acquire() as conn:
        if not await reseller_totp.reset(conn, payer_ref, actor):
            raise HTTPException(404, "no second factor for this reseller")
        ended = await R._revoke_sessions(conn, payer_ref)
    return {"payer_ref": payer_ref, "ended_sessions": ended}


@router.post("/tenant/{payer_ref}/agents")
async def admin_assign_agent(payer_ref: str, body: AssignBody, actor: str = Depends(require_reseller_admin)):
    async with _pool().acquire() as conn:
        exists = await conn.fetchval("SELECT 1 FROM reseller_accounts WHERE payer_ref = $1", payer_ref)
        if not exists:
            raise HTTPException(404, "reseller not found")
        result = await R.onboard_agent(conn, payer_ref, body.did.strip(), actor=f"admin:{actor}")
        await _audit(conn, actor, "assign_agent", target_payer_ref=payer_ref, detail={"did": body.did.strip(), "result": result})
    return {"did": body.did.strip(), "status": result}


async def _change_status(payer_ref, new_status, body, actor):
    async with _pool().acquire() as conn:
        try:
            return await R.set_reseller_status(conn, payer_ref, new_status, body.reason, actor)
        except R.ResellerNotFound:
            raise HTTPException(404, "reseller not found")
        except R.ResellerStateConflict as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))


@router.post("/tenant/{payer_ref}/suspend")
async def admin_suspend_reseller(payer_ref: str, body: StatusChangeBody,
                                 actor: str = Depends(require_reseller_admin)):
    """Suspend: login -> 403, open sessions revoked. No data is deleted."""
    return await _change_status(payer_ref, "suspended", body, actor)


@router.post("/tenant/{payer_ref}/reactivate")
async def admin_reactivate_reseller(payer_ref: str, body: StatusChangeBody,
                                    actor: str = Depends(require_reseller_admin)):
    return await _change_status(payer_ref, "active", body, actor)


@router.post("/tenant/{payer_ref}/invoice")
async def admin_draft_invoice(payer_ref: str, body: InvoiceBody, actor: str = Depends(require_reseller_admin)):
    async with _pool().acquire() as conn:
        row = await conn.fetchrow(
            "SELECT r.wholesale_price_cents, r.display_name, r.customer_vat_id, a.email, a.stripe_customer_id "
            "FROM reseller_accounts r JOIN accounts a ON a.payer_ref = r.payer_ref WHERE r.payer_ref = $1",
            payer_ref,
        )
        if not row:
            raise HTTPException(404, "reseller not found")
        count = await conn.fetchval(
            "SELECT count(*) FROM agent_payer ap WHERE ap.payer_ref = $1 "
            "AND EXISTS(SELECT 1 FROM agents a WHERE a.did = ap.did)", payer_ref) or 0
        await _audit(conn, actor, "draft_invoice", target_payer_ref=payer_ref,
                     detail={"count": int(count), "finalize": bool(body.finalize)})
    # Stripe call outside the DB connection. Test-key-only + live-faktura flag lives in reseller_invoice.
    # A new customer is bound to this account there (ops FIX-RESELLER-KUNDE-1223).
    result = await create_reseller_invoice(
        _pool(), payer_ref, count=int(count), wholesale_price_cents=int(row["wholesale_price_cents"]), currency="eur",
        email=row["email"], display_name=row["display_name"], bound_customer_id=row["stripe_customer_id"],
        recipient_vat_id=row["customer_vat_id"], finalize=bool(body.finalize),
    )
    return result
