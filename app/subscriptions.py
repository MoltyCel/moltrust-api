"""Self-service subscriptions with a 28-day trial (ops CHECKOUT-API-1216).

Decision Lars 2026-12-16 (variant A): agent plans Base and Scale, Verifier Pro
with a 4-week trial without a card, and "Verifier usage" (the free verifier plan
with a card on file, billed by use, no trial). Without a card at the end of the
trial the subscription pauses instead of charging. Cancellation is in the Stripe
customer portal.

Everything Stripe-specific that differs between test and live mode comes from
configuration (environment, see `CatalogConfig`); this module holds no product
or price id. Docs: docs/billing-checkout.md.

Trial rule: one trial per confirmed mail address and one per mail domain. A
domain of a public mail provider (config/public_mail_domains.txt) only counts
the address. The trial is reserved when the checkout link is made and released
when Stripe lets that session expire unused.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import stripe
from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from limits import parse as _parse_limit

logger = logging.getLogger("subscriptions")

TRIAL_DAYS = 28
TRIAL_TIERS = ("base", "scale", "verifier_pro")
USAGE_TIER = "verifier_usage"
SUBSCRIPTION_TIERS = TRIAL_TIERS + (USAGE_TIER,)
AGENT_TIERS = ("base", "scale")

SUCCESS_URL = "https://moltrust.ch/billing/success?session_id={CHECKOUT_SESSION_ID}"
CANCEL_URL = "https://moltrust.ch/pricing.html?checkout=cancelled"
CONFIRM_URL = "https://api.moltrust.ch/billing/confirm-email?token="
CONFIRM_TTL = _dt.timedelta(hours=48)
CONFIRM_RESEND_AFTER = _dt.timedelta(minutes=10)
# Links one network (/24 or /64) may send to one mail address, over all accounts.
# An account costs nothing, so the ten minutes per account alone would let one
# caller fill a stranger's mailbox. Counted per network and not for the mail
# address as a whole: a stranger could use up a common count before the holder asks.
CONFIRM_LINKS_PER_CALLER = _parse_limit("5/day")

PUBLIC_MAIL_DOMAINS_FILE = Path(__file__).resolve().parent.parent / "config" / "public_mail_domains.txt"

# Environment names of the catalogue. Values are Stripe object ids (or the meter's
# event name) of the mode the secret key belongs to; they are not secrets.
# STRIPE_PRICE_BASE_MONTHLY and STRIPE_PRICE_SCALE_OVERAGE_SLOT already exist on
# the server and point at the live v2 prices (read 2026-12-16). STRIPE_PRICE_SCALE
# and STRIPE_PRICE_PROFESSIONAL are taken by archived CHF prices and must not be
# reused; hence STRIPE_PRICE_SCALE_MONTHLY.
ENV = {
    "base": "STRIPE_PRICE_BASE_MONTHLY",
    "scale": "STRIPE_PRICE_SCALE_MONTHLY",
    "verifier_pro": "STRIPE_PRICE_VERIFIER_PRO_MONTHLY",
    "receipt_overage": "STRIPE_PRICE_RECEIPT_OVERAGE",
    "base_extra_agent": "STRIPE_PRICE_BASE_EXTRA_AGENT",
    "scale_extra_agent": "STRIPE_PRICE_SCALE_OVERAGE_SLOT",
    "meter_event": "STRIPE_METER_EVENT_RECEIPTS",
    "portal_login_url": "STRIPE_PORTAL_LOGIN_URL",
}


class NotConfigured(Exception):
    """A catalogue entry the request needs is missing from the environment."""


@dataclass(frozen=True)
class CatalogConfig:
    values: dict

    @classmethod
    def from_env(cls, environ=None) -> "CatalogConfig":
        environ = os.environ if environ is None else environ
        return cls({k: (environ.get(v) or "").strip() for k, v in ENV.items()})

    def get(self, name: str) -> str:
        v = self.values.get(name) or ""
        if not v:
            raise NotConfigured(ENV[name])
        return v


def _not_configured(name: str) -> JSONResponse:
    # Missing configuration is ours, and the answer is a refusal with the reason:
    # never a checkout without the price the plan needs.
    logger.error("checkout not configured: %s missing", name)
    return JSONResponse(status_code=503, content={
        "error": "checkout_not_configured",
        "message": "This plan cannot be bought yet. Try again later or write to info@moltrust.ch.",
        "missing": name,
    })


# ── mail address and domain ──────────────────────────────────────────────────

def normalize_email(email: str) -> str:
    from app.main import _normalize_email
    return _normalize_email(email)


def mail_domain(email: str) -> str:
    return normalize_email(email).rsplit("@", 1)[-1] if "@" in (email or "") else ""


def public_mail_domains(path: Path = PUBLIC_MAIL_DOMAINS_FILE) -> frozenset:
    out = set()
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if line:
            out.add(line)
    return frozenset(out)


def trial_keys(email: str, public_domains: frozenset) -> list:
    """The (kind, value) pairs a trial is reserved under."""
    keys = [("email", normalize_email(email))]
    dom = mail_domain(email)
    if dom and dom not in public_domains:
        keys.append(("domain", dom))
    return keys


# ── tables ───────────────────────────────────────────────────────────────────

async def ensure_tables(conn) -> None:
    # Stripe's subscription status (trialing, active, paused, canceled, ...); `active`
    # stays the switch every plan lookup reads.
    await conn.execute(
        "ALTER TABLE billing_subscriptions ADD COLUMN IF NOT EXISTS status TEXT")
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS billing_email_confirmations (
            payer_ref     TEXT        NOT NULL,
            email_norm    TEXT        NOT NULL,
            token_hash    TEXT        NOT NULL,
            sent_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            confirmed_at  TIMESTAMPTZ,
            PRIMARY KEY (payer_ref, email_norm)
        )
    """)
    await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_billing_email_conf_token
        ON billing_email_confirmations (token_hash)
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS billing_trial_claims (
            id           BIGSERIAL   PRIMARY KEY,
            kind         TEXT        NOT NULL,
            value        TEXT        NOT NULL,
            payer_ref    TEXT        NOT NULL,
            session_id   TEXT,
            claimed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            released_at  TIMESTAMPTZ
        )
    """)
    await conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_billing_trial_claims_held
        ON billing_trial_claims (kind, value) WHERE released_at IS NULL
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS billing_trial_reminders (
            stripe_subscription_id TEXT PRIMARY KEY,
            sent_at                TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)


# ── mail ─────────────────────────────────────────────────────────────────────

async def deliver_mail(to_email: str, subject: str, text: str) -> bool:
    """One plain-text mail over the SMTP account of app/main.py. False when not sent."""
    password = os.getenv("SMTP_PASS", "")
    if not password:
        logger.error("SMTP_PASS not set, billing mail not sent")
        return False
    try:
        import aiosmtplib
        from email.mime.text import MIMEText
        msg = MIMEText(text, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = f"MolTrust <{os.getenv('SMTP_USER', 'info@moltrust.ch')}>"
        msg["To"] = to_email
        await aiosmtplib.send(msg, hostname=os.getenv("SMTP_HOST", "mail.infomaniak.com"),
                              port=int(os.getenv("SMTP_PORT", "587")),
                              username=os.getenv("SMTP_USER", "info@moltrust.ch"),
                              password=password, start_tls=True, timeout=10)
        logger.info("billing mail sent to an address at %s", to_email.rsplit("@", 1)[-1])
        return True
    except Exception as e:  # noqa: BLE001 - aiosmtplib raises its own hierarchy; the caller reports False
        logger.error("billing mail failed: %s", type(e).__name__)
        return False


def confirmation_mail(token: str, tier: str) -> tuple:
    subject = "Confirm your mail address for the MolTrust trial"
    text = (
        "Someone asked for a 4-week MolTrust trial with this mail address "
        f"(plan: {tier}).\n\n"
        f"Confirm the address: {CONFIRM_URL}{token}\n\n"
        "Opening the link confirms nothing; the button on the page does. Without a "
        "browser, send a POST to the same address.\n\n"
        "Then call POST https://api.moltrust.ch/billing/checkout again with the same "
        "API key; the answer carries the checkout link. The trial needs no card. "
        "Without a card at the end of the trial the subscription pauses and nothing "
        "is charged.\n\n"
        "The link is valid for 48 hours. If you did not ask for it, ignore this mail.\n\n"
        "-- MolTrust | https://moltrust.ch"
    )
    return subject, text


def trial_end_mail(trial_end: Optional[int], portal_url: str) -> tuple:
    when = (_dt.datetime.fromtimestamp(trial_end, tz=_dt.timezone.utc).strftime("%Y-%m-%d")
            if trial_end else "in a few days")
    subject = "Your MolTrust trial ends on " + when
    text = (
        f"Your MolTrust trial ends on {when}.\n\n"
        "With a card on file the subscription continues and the first month is "
        "charged on that day. Without a card it pauses and nothing is charged; "
        "you can add a card later to resume it.\n\n"
        f"Add a card, change the plan or cancel in the customer portal: {portal_url}\n"
        "From an agent: POST https://api.moltrust.ch/billing/portal with X-API-Key.\n\n"
        "Receipts issued during the trial stay verifiable after a cancellation.\n\n"
        "-- MolTrust | https://moltrust.ch"
    )
    return subject, text


def notice_confirmation_mail(token: str) -> tuple:
    """The link in place of an account notice, while the address is unconfirmed."""
    subject = "Confirm your mail address for MolTrust account notices"
    text = (
        "A MolTrust API account names this mail address, and there is a notice for "
        "its holder. Notices go to confirmed addresses only.\n\n"
        f"If the account is yours, confirm the address: {CONFIRM_URL}{token}\n\n"
        "Opening the link confirms nothing; the button on the page does. Without a "
        "browser, send a POST to the same address.\n\n"
        "The link is valid for 48 hours. If you did not open the account, ignore this "
        "mail. The account then gets no notice through to you.\n\n"
        "-- MolTrust | https://moltrust.ch"
    )
    return subject, text


# ── email confirmation ───────────────────────────────────────────────────────

CONFIRMED_NEXT = ("Account notices now reach this address. For a trial, call POST "
                  "https://api.moltrust.ch/billing/checkout again with the same API key "
                  "and body; the answer carries the checkout link.")

# Without an action the form goes to the address the page was opened at, so the
# token stays out of the HTML.
_CONFIRM_FORM = (
    "<h1>Confirm your mail address</h1>"
    "<p>A MolTrust API account names the mail address this link was sent to. Once "
    "confirmed, the account can start the trial of this address and its domain, and "
    "account notices go to this address.</p>"
    "<p>If the account is not yours, close this page. Nothing has been confirmed.</p>"
    '<form method="post"><button type="submit">Confirm this address</button></form>')
_CONFIRM_DONE = f"<h1>Mail address confirmed</h1><p>{CONFIRMED_NEXT}</p>"


def confirm_page(confirmed: bool) -> HTMLResponse:
    return HTMLResponse(
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex"><title>MolTrust mail address</title>'
        "<style>body{font:16px/1.5 sans-serif;max-width:34rem;margin:3rem auto;padding:0 1rem}"
        "button{font:inherit;padding:.6rem 1.2rem}</style></head><body>"
        + (_CONFIRM_DONE if confirmed else _CONFIRM_FORM) + "</body></html>",
        headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def is_confirmed(conn, payer_ref: str, email: str) -> bool:
    """True when the link sent to this address was confirmed for this account. An
    address confirmed for one account says nothing about another account."""
    return bool(await conn.fetchval(
        "SELECT 1 FROM billing_email_confirmations WHERE payer_ref = $1 AND email_norm = $2 "
        "AND confirmed_at IS NOT NULL",
        payer_ref, normalize_email(email)))


def _link_allowed(caller: str, email_norm: str) -> bool:
    from app.main import limiter
    return limiter.limiter.hit(CONFIRM_LINKS_PER_CALLER, "confirm-link", caller, email_norm)


async def request_confirmation(conn, payer_ref: str, email: str, tier: Optional[str],
                               now=None, caller: Optional[str] = None) -> dict:
    """Send (or, within 10 minutes, do not resend) the confirmation link.

    `tier` is the plan whose trial waits for it, None when an account notice does.
    `caller` is the network that asked; None when no request asked for the
    link itself (app/evidence_quota.py, one per account and month)."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    norm = normalize_email(email)
    last = await conn.fetchval(
        "SELECT sent_at FROM billing_email_confirmations WHERE payer_ref = $1 AND email_norm = $2",
        payer_ref, norm)
    if last is not None and now - last < CONFIRM_RESEND_AFTER:
        return {"sent": False, "reason": "recently_sent"}
    if caller is not None and not _link_allowed(caller, norm):
        return {"sent": False, "reason": "too_many_links"}
    token = secrets.token_urlsafe(32)
    await conn.execute(
        "INSERT INTO billing_email_confirmations (payer_ref, email_norm, token_hash, sent_at) "
        "VALUES ($1, $2, $3, $4) ON CONFLICT (payer_ref, email_norm) DO UPDATE SET "
        "token_hash = EXCLUDED.token_hash, sent_at = EXCLUDED.sent_at",
        payer_ref, norm, _token_hash(token), now)
    subject, text = confirmation_mail(token, tier) if tier else notice_confirmation_mail(token)
    sent = await deliver_mail(email, subject, text)
    if not sent:
        # Allow an immediate retry instead of a 10-minute wait for a mail that never left.
        await conn.execute(
            "UPDATE billing_email_confirmations SET sent_at = to_timestamp(0) "
            "WHERE payer_ref = $1 AND email_norm = $2", payer_ref, norm)
    return {"sent": sent, "reason": None if sent else "mail_failed"}


