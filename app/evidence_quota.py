"""Evidence quota: receipts per account and calendar month (ops BELEG-ZAEHLUNG-1216).

Pricing decision of 16.12.2026 (variant A, same day): two lines. The agent plan
(Base, Scale) bills per agent; the verifier line bills per receipt a checking
party issues about agents that are not its own. Verifier Free: 10,000 receipts
per calendar month (UTC); past that USD 1 per 10,000, which needs a card on file
(subscription tier verifier_usage), without one HTTP 402. Verifier Pro (tier
verifier_pro): 1,000,000 included, past that USD 1 per 10,000. This module counts
both lines and enforces the verifier quota at the /enforce boundary. The kernel
(app/enforcement/*) stays stateless and plan-blind.

Rules, each with a test in tests/test_evidence_quota.py:

- One operation is the pair (mandate, transaction), identified by a SHA-256
  over its JCS form. /enforce/check and /enforce/check-with-evidence for the
  same pair are one operation; it is counted once per account and month,
  whatever its verdict (PERMIT, DENY, PENDING).
- An operation whose mandate principal is one of the caller's own agents (the
  caller's DID, or a DID bound to the caller's account in agent_payer) goes to
  the agent plan meter. Anything else, including a mandate without a readable
  principal, goes to the evidence quota.
- Recomputing a receipt never counts: /enforce/ratify (continues an operation
  that was already counted), /enforce/trust-list and offline verification do
  not call this module.
- Mandates with profile "ads" are counted by app/ads_plan.py and not here.
- At 80 % of the quota the account gets one mail per month with the link to the
  next plan. An address nobody confirmed for this account gets the confirmation
  link in its place, and the notice once that was opened: at signup anybody can
  name any address (ops FIX-SIGNUP-MAIL-1224). At 100 % Free without a card
  answers 402 with the same link; Free with a card and Pro go on and record each
  further receipt as an overage event, which the Stripe meter hand-off reads
  (GET /admin/evidence/meter).
- POST /evidence/charge lets an x402 route (MolCheck in moltguard) draw a call
  from the quota of a plan key instead of asking for USDC.

The account is the payer_ref of the API key. A key without an account counts
under its fingerprint. A request signed by the DID (RFC 9421) counts under the
account its DID is bound to, else under the DID itself. X-MolTrust-DID alone
proves nothing and never counts on an account or a DID: it counts under the
anonymised client address (ADDRESS_PREFIX), on the free plan (ops
EVIDENCE-DID-QUOTA-1217). Invariants: docs/invariants/
c-evidence-quota-counts-once.yaml (data), c-evidence-quota-rules.yaml (tests) and
c-did-header-books-no-account.yaml (tests).

No fallback in the permitting direction: without a database the boundary
answers 503, never an uncounted 200.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import logging
import math
import os
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Plan ids; the two with a subscription are billing_subscriptions.tier values
# (written by the checkout of CHECKOUT-API-1216). Naming follows VERIFIER_PLANS in
# app/billing.py (PREIS-SEITE-1216).
FREE_PLAN = "verifier_free"      # no subscription, no card
USAGE_PLAN = "verifier_usage"    # Free with a card on file: overage billed by use
PRO_PLAN = "verifier_pro"        # USD 399 per month

# Receipts per calendar month (UTC). Decision Lars 16.12.2026, variant A.
QUOTA = {
    FREE_PLAN: 10_000,
    USAGE_PLAN: 10_000,
    PRO_PLAN: 1_000_000,
}
PLAN_NAMES = {FREE_PLAN: "Verifier Free", USAGE_PLAN: "Verifier Free with a card on file",
              PRO_PLAN: "Verifier Pro"}
SUBSCRIPTION_PLANS = (USAGE_PLAN, PRO_PLAN)
# Plans that go on past the quota, as overage events. Free without a card does not.
OVERAGE_PLANS = frozenset({USAGE_PLAN, PRO_PLAN})
# The next step: Free adds a card, Free with a card moves to Pro, Pro to Enterprise.
NEXT_PLAN = {FREE_PLAN: USAGE_PLAN, USAGE_PLAN: PRO_PLAN, PRO_PLAN: "enterprise"}
# Overage: USD 1 per 10,000 receipts. Informational; billed by Stripe.
OVERAGE_USD_PER_10K = 1

# Share of the quota at which the account is told about the next plan.
WARN_RATIO = 0.8

KIND_EVIDENCE = "evidence"

# account_ref prefix of callers with X-MolTrust-DID alone: one bucket per
# anonymised client address, never an account (ops EVIDENCE-DID-QUOTA-1217).
ADDRESS_PREFIX = "addr:"
KIND_AGENT_PLAN = "agent_plan"

ENTERPRISE_URL = "https://moltrust.ch/enterprise/"
CHECKOUT_ENDPOINT = "POST https://api.moltrust.ch/billing/checkout"
USAGE_ENDPOINT = "GET https://api.moltrust.ch/evidence/usage"

# x402 routes a plan key may pay from the quota instead of per call. Key is the
# moltguard price key as the route announces it.
X402_COVERED_ROUTES = frozenset({"POST /guard/api/molcheck/check"})

_OP_TAG = b"moltrust:evidence-op:v1\x00"

# MolCheck in moltguard forwards each check to /enforce/check under the operator
# DID. That call was already paid at moltguard (x402, or the caller's quota via
# POST /evidence/charge), so it must not count a second time on the operator's
# own quota. The DID header proves nothing, so the exemption needs a shared
# secret: moltguard sends PREPAID_HEADER with the value of PREPAID_TOKEN_VAR,
# set in the environment of both services (rotation: config/key_purposes.json,
# purpose internal-quota-token). Unset, nothing is exempt and the call
# counts like any other (the stricter direction).
PREPAID_HEADER = "X-MolTrust-Quota-Prepaid"
PREPAID_TOKEN_VAR = "MOLTRUST_INTERNAL_QUOTA_TOKEN"
_MIN_TOKEN_LEN = 32


def _prepaid_token() -> str:
    # The name is spelled out: scripts/key_purposes_check.py finds readers by it.
    return os.getenv("MOLTRUST_INTERNAL_QUOTA_TOKEN", "")


def prepaid_by_internal_token(presented: Optional[str]) -> bool:
    """True when the request carries the internal prepaid token. Constant-time
    compare; an unset or short configured token exempts nothing."""
    expected = _prepaid_token()
    if len(expected) < _MIN_TOKEN_LEN or not presented:
        return False
    return hmac.compare_digest(presented.encode("utf-8", "surrogateescape"),
                               expected.encode("utf-8", "surrogateescape"))


class MeterUnavailable(Exception):
    """The meter could not be read or written. The caller answers 503."""


def month_key(now: Optional[_dt.datetime] = None) -> str:
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return now.astimezone(_dt.timezone.utc).strftime("%Y-%m")


def upgrade_link(plan: str) -> str:
    """The one link to the next plan, used in the 80 % mail and in the 402 body."""
    nxt = NEXT_PLAN.get(plan, USAGE_PLAN)
    if nxt == "enterprise":
        return ENTERPRISE_URL
    return f"https://moltrust.ch/pricing?plan={nxt}#verifier"


def warn_at(limit: int) -> int:
    return math.ceil(limit * WARN_RATIO)


def operation_id(mandate: Any, transaction: Any) -> str:
    """SHA-256 over the JCS form of {mandate, transaction}, hex.

    The same pair through /enforce/check and /enforce/check-with-evidence is one
    operation. A value JCS cannot encode falls back to sorted-key JSON, so the id
    stays stable for the same input either way.

    The fallback is total: a lone surrogate (json.loads accepts "\\ud800") is
    encoded with surrogatepass, so the meter never raises on a body the kernel
    answers with DENY (invariant c-evidence-op-id-total). For every value
    strict UTF-8 can encode, surrogatepass gives the same bytes, so ids
    counted before this change stay the same."""
    payload = {"mandate": mandate, "transaction": transaction}
    try:
        from app.signature import canonicalize
        raw = canonicalize(payload)
    except Exception:  # noqa: BLE001 - any encoder refusal; the fallback is still deterministic
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, default=repr).encode("utf-8", "surrogatepass")
    return hashlib.sha256(_OP_TAG + raw).hexdigest()


def mandate_principal(mandate: Any) -> Optional[str]:
    principal = mandate.get("principal") if isinstance(mandate, dict) else None
    did = principal.get("did") if isinstance(principal, dict) else None
    return did if isinstance(did, str) and did else None


def _key_fp(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


async def ensure_tables(conn) -> None:
    """Idempotent schema. Mirrors migrations/2026-12-16_evidence_quota.sql."""
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS evidence_ops (
            account_ref TEXT        NOT NULL,
            month_key   TEXT        NOT NULL,
            op_id       TEXT        NOT NULL,
            kind        TEXT        NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (account_ref, month_key, op_id)
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS evidence_meter (
            account_ref  TEXT        NOT NULL,
            month_key    TEXT        NOT NULL,
            kind         TEXT        NOT NULL,
            used         BIGINT      NOT NULL DEFAULT 0,
            overage      BIGINT      NOT NULL DEFAULT 0,
            warned_80_at TIMESTAMPTZ,
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (account_ref, month_key, kind)
        )
        """
    )
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS evidence_overage_events (
            id          BIGSERIAL   PRIMARY KEY,
            account_ref TEXT        NOT NULL,
            month_key   TEXT        NOT NULL,
            op_id       TEXT        NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            reported_at TIMESTAMPTZ,
            UNIQUE (account_ref, month_key, op_id)
        )
        """
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_evidence_overage_unreported "
        "ON evidence_overage_events (month_key) WHERE reported_at IS NULL"
    )


# ── who pays ─────────────────────────────────────────────────────────────────

def _address_fp(client: str) -> str:
    return hashlib.sha256(("evidence-address\n" + client).encode("utf-8")).hexdigest()[:32]


async def account_for(conn, auth: dict) -> dict:
    """{account_ref, payer_ref, caller_did, email, auth_method} for an auth dict of
    verify_api_key_or_did.

    Only a key or a request signature by the DID reaches an account. The DID
    header alone (auth_method "did") proves nothing: it is counted under the
    anonymised client address, with no account, no DID and no mail, and nothing
    is read about the DID it names (ops EVIDENCE-DID-QUOTA-1217)."""
    from app.accounts import payer_ref_for_did, payer_ref_for_key
    from app.api_key_store import lookup_forms
    method = auth.get("auth_method")
    if method == "did":
        client = auth.get("client") or "unknown"
        return {"account_ref": ADDRESS_PREFIX + _address_fp(client), "payer_ref": None,
                "caller_did": None, "email": None, "auth_method": method}
    if method not in ("api_key", "signature"):
        raise ValueError(f"unknown auth method {method!r}")
    if method == "api_key":
        key = auth.get("key_id") or ""
        payer_ref = await payer_ref_for_key(conn, key)
        row = await conn.fetchrow(
            "SELECT k.owner_did AS did, COALESCE(a.email, k.email) AS email "
            "FROM api_keys k LEFT JOIN accounts a ON a.payer_ref = k.payer_ref "
            "WHERE k.key = ANY($1::text[])",
            lookup_forms(key),
        )
        return {"account_ref": payer_ref or ("key:" + _key_fp(key)), "payer_ref": payer_ref,
                "caller_did": row["did"] if row else None,
                "email": row["email"] if row else None, "auth_method": method}
    did = auth.get("did")
    if not did:
        raise ValueError("auth carries neither key nor DID")
    # A verified signature: the DID's account, else the DID itself.
    payer_ref = await payer_ref_for_did(conn, did)
    email = None
    if payer_ref:
        email = await conn.fetchval("SELECT email FROM accounts WHERE payer_ref = $1", payer_ref)
    return {"account_ref": payer_ref or ("did:" + did), "payer_ref": payer_ref,
            "caller_did": did, "email": email, "auth_method": method}


async def plan_for(conn, account: dict) -> str:
    """Highest active verifier plan of the account's payer, else Free without card."""
    payer_ref = account.get("payer_ref")
    if not payer_ref:
        return FREE_PLAN
    rows = await conn.fetch(
        "SELECT tier FROM billing_subscriptions WHERE payer_ref = $1 AND active = true "
        "AND tier = ANY($2::text[])",
        payer_ref, list(SUBSCRIPTION_PLANS),
    )
    tiers = {r["tier"] for r in rows}
    if PRO_PLAN in tiers:
        return PRO_PLAN
    if USAGE_PLAN in tiers:
        return USAGE_PLAN
    return FREE_PLAN


