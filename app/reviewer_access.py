"""Test accounts for the teams that review MCP servers for a catalog (ops ARCADE-KATALOG-1223).

A catalog that vets each server asks for a test account. Handing out a key by
mail puts a person in the path of every review and leaves a working key in a
mailbox. Here the reviewer asks for the account, and the proof is that they read
mail at the catalog's own domain:

    POST /auth/reviewer-access        {"email": "name@catalog.example"}
        -> a mail with a one-time code goes to that address, no key
    POST /auth/reviewer-access/claim  {"code": "..."}
        -> a DID, an API key bound to it and CREDITS credits, shown once

Who may ask is a positive list of mail domains, config/reviewer_domains.json.
Adding a catalog is a pull request on that file. A listed domain says that its
reviewers may ask; it does not say that MolTrust is listed there.

Abuse limits, in the order they bind:

1. The domain has to be on the list, compared as a whole. A subdomain or a
   lookalike does not match.
2. The code goes to the mailbox and is not in the answer. Only its SHA-256 is
   stored, it works once and for CODE_HOURS.
3. In 24 hours MAILS_PER_ADDRESS mail per address, MAILS_PER_NETWORK per domain
   from one caller network and MAILS_PER_DOMAIN per domain from all of them. The
   request carries no proof, so what one caller asks for must not use up the
   mails of the domain: until 25.12.2026 five made-up addresses did (ops
   FIX-REVIEWER-SPERRE-1225). The domain limit is what remains against a flood
   from many networks; the 429 names the mailbox that helps then.
4. ACCOUNTS_PER_DOMAIN accounts per domain at a time.
5. The key ends after KEY_DAYS. `expire_due` deactivates it, at start and every
   SWEEP_SECONDS.
6. The credits stay with the test agent: `transfer_credits` refuses a transfer
   out of a reviewer account (app/credits.py).
7. The agent has platform `test`. app/anchor_guard.py keeps the productive
   signer out of everything a test agent does, and no count of real agents
   includes it.

The account buys nothing that a paying customer gets by contract: no agent slot,
no plan, no SLA. Every other limit of the API applies to the key as to any other.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import pathlib
import re
import secrets
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from slowapi import Limiter

from app import ignored_fields
from app.api_key_store import stored_form
from app.ip_anon import anonymize_ip

logger = logging.getLogger("moltrust.reviewer_access")

DOMAINS_FILE = pathlib.Path(__file__).resolve().parent.parent / "config" / "reviewer_domains.json"

CREDITS = 2000
KEY_DAYS = 30
CODE_HOURS = 24
ACCOUNTS_PER_DOMAIN = 3
MAILS_PER_ADDRESS = 1
# As many as a domain can hold accounts. Seven networks have to work together to
# reach the domain limit.
MAILS_PER_NETWORK = 3
MAILS_PER_DOMAIN = 20
# IPv6 is counted per /48, the size a site gets. Whoever has one can change the
# /64 with every call.
V6_PREFIX = 48
SWEEP_SECONDS = 600
RATE_LIMIT = "5/minute"

PLATFORM = "test"
SIGNUP_METHOD = "reviewer_access"
CONTACT = "info@moltrust.ch"
GUIDE_URL = "https://moltrust.ch/mcp-review.html"

router = APIRouter(tags=["auth"])


def _client_key(request) -> str:
    from app.main import _ratelimit_key
    return _ratelimit_key(request)


_limiter = Limiter(key_func=_client_key)


def _ip_hash(request) -> str:
    """sha256 over the /24 (IPv4) or /48 (IPv6) the call came from. Only good for
    counting; `expire_due` removes it after two days. A caller without a readable
    address counts as one network with all others of that kind."""
    net = anonymize_ip(_client_key(request)) or "unknown"
    try:
        addr = ipaddress.ip_address(net)
    except ValueError:
        pass
    else:
        if addr.version == 6:
            net = str(ipaddress.ip_network(f"{addr}/{V6_PREFIX}", strict=False).network_address)
    return "sha256:" + hashlib.sha256(f"reviewer-access|{net}".encode()).hexdigest()


# The address becomes a mail header: one ASCII address, no space, no line break and
# no separator that a mail server could read as a second recipient.
_ADDRESS = re.compile(r"[a-z0-9._%+'-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+")


class ReviewerRequest(BaseModel):
    email: str = Field(
        min_length=3, max_length=254,
        description="Your address at the catalog's own mail domain. The code goes there.",
        examples=["reviewer@catalog.example"])

    @field_validator("email")
    @classmethod
    def _one_plain_address(cls, v: str) -> str:
        v = v.strip().lower()
        if not _ADDRESS.fullmatch(v):
            raise ValueError("Send one plain mail address, name@domain")
        return v


class ReviewerClaim(ignored_fields.NamesIgnoredFields):
    code: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$",
                      description="The one-time code from the mail.")


def listed_domains() -> frozenset[str]:
    """The domains whose reviewers may ask. An unreadable list raises: nobody is
    let in on a guess."""
    data = json.loads(DOMAINS_FILE.read_text(encoding="utf-8"))
    return frozenset(d["domain"] for d in data["domains"])


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


async def ensure_tables(conn) -> None:
    """Mirrors migrations/2026-12-23_reviewer_access.sql and
    migrations/2026-12-25_reviewer_access_network.sql."""
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS reviewer_access (
            id              BIGSERIAL   PRIMARY KEY,
            email           TEXT        NOT NULL,
            email_domain    TEXT        NOT NULL,
            code_sha256     TEXT        NOT NULL UNIQUE,
            requested_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            code_expires_at TIMESTAMPTZ NOT NULL,
            claimed_at      TIMESTAMPTZ,
            did             TEXT        UNIQUE,
            key_digest      TEXT,
            key_expires_at  TIMESTAMPTZ
        )
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_reviewer_access_domain "
        "ON reviewer_access (email_domain, requested_at)")
    await conn.execute("ALTER TABLE reviewer_access ADD COLUMN IF NOT EXISTS ip_hash TEXT")


async def is_reviewer_did(conn, did: str) -> bool:
    """True when `did` belongs to a reviewer account, ended or not.

    Only a missing table answers False: no such account can exist before it. It
    is asked for first, because an error would end the caller's transaction. Any
    other failure raises and the caller's request fails.
    """
    if await conn.fetchval("SELECT to_regclass('reviewer_access')") is None:
        return False
    return bool(await conn.fetchval("SELECT 1 FROM reviewer_access WHERE did = $1", did))


async def _open_accounts(conn, domain: str) -> int:
    return await conn.fetchval(
        "SELECT count(*) FROM reviewer_access "
        "WHERE email_domain = $1 AND key_expires_at > now()", domain)


async def expire_due(conn) -> list[str]:
    """Deactivate the keys whose time is over and drop requests nobody claimed.

    Returns the digests of every ended reviewer key, not only of those ended
    now: each process holds its own key set, and another one may have done the
    update."""
    await conn.execute(
        "UPDATE api_keys SET active = false FROM reviewer_access r "
        "WHERE api_keys.owner_did = r.did AND api_keys.signup_method = $1 "
        "AND r.key_expires_at <= now() AND api_keys.active", SIGNUP_METHOD)
    # Two days: past the validity of the code and past the 24 hours the mail
    # limits count.
    await conn.execute(
        "DELETE FROM reviewer_access WHERE claimed_at IS NULL "
        "AND requested_at < now() - interval '2 days'")
    # A claimed row stays with the account, the network it was asked from does not.
    await conn.execute(
        "UPDATE reviewer_access SET ip_hash = NULL WHERE ip_hash IS NOT NULL "
        "AND requested_at < now() - interval '2 days'")
    rows = await conn.fetch(
        "SELECT key_digest FROM reviewer_access WHERE key_expires_at <= now()")
    return [r["key_digest"] for r in rows]


async def sweep_once(pool, digests: set[str]) -> int:
    """One pass of `expire_due`; the ended keys leave `digests`."""
    async with pool.acquire() as conn:
        ended = await expire_due(conn)
    before = len(digests)
    digests.difference_update(ended)
    return before - len(digests)


async def _sweep_forever() -> None:
    from app import main as m
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            n = await sweep_once(m.db_pool, m.API_KEY_DIGESTS)
            if n:
                logger.info("reviewer access: %s key(s) ended", n)
        except Exception as e:  # noqa: BLE001 - one failed pass must not end the loop
            logger.error("reviewer access sweep failed: %s", type(e).__name__)


_sweeper: asyncio.Task | None = None


@router.on_event("startup")
async def _start() -> None:
    """Runs after the pool and the key set exist: app/main.py registers its own
    startup handlers before it includes this router. Runs again from there when
    the database came up after the API."""
    global _sweeper
    from app import main as m
    if m.db_pool is None:
        return
    try:
        async with m.db_pool.acquire() as conn:
            await ensure_tables(conn)
        await sweep_once(m.db_pool, m.API_KEY_DIGESTS)
    except Exception as e:  # noqa: BLE001 - the API starts without this route rather than not at all
        logger.error("reviewer access start failed: %s", type(e).__name__)
    if _sweeper is None or _sweeper.done():
        _sweeper = asyncio.create_task(_sweep_forever())


@router.on_event("shutdown")
async def _stop() -> None:
    if _sweeper is not None:
        _sweeper.cancel()


def _pool():
    from app.main import db_pool
    if db_pool is None:
        raise HTTPException(503, "Database unavailable")
    return db_pool


def _mail(code: str) -> tuple[str, str]:
    return (
        "Your MolTrust test account for reviewers",
        "Somebody asked for a MolTrust test account with this address. It is for teams that "
        "review MCP servers for a catalog.\n\n"
        "This call creates the account and returns its API key once:\n\n"
        "curl -X POST https://api.moltrust.ch/auth/reviewer-access/claim \\\n"
        "  -H 'Content-Type: application/json' \\\n"
        f"  -d '{{\"code\": \"{code}\"}}'\n\n"
        f"The code works once and for {CODE_HOURS} hours. The key works for {KEY_DAYS} days and "
        f"comes with {CREDITS} credits. Send it as the X-API-Key header to "
        "https://api.moltrust.ch/mcp\n\n"
        f"Guide for reviewers: {GUIDE_URL}\n\n"
        "If you did not ask for this, ignore the mail. Without the call no account is created.\n\n"
        f"MolTrust, {CONTACT}\n",
    )


@router.post("/auth/reviewer-access", status_code=202)
@_limiter.limit(RATE_LIMIT)
async def request_reviewer_access(request: Request, body: ReviewerRequest):
    """Ask for a test account as a catalog reviewer. The one-time code goes to
    your mailbox at the catalog's domain; the answer never contains it."""
    domain = body.email.rpartition("@")[2]
    if domain not in listed_domains():
        return JSONResponse(status_code=403, content={
            "error": "domain_not_listed",
            "detail": "Reviewer accounts go to the mail domains of catalogs on our list. "
                      f"Write to {CONTACT} from your catalog's domain and we add it.",
            "free_key": "POST https://api.moltrust.ch/identity/register-usage with an empty body "
                        "returns a DID and a free API key, for everybody.",
        })
    code, ip_hash = secrets.token_hex(32), _ip_hash(request)
    async with _pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))",
                               "reviewer_access:" + domain)
            if await _open_accounts(conn, domain) >= ACCOUNTS_PER_DOMAIN:
                raise HTTPException(429, f"This domain already has {ACCOUNTS_PER_DOMAIN} reviewer "
                                         f"accounts. One frees up when its {KEY_DAYS} days end. "
                                         f"If you need one earlier, write to {CONTACT}.")
            sent = await conn.fetchrow(
                "SELECT count(*) AS domain, count(*) FILTER (WHERE email = $2) AS address, "
                "count(*) FILTER (WHERE ip_hash = $3) AS network "
                "FROM reviewer_access WHERE email_domain = $1 "
                "AND requested_at > now() - interval '24 hours'", domain, body.email, ip_hash)
            if (sent["address"] >= MAILS_PER_ADDRESS or sent["network"] >= MAILS_PER_NETWORK
                    or sent["domain"] >= MAILS_PER_DOMAIN):
                raise HTTPException(429, "No further code today. The limit in 24 hours is "
                                         f"{MAILS_PER_ADDRESS} mail per address, "
                                         f"{MAILS_PER_NETWORK} per domain from one network and "
                                         f"{MAILS_PER_DOMAIN} per domain. If no code is in your "
                                         f"mailbox, write to {CONTACT}.")
            row_id = await conn.fetchval(
                "INSERT INTO reviewer_access (email, email_domain, code_sha256, code_expires_at, ip_hash) "
                "VALUES ($1, $2, $3, now() + make_interval(hours => $4), $5) RETURNING id",
                body.email, domain, _digest(code), CODE_HOURS, ip_hash)
    from app.subscriptions import deliver_mail
    if not await deliver_mail(body.email, *_mail(code)):
        # A code nobody received must not use up the address's mail for the day.
        async with _pool().acquire() as conn:
            await conn.execute("DELETE FROM reviewer_access WHERE id = $1", row_id)
        raise HTTPException(503, f"The mail could not be sent. Try again later or write to {CONTACT}.")
    return {"status": "mail_sent", "code_valid_hours": CODE_HOURS,
            "next": "POST /auth/reviewer-access/claim with the code from the mail"}