async def _open_link(conn, token: str, now):
    """The row of a link that still counts, None for an unknown or old one."""
    row = await conn.fetchrow(
        "SELECT payer_ref, email_norm, sent_at, confirmed_at FROM billing_email_confirmations "
        "WHERE token_hash = $1", _token_hash(token or ""))
    return None if row is None or now - row["sent_at"] > CONFIRM_TTL else row


async def link_confirmed(conn, token: str, now=None) -> Optional[bool]:
    """Whether the address of this link is confirmed; None when the link does not
    count. Reads only: a mail server that checks links opens this one too."""
    row = await _open_link(conn, token, now or _dt.datetime.now(_dt.timezone.utc))
    return None if row is None else row["confirmed_at"] is not None


async def confirm_token(conn, token: str, now=None) -> Optional[bool]:
    """Confirm the address of this link: True, or None when the link does not count."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    row = await _open_link(conn, token, now)
    if row is None:
        return None
    first = await conn.fetchval(
        "UPDATE billing_email_confirmations SET confirmed_at = $3 "
        "WHERE payer_ref = $1 AND email_norm = $2 AND confirmed_at IS NULL RETURNING 1",
        row["payer_ref"], row["email_norm"], now)
    if first:
        # The link stood in for this month's quota notice; now the notice may go out.
        from app.evidence_quota import rearm_warning
        await rearm_warning(conn, row["payer_ref"], now)
    return True


# ── trial reservation ────────────────────────────────────────────────────────

class _TrialTaken(Exception):
    """Rolls back the reservation's transaction: a key belongs to someone else."""