async def classify(conn, account: dict, mandate: Any) -> str:
    """KIND_AGENT_PLAN when the mandate's principal is one of the caller's own
    agents, else KIND_EVIDENCE. No principal: evidence (the stricter side)."""
    principal = mandate_principal(mandate)
    if not principal:
        return KIND_EVIDENCE
    if principal == account.get("caller_did"):
        return KIND_AGENT_PLAN
    if account.get("payer_ref"):
        from app.accounts import payer_ref_for_did
        if await payer_ref_for_did(conn, principal) == account["payer_ref"]:
            return KIND_AGENT_PLAN
    return KIND_EVIDENCE


# ── counting ─────────────────────────────────────────────────────────────────

def _exhausted_body(account: dict, plan: str, mk: str, used: int, limit: int) -> dict:
    """402 body for Free without a card at 100 %. Both ways on: a card (pay per use)
    or Pro; `upgrade` is the same link as in the 80 % mail."""
    link = upgrade_link(plan)
    return {
        "error": "evidence_quota_exhausted",
        "message": (f"The free verifier plan includes {limit} receipts per calendar month "
                    f"(UTC); {mk} is used up. With a card on file further receipts cost "
                    f"USD {OVERAGE_USD_PER_10K} per 10,000; Verifier Pro includes 1,000,000. "
                    f"Receipts about your own agents stay on the agent plan, and recomputing "
                    f"a receipt is always free. Next step: {link}"),
        "plan": plan,
        "month": mk,
        "used": used,
        "limit": limit,
        "upgrade": link,
        "next_plan": NEXT_PLAN.get(plan),
        "checkout": {"endpoint": CHECKOUT_ENDPOINT, "auth": "X-API-Key",
                     "options": [{"tier": USAGE_PLAN, "body": {"tier": USAGE_PLAN}},
                                 {"tier": PRO_PLAN, "body": {"tier": PRO_PLAN}}]},
        "usage": USAGE_ENDPOINT,
    }