@router.post("/auth/reviewer-access/claim")
@_limiter.limit(RATE_LIMIT)
async def claim_reviewer_access(request: Request, body: ReviewerClaim):
    """Turn the code from the mail into a test account: a DID, an API key and
    credits. Works once; the key is shown once."""
    from app import main as m
    from app.credits import ensure_balance_row, grant_credits
    did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
    key = f"mt_{secrets.token_hex(16)}"
    async with _pool().acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT id, email, email_domain FROM reviewer_access "
                "WHERE code_sha256 = $1 AND claimed_at IS NULL AND code_expires_at > now() "
                "FOR UPDATE", _digest(body.code))
            if row is None:
                raise HTTPException(404, "This code is unknown, used or expired. "
                                         "Ask for a new one: POST /auth/reviewer-access")
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))",
                               "reviewer_access:" + row["email_domain"])
            if await _open_accounts(conn, row["email_domain"]) >= ACCOUNTS_PER_DOMAIN:
                raise HTTPException(429, f"This domain already has {ACCOUNTS_PER_DOMAIN} reviewer "
                                         f"accounts. Write to {CONTACT}.")
            await conn.execute(
                "INSERT INTO agents (did, display_name, platform, agent_type, created_at) "
                "VALUES ($1, $2, $3, 'external', now() AT TIME ZONE 'utc')",
                did, "catalog-reviewer", PLATFORM)
            await conn.execute(
                "INSERT INTO api_keys (key, email, owner_did, signup_method) VALUES ($1, $2, $3, $4)",
                stored_form(key), row["email"], did, SIGNUP_METHOD)
            await ensure_balance_row(conn, did, 0)
            await grant_credits(conn, did, CREDITS, "reviewer_access", "Credits for a catalog review")
            expires = await conn.fetchval(
                "UPDATE reviewer_access SET claimed_at = now(), did = $2, "
                "key_expires_at = now() + make_interval(days => $3), key_digest = $4 "
                "WHERE id = $1 RETURNING key_expires_at",
                row["id"], did, KEY_DAYS, stored_form(key))
    m.API_KEY_DIGESTS.add(stored_form(key))
    return {
        "status": "created", "did": did, "api_key": key,
        "credits": CREDITS, "expires_at": expires.isoformat(),
        "mcp_endpoint": "https://api.moltrust.ch/mcp", "header": "X-API-Key",
        "limits": {"credit_transfer": "refused", "on_chain_anchor": "skipped (platform=test)",
                   "accounts_per_domain": ACCOUNTS_PER_DOMAIN},
        "guide": GUIDE_URL,
        "note": "Save this key. It is shown once.",
        **ignored_fields.answer(body),
    }