def _held_by_other(holder, payer_ref: str) -> bool:
    return (holder is None or holder["payer_ref"] != payer_ref
            or (holder["session_id"] or "").startswith("used:"))


async def reserve_trial(conn, payer_ref: str, email: str, public_domains: frozenset) -> bool:
    """Reserve the trial under every key of the address. True if this account holds
    all of them afterwards (new, or its own pending reservation); False if any key
    is held by another account or by a trial this account already started.

    True only when this account's row for every key is in the table: each insert
    reports whether it wrote, and a key it did not write is read again and must
    be this account's own pending reservation. Until 16.12.2026 the insert was
    ON CONFLICT DO NOTHING without that check, and two accounts asking at the
    same moment both got True (ops BILLING-SLOT-1216). Partial reservations are
    rolled back."""
    keys = trial_keys(email, public_domains)
    try:
        async with conn.transaction():
            if await conn.fetchval(
                    "SELECT 1 FROM billing_trial_claims WHERE payer_ref = $1 AND released_at IS NULL "
                    "AND session_id LIKE 'used:%' LIMIT 1", payer_ref):
                return False  # this account had its trial, whatever address it uses now
            for kind, value in keys:
                holder = await conn.fetchrow(
                    "SELECT payer_ref, session_id FROM billing_trial_claims "
                    "WHERE kind = $1 AND value = $2 AND released_at IS NULL", kind, value)
                if holder is not None and _held_by_other(holder, payer_ref):
                    raise _TrialTaken
            for kind, value in keys:
                wrote = await conn.fetchval(
                    "INSERT INTO billing_trial_claims (kind, value, payer_ref) VALUES ($1, $2, $3) "
                    "ON CONFLICT (kind, value) WHERE released_at IS NULL DO NOTHING RETURNING id",
                    kind, value, payer_ref)
                if wrote is not None:
                    continue
                # Not written: a held row exists. Under READ COMMITTED the insert
                # waited for its writer to commit, so this read sees it.
                holder = await conn.fetchrow(
                    "SELECT payer_ref, session_id FROM billing_trial_claims "
                    "WHERE kind = $1 AND value = $2 AND released_at IS NULL", kind, value)
                if _held_by_other(holder, payer_ref):
                    raise _TrialTaken
    except _TrialTaken:
        return False
    return True