async def charge(conn, account: dict, kind: str, op_id: str,
                 now: Optional[_dt.datetime] = None) -> dict:
    """Count one operation. Returns a decision dict:

    {"allowed": bool, "counted": bool, "kind", "plan", "month", "used", "limit",
     "overage": bool, "warn": bool, "body": <402 body when not allowed>}

    Free without a card over its quota is refused and nothing is counted for the
    refused call. Free with a card and Pro go on and record an overage event."""
    mk = month_key(now)
    plan = await plan_for(conn, account) if kind == KIND_EVIDENCE else None
    limit = QUOTA[plan] if plan else None
    ref = account["account_ref"]
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", "evidence:" + ref)
        seen = await conn.fetchval(
            "SELECT kind FROM evidence_ops WHERE account_ref = $1 AND month_key = $2 "
            "AND op_id = $3", ref, mk, op_id)
        used = int(await conn.fetchval(
            "SELECT used FROM evidence_meter WHERE account_ref = $1 AND month_key = $2 "
            "AND kind = $3", ref, mk, kind) or 0)
        base = {"kind": kind, "plan": plan, "month": mk, "limit": limit,
                "overage": False, "warn": False}
        if seen is not None:
            return {**base, "allowed": True, "counted": False, "used": used}
        over = limit is not None and used >= limit
        if over and plan not in OVERAGE_PLANS:
            return {**base, "allowed": False, "counted": False, "used": used,
                    "body": _exhausted_body(account, plan, mk, used, limit)}
        await conn.execute(
            "INSERT INTO evidence_ops (account_ref, month_key, op_id, kind) "
            "VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING", ref, mk, op_id, kind)
        await conn.execute(
            "INSERT INTO evidence_meter (account_ref, month_key, kind, used, overage) "
            "VALUES ($1, $2, $3, 1, $4) ON CONFLICT (account_ref, month_key, kind) "
            "DO UPDATE SET used = evidence_meter.used + 1, "
            "overage = evidence_meter.overage + EXCLUDED.overage, updated_at = now()",
            ref, mk, kind, 1 if over else 0)
        if over:
            await conn.execute(
                "INSERT INTO evidence_overage_events (account_ref, month_key, op_id) "
                "VALUES ($1, $2, $3) ON CONFLICT DO NOTHING", ref, mk, op_id)
        used += 1
        warn = False
        if limit is not None and used >= warn_at(limit):
            # Claimed inside the lock: one mail per account and month.
            warn = bool(await conn.fetchval(
                "UPDATE evidence_meter SET warned_80_at = now() WHERE account_ref = $1 "
                "AND month_key = $2 AND kind = $3 AND warned_80_at IS NULL RETURNING 1",
                ref, mk, kind))
    return {**base, "allowed": True, "counted": True, "used": used,
            "overage": over, "warn": warn}