async def bind_trial_session(conn, payer_ref: str, session_id: str) -> Optional[str]:
    """Point this account's pending reservations at the new session. Returns the
    previous session id so the caller can expire it.

    The rows are locked before they are read (SELECT ... FOR UPDATE in one
    transaction with the update). Two links made at the same moment are then
    serialised: the second reads the first one's session and gets it back to
    expire. Without the lock both read the same old session and both links
    stayed valid (ops BILLING-SLOT-1216)."""
    async with conn.transaction():
        rows = await conn.fetch(
            "SELECT id, session_id FROM billing_trial_claims WHERE payer_ref = $1 "
            "AND released_at IS NULL AND (session_id IS NULL OR session_id NOT LIKE 'used:%') "
            "ORDER BY id FOR UPDATE", payer_ref)
        prev = next((r["session_id"] for r in rows if r["session_id"]), None)
        await conn.execute(
            "UPDATE billing_trial_claims SET session_id = $2 WHERE payer_ref = $1 "
            "AND released_at IS NULL AND (session_id IS NULL OR session_id NOT LIKE 'used:%')",
            payer_ref, session_id)
    return prev


async def release_trial_for_session(conn, session_id: str) -> int:
    """checkout.session.expired: give the reservation back, but only if it still
    points at this session (a newer link took it over otherwise)."""
    res = await conn.execute(
        "UPDATE billing_trial_claims SET released_at = now() "
        "WHERE session_id = $1 AND released_at IS NULL", session_id)
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