# ── 80 % mail ────────────────────────────────────────────────────────────────

def warning_mail(account: dict, decision: dict) -> tuple[str, str]:
    """(subject, text) of the 80 % mail. The link is the same as in the 402."""
    plan, limit, used, mk = decision["plan"], decision["limit"], decision["used"], decision["month"]
    link = upgrade_link(plan)
    if plan not in OVERAGE_PLANS:
        after = ("At 100 % the API answers further receipts about other agents with "
                 "HTTP 402 until the month ends. With a card on file they go on at "
                 f"USD {OVERAGE_USD_PER_10K} per 10,000.")
    else:
        after = (f"Past 100 % receipts go on and are billed as overage, "
                 f"USD {OVERAGE_USD_PER_10K} per 10,000.")
    subject = f"MolTrust: {used} of {limit} receipts used in {mk}"
    text = (
        f"Your account has used {used} of the {limit} receipts {PLAN_NAMES.get(plan, plan)} "
        f"includes for {mk} (UTC calendar month).\n\n"
        f"{after}\n\n"
        f"Next plan: {link}\n"
        f"Current count: {USAGE_ENDPOINT} (X-API-Key)\n\n"
        f"Receipts about your own agents count on the agent plan, and recomputing "
        f"a receipt is always free.\n\n"
        f"-- MolTrust | https://moltrust.ch"
    )
    return subject, text


async def deliver_mail(to_email: str, subject: str, text: str) -> bool:
    """Send one plain-text mail over the SMTP account of app/main.py. False when
    it was not sent; the caller then releases the month's warning claim."""
    password = os.getenv("SMTP_PASS", "")
    if not password:
        logger.warning("SMTP_PASS not set, evidence quota mail not sent")
        return False
    try:
        import aiosmtplib
        from email.mime.text import MIMEText
        msg = MIMEText(text, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = os.getenv("SMTP_USER", "info@moltrust.ch")
        msg["To"] = to_email
        await aiosmtplib.send(msg, hostname=os.getenv("SMTP_HOST", "mail.infomaniak.com"),
                              port=int(os.getenv("SMTP_PORT", "587")),
                              username=os.getenv("SMTP_USER", "info@moltrust.ch"),
                              password=password, start_tls=True, timeout=10)
        logger.info("evidence quota mail sent to an address at %s", to_email.rsplit("@", 1)[-1])
        return True
    except (OSError, ImportError) as e:
        logger.error("evidence quota mail failed: %s", type(e).__name__)
        return False
    except Exception as e:  # noqa: BLE001 - aiosmtplib raises its own hierarchy; a mail failure must not fail the call
        logger.error("evidence quota mail failed: %s", type(e).__name__)
        return False


async def rearm_warning(conn, account_ref: str, now: Optional[_dt.datetime] = None) -> None:
    """Give this month's warning back: the account's address was just confirmed, and
    until then it got the confirmation link instead of the notice."""
    await conn.execute(
        "UPDATE evidence_meter SET warned_80_at = NULL WHERE account_ref = $1 "
        "AND month_key = $2 AND kind = $3", account_ref, month_key(now), KIND_EVIDENCE)


async def notify_threshold(conn, account: dict, decision: dict) -> bool:
    """Send the 80 % mail for a decision that claimed the warning, or the
    confirmation link when the address is not confirmed for this account. Without an
    address, or when sending fails, the claim is released so a later call retries."""
    if not decision.get("warn"):
        return False
    email = account.get("email")
    sent = False
    if email:
        from app import subscriptions as _subs
        if await _subs.is_confirmed(conn, account["account_ref"], email):
            subject, text = warning_mail(account, decision)
            sent = await deliver_mail(email, subject, text)
        else:
            link = await _subs.request_confirmation(conn, account["account_ref"], email, None)
            # A link sent minutes ago for the trial does the same job.
            sent = link["sent"] or link["reason"] == "recently_sent"
    if not sent:
        await conn.execute(
            "UPDATE evidence_meter SET warned_80_at = NULL WHERE account_ref = $1 "
            "AND month_key = $2 AND kind = $3",
            account["account_ref"], decision["month"], decision["kind"])
    return sent


def response_headers(decision: dict) -> dict:
    """Count headers on every counted answer, so a caller without mail sees them too."""
    if decision.get("kind") != KIND_EVIDENCE or decision.get("limit") is None:
        return {"X-MolTrust-Receipt-Kind": decision.get("kind") or ""}
    h = {
        "X-MolTrust-Receipt-Kind": KIND_EVIDENCE,
        "X-MolTrust-Evidence-Used": str(decision["used"]),
        "X-MolTrust-Evidence-Limit": str(decision["limit"]),
        "X-MolTrust-Evidence-Plan": decision["plan"],
    }
    if decision["used"] >= warn_at(decision["limit"]):
        h["X-MolTrust-Evidence-Upgrade"] = upgrade_link(decision["plan"])
    if decision.get("overage"):
        h["X-MolTrust-Evidence-Overage"] = "1"
    return h


# ── reading ──────────────────────────────────────────────────────────────────

async def usage_report(conn, account: dict, mk: Optional[str] = None) -> dict:
    """Body of GET /evidence/usage: the count of one account for one month."""
    mk = mk or month_key()
    plan = await plan_for(conn, account)
    limit = QUOTA[plan]
    rows = await conn.fetch(
        "SELECT kind, used, overage, warned_80_at FROM evidence_meter "
        "WHERE account_ref = $1 AND month_key = $2",
        account["account_ref"], mk)
    by_kind = {r["kind"]: r for r in rows}
    ev = by_kind.get(KIND_EVIDENCE)
    ag = by_kind.get(KIND_AGENT_PLAN)
    used = int(ev["used"]) if ev else 0
    pending = int(await conn.fetchval(
        "SELECT count(*) FROM evidence_overage_events WHERE account_ref = $1 "
        "AND month_key = $2 AND reported_at IS NULL", account["account_ref"], mk) or 0)
    return {
        "account": account["payer_ref"] or None,
        "month": mk,
        "plan": plan,
        "evidence": {
            "used": used,
            "limit": limit,
            "remaining": max(limit - used, 0),
            "percent": round(100.0 * used / limit, 2),
            "overage": int(ev["overage"]) if ev else 0,
            "overage_events_unreported": pending,
            "warned_80": bool(ev and ev["warned_80_at"]),
        },
        "agent_plan": {"operations": int(ag["used"]) if ag else 0},
        "upgrade": upgrade_link(plan),
        "rules": ("One operation (mandate + transaction) counts once per month, whatever the "
                  "verdict. Own agents count on the agent plan, other agents on the evidence "
                  "quota. Ratifying or recomputing a receipt never counts."),
    }


async def meter_export(conn, mk: str) -> list:
    """All accounts with evidence receipts in month mk, for the Stripe meter hand-off."""
    rows = await conn.fetch(
        "SELECT m.account_ref, m.used, m.overage, a.stripe_customer_id, "
        "(SELECT count(*) FROM evidence_overage_events e WHERE e.account_ref = m.account_ref "
        " AND e.month_key = m.month_key AND e.reported_at IS NULL) AS unreported "
        "FROM evidence_meter m LEFT JOIN accounts a ON a.payer_ref = m.account_ref "
        "WHERE m.month_key = $1 AND m.kind = $2 ORDER BY m.account_ref",
        mk, KIND_EVIDENCE)
    return [{"account_ref": r["account_ref"], "used": int(r["used"]),
             "overage": int(r["overage"]), "overage_events_unreported": int(r["unreported"] or 0),
             "stripe_customer_id": r["stripe_customer_id"]} for r in rows]