async def mark_trial_used(conn, session_id: str) -> None:
    """checkout.session.completed: the reservation becomes a used trial and is never released."""
    await conn.execute(
        "UPDATE billing_trial_claims SET session_id = 'used:' || $1 "
        "WHERE session_id = $1 AND released_at IS NULL", session_id)


# ── checkout ─────────────────────────────────────────────────────────────────

def session_params(tier: str, customer_id: str, payer_ref: str, trial: bool,
                   cfg: CatalogConfig) -> dict:
    """Arguments for stripe.checkout.Session.create. Raises NotConfigured."""
    if tier not in SUBSCRIPTION_TIERS:
        raise ValueError(tier)
    trial = trial and tier in TRIAL_TIERS  # verifier_usage never has a trial
    meta = {"tier": tier, "payer_ref": payer_ref, "trial": "1" if trial else "0",
            "source": "checkout-api-1216"}
    if tier == USAGE_TIER:
        line_items = [{"price": cfg.get("receipt_overage")}]
    else:
        line_items = [{"price": cfg.get(tier), "quantity": 1}]
        if tier == "verifier_pro":
            overage = cfg.get("receipt_overage")
            # Stripe refuses metered items on a subscription that pauses at trial
            # end (test mode, 2026-12-16: "Subscriptions configured to pause at
            # trial end can't add or update items with metered prices"). With a
            # trial the overage item is added once the trial converted
            # (ensure_overage_item); usage during a trial is not billed anyway.
            if not trial:
                line_items.append({"price": overage})
    sub_data: dict = {"metadata": meta}
    params = dict(
        customer=customer_id,
        mode="subscription",
        currency="usd",
        line_items=line_items,
        success_url=SUCCESS_URL,
        cancel_url=CANCEL_URL,
        metadata=meta,
        subscription_data=sub_data,
        client_reference_id=payer_ref,
    )
    if trial:
        sub_data["trial_period_days"] = TRIAL_DAYS
        sub_data["trial_settings"] = {"end_behavior": {"missing_payment_method": "pause"}}
        params["payment_method_collection"] = "if_required"
    else:
        params["payment_method_collection"] = "always"
    return params


async def checkout(req, x_api_key: Optional[str], pool, require_key, account_for_key,
                   cfg: Optional[CatalogConfig] = None, caller: str = "unknown"):
    """POST /billing/checkout for Base, Scale, Verifier Pro and Verifier usage."""
    from app import accounts as _accounts
    api_key = require_key(x_api_key)
    cfg = cfg or CatalogConfig.from_env()
    tier = req.tier
    try:
        # Fail on missing configuration before anything is written or sent.
        session_params(tier, "cus_probe", "pyr_probe", tier in TRIAL_TIERS, cfg)
    except NotConfigured as e:
        return _not_configured(str(e))
    if req.quantity != 1:
        raise HTTPException(400, f"quantity is not used for {tier}; agents are counted from your account.")

    async with pool.acquire() as conn:
        payer_ref, customer_id, email = await account_for_key(conn, api_key)
        if payer_ref is None:
            payer_ref = await _accounts.create_account_for_key(conn, api_key, req.email or email)
            customer_id = None
        if not email and req.email:
            # The trial reminder goes to the account's address; keep the one given here.
            await conn.execute(
                "UPDATE accounts SET email = $2 WHERE payer_ref = $1 AND email IS NULL",
                payer_ref, req.email)
        email = email or req.email
        held = await conn.fetchval(
            "SELECT stripe_subscription_id FROM billing_subscriptions WHERE payer_ref = $1 "
            "AND tier = $2 AND (active = true OR status = 'paused') LIMIT 1", payer_ref, tier)
        if held:
            return JSONResponse(status_code=409, content={
                "error": "subscription_exists",
                "message": f"This API key already has a {tier} subscription (active, in trial "
                           "or paused). Add a card, change or cancel it in the customer portal: "
                           "POST /billing/portal with X-API-Key.",
            })

        trial = False
        if tier in TRIAL_TIERS:
            if not email:
                raise HTTPException(400, "A mail address is needed for the trial: send \"email\" "
                                         "in the body. A confirmation link goes to that address.")
            if not await is_confirmed(conn, payer_ref, email):
                sent = await request_confirmation(conn, payer_ref, email, tier, caller=caller)
                if sent["reason"] == "too_many_links":
                    raise HTTPException(429, "Too many confirmation links to this mail address in "
                                             "24 hours. Use the last one or try again tomorrow.")
                return JSONResponse(status_code=202, content={
                    "status": "email_confirmation_required",
                    "message": "A confirmation link went to the account's mail address. Open it "
                               "and press the button; an agent without a browser sends a POST "
                               "to the link. Then call POST /billing/checkout again with the same body.",
                    "mail_sent": sent["sent"],
                    "reason": sent["reason"],
                })
            trial = await reserve_trial(conn, payer_ref, email, public_mail_domains())

        if not customer_id:
            # Never look a customer up by mail address: binding to a stranger's
            # customer would hand over their portal.
            cust = stripe.Customer.create(
                email=email or None,
                metadata={"payer_ref": payer_ref, "source": "checkout-api-1216"},
            )
            customer_id = cust.id
            outcome = await _accounts.bind_stripe_customer(conn, payer_ref, customer_id)
            if outcome not in _accounts.BIND_OK:
                logger.warning("subscription checkout: customer %s not bound to %s (%s)",
                               customer_id, payer_ref, outcome)
                raise HTTPException(409, "The billing account changed during this request. Try again.")

        params = session_params(tier, customer_id, payer_ref, trial, cfg)
        session = stripe.checkout.Session.create(**params)
        if trial:
            prev = await bind_trial_session(conn, payer_ref, session.id)
            if prev and prev != session.id:
                try:
                    stripe.checkout.Session.expire(prev)
                except stripe.StripeError as e:
                    # Already completed or expired, or Stripe unreachable: the new link
                    # is valid either way, and the reservation points at it.
                    logger.warning("could not expire previous checkout %s: %s", prev, type(e).__name__)

    logger.info("Subscription checkout created: %s tier=%s trial=%s", session.id, tier, trial)
    return {
        "checkout_url": session.url,
        "session_id": session.id,
        "tier": tier,
        "trial_days": TRIAL_DAYS if trial else 0,
        "card_required": not trial,
        "without_card_at_trial_end": "pause" if trial else None,
        "trial_reason": None if trial or tier not in TRIAL_TIERS else
            "This mail address or its domain already had a trial.",
    }


# ── webhook handlers ─────────────────────────────────────────────────────────

async def record_status(conn, sub: dict) -> None:
    await conn.execute(
        "UPDATE billing_subscriptions SET status = $2 WHERE stripe_subscription_id = $1",
        sub["id"], sub.get("status"))


class ReminderNotSent(Exception):
    """trial_will_end could not be mailed; the webhook answers 503 so Stripe retries."""


async def on_trial_will_end(conn, sub: dict, cfg: Optional[CatalogConfig] = None) -> str:
    cfg = cfg or CatalogConfig.from_env()
    sid = sub["id"]
    payer_ref = (sub.get("metadata") or {}).get("payer_ref") or None
    email = None
    if payer_ref:
        email = await conn.fetchval("SELECT email FROM accounts WHERE payer_ref = $1", payer_ref)
    if not email:
        logger.warning("trial_will_end %s: no mail address for the account", sid)
        return "no_address"
    try:
        portal = cfg.get("portal_login_url")
    except NotConfigured as e:
        raise ReminderNotSent(str(e)) from None
    claimed = await conn.fetchval(
        "INSERT INTO billing_trial_reminders (stripe_subscription_id) VALUES ($1) "
        "ON CONFLICT DO NOTHING RETURNING stripe_subscription_id", sid)
    if not claimed:
        return "already_sent"
    subject, text = trial_end_mail(sub.get("trial_end"), portal)
    if not await deliver_mail(email, subject, text):
        await conn.execute("DELETE FROM billing_trial_reminders WHERE stripe_subscription_id = $1", sid)
        raise ReminderNotSent("mail_failed")
    return "sent"


# ── usage: receipts over the quota and the number of agents ──────────────────

async def report_overage(conn, cfg: Optional[CatalogConfig] = None, month: Optional[str] = None,
                         now=None) -> dict:
    """Send unreported rows of evidence_overage_events (BELEG-ZAEHLUNG-1216) to the
    Stripe meter, one meter event per account and run, then mark them reported.

    A Stripe error stops the run before the rows are marked; the identifier makes
    a retry of the same rows count once at Stripe."""
    cfg = cfg or CatalogConfig.from_env()
    event_name = cfg.get("meter_event")
    ts = int((now or _dt.datetime.now(_dt.timezone.utc)).timestamp())
    sql = ("SELECT e.account_ref, a.stripe_customer_id, array_agg(e.id ORDER BY e.id) AS ids "
           "FROM evidence_overage_events e LEFT JOIN accounts a ON a.payer_ref = e.account_ref "
           "WHERE e.reported_at IS NULL")
    args = []
    if month:
        sql += " AND e.month_key = $1"
        args.append(month)
    sql += " GROUP BY e.account_ref, a.stripe_customer_id ORDER BY e.account_ref"
    rows = await conn.fetch(sql, *args)
    out = {"accounts": 0, "events": 0, "receipts": 0, "no_customer": 0, "already_at_stripe": 0}
    for r in rows:
        ids = list(r["ids"])
        if not r["stripe_customer_id"]:
            out["no_customer"] += len(ids)
            continue
        ident = "evq_" + hashlib.sha256(
            (r["account_ref"] + ":" + ",".join(map(str, ids))).encode()).hexdigest()[:48]
        try:
            stripe.billing.MeterEvent.create(
                event_name=event_name,
                payload={"stripe_customer_id": r["stripe_customer_id"], "value": str(len(ids))},
                identifier=ident,
                timestamp=ts,
            )
        except stripe.InvalidRequestError as e:
            # Stripe answers a repeated identifier with an error (test mode,
            # 2026-12-16), it does not drop it silently. The same identifier means
            # the same rows: an earlier run sent them and stopped before marking.
            # Anything else stays an error and leaves the rows unreported.
            if not _identifier_exists(e):
                raise
            out["already_at_stripe"] += len(ids)
        else:
            out["events"] += 1
        await conn.execute(
            "UPDATE evidence_overage_events SET reported_at = now() WHERE id = ANY($1::bigint[])", ids)
        out["accounts"] += 1
        out["receipts"] += len(ids)
    return out


def _identifier_exists(e: Exception) -> bool:
    return "already exists with identifier" in str(getattr(e, "user_message", None) or e)


def extra_agents(tier: str, agents: int) -> int:
    from app.billing import TIERS
    return max(0, int(agents) - int(TIERS[tier]["included_slots"]))


async def sync_agent_quantity(conn, payer_ref: str, cfg: Optional[CatalogConfig] = None) -> Optional[dict]:
    """Set the extra-agent item of the account's Base or Scale subscription to the
    number of agents above the plan's included ones. None without such a subscription."""
    from app.accounts import count_agents
    cfg = cfg or CatalogConfig.from_env()
    row = await conn.fetchrow(
        "SELECT stripe_subscription_id, tier FROM billing_subscriptions WHERE payer_ref = $1 "
        "AND active = true AND tier = ANY($2::text[]) LIMIT 1", payer_ref, list(AGENT_TIERS))
    if row is None:
        return None
    tier, sid = row["tier"], row["stripe_subscription_id"]
    price = cfg.get(f"{tier}_extra_agent")
    agents = await count_agents(conn, payer_ref)
    want = extra_agents(tier, agents)
    sub = stripe.Subscription.retrieve(sid)
    items = (sub.to_dict().get("items") or {}).get("data") or []
    item = next((i for i in items if (i.get("price") or {}).get("id") == price), None)
    action = "unchanged"
    if item is None and want > 0:
        stripe.SubscriptionItem.create(subscription=sid, price=price, quantity=want,
                                       proration_behavior="none")
        action = "created"
    elif item is not None and int(item.get("quantity") or 0) != want:
        stripe.SubscriptionItem.modify(item["id"], quantity=want, proration_behavior="none")
        action = "updated"
    return {"subscription": sid, "tier": tier, "agents": agents, "extra_agents": want, "action": action}


def ensure_overage_item(subscription_id: str, cfg: Optional[CatalogConfig] = None) -> str:
    """Give a Verifier Pro subscription that left its trial the metered overage item.

    While a subscription is set to pause at trial end Stripe refuses metered
    items, so the trial setting goes to `create_invoice` first; it has no effect
    once the trial is over. Returns what happened."""
    cfg = cfg or CatalogConfig.from_env()
    price = cfg.get("receipt_overage")
    sub = stripe.Subscription.retrieve(subscription_id).to_dict()
    if sub.get("status") != "active":
        return "not_active"
    items = (sub.get("items") or {}).get("data") or []
    if any((i.get("price") or {}).get("id") == price for i in items):
        return "present"
    behavior = ((sub.get("trial_settings") or {}).get("end_behavior") or {}).get("missing_payment_method")
    if behavior == "pause":
        stripe.Subscription.modify(subscription_id, trial_settings={
            "end_behavior": {"missing_payment_method": "create_invoice"}})
    stripe.SubscriptionItem.create(subscription=subscription_id, price=price)
    return "added"


async def sync_overage_items(conn, cfg: Optional[CatalogConfig] = None) -> list:
    rows = await conn.fetch(
        "SELECT stripe_subscription_id FROM billing_subscriptions WHERE active = true "
        "AND tier = 'verifier_pro' ORDER BY stripe_subscription_id")
    return [{"subscription": r["stripe_subscription_id"],
             "action": ensure_overage_item(r["stripe_subscription_id"], cfg)} for r in rows]


async def sync_all_agent_quantities(conn, cfg: Optional[CatalogConfig] = None) -> list:
    rows = await conn.fetch(
        "SELECT DISTINCT payer_ref FROM billing_subscriptions WHERE active = true "
        "AND payer_ref IS NOT NULL AND tier = ANY($1::text[]) ORDER BY payer_ref", list(AGENT_TIERS))
    return [await sync_agent_quantity(conn, r["payer_ref"], cfg) for r in rows]
