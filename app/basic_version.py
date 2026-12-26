"""The basic version: identity without a blockchain (ops CHINA-BASIC-1226).

`POST /identity/register-pop` with `"anchor": "none"` registers an agent for
which MolTrust never sends a transaction. It gets the same DID and the same
signed credential as everybody else. Decision Lars, 26.12.2026: agents in China
can use MolTrust without a blockchain and without a stablecoin, and nobody gets
anything through it that costs money or credits elsewhere.

**No anchor, anywhere.** The choice is stored per DID (`basic_version_agents`)
in the transaction that inserts the agent. Every path that signs asks here:

- register-pop does not call the anchor door at all,
- the doors in app/main.py for existing agents (`_anchor_skip_status`),
- the two batches in app/provenance/anchor.py and app/skill_anchor.py, in SQL,
- `erc8004_reputation.publish_verdict` and scripts/anchor_existing_keys.py.

docs/invariants/c-basic-version-never-anchored.yaml checks the tables every day.

**As little personal data as possible.** No mail address and no real name is
asked for. The agent row holds no network address, and app/agent_profile.py
derives no network or country.

**No free detour.** The protection is what the version contains, because a check
of the caller's country falls to any VPN:

- Same route, same rate limit counter and same proof of work as the standard
  registration. One key is one DID, so the choice cannot be changed later.
- No allowance hangs on the DID: no hourly free calls, no monthly credit floor,
  no free first issuance. A second registration therefore brings nothing that
  the first did not have.
- A key of such a DID reaches the calls in `FREE_SCOPE` and free reads. The rest
  needs an agent plan, paid by card at the standard price. That keeps the other
  per-account allowances (evidence receipts, canaries, ads checks) out as well.
- `CHAIN_CALLS` need a blockchain and stay closed with a plan too.

tests/test_basic_version.py tries each detour.
"""
from __future__ import annotations

import pathlib
from typing import Literal

import asyncpg
from fastapi.responses import JSONResponse

from app.credits import resolve_endpoint_key

# The field `anchor` of the registration.
Anchor = Literal["base", "none"]
ANCHOR_NONE = "none"

# The state of an anchor that will never be made. "pending" would promise one.
NOT_ANCHORED = "not_anchored"
REASON = "basic_version"

# Wording released by Lars on 26.12.2026 (MoltyCel/moltrust-security#77, 8091187461).
LIMITATION = (
    "The basic version works without a blockchain, so the time a credential was "
    "issued rests on MolTrust’s signature and cannot be checked independently."
)

PLANS_URL = "https://api.moltrust.ch/billing/plans"

_SCHEMA = (pathlib.Path(__file__).resolve().parent.parent
           / "migrations" / "2026-12-26_basic_version_agents.sql")

# What a key of a basic DID reaches without a plan, besides reads that cost
# nothing. Priced calls in this list still cost their credits.
FREE_SCOPE = frozenset({
    "GET /identity/verify/{did}",
    "GET /a2a/agent-card/{did}",
    "GET /reputation/query/{did}",
    "POST /identity/register-pop",
    "POST /identity/rotate-key",
    "POST /auth/signup-did",
    "POST /credentials/issue",
    "POST /credentials/verify",
    "POST /credentials/renew",
    "POST /credits/transfer",
    "POST /billing/checkout",
    "POST /billing/portal",
})

# Ending an identity or a credential is always possible, the DID may be in the path.
FREE_PREFIXES = ("/identity/revoke", "/credentials/revoke")

# Calls that read or write a blockchain for the caller. No plan opens them.
CHAIN_CALLS = frozenset({
    "GET /identity/nonce",
    "POST /identity/bind",
    "POST /identity/erc8004/register",
    "POST /identity/erc8004/validate",
    "POST /credentials/track-record",
    "POST /credits/deposit",
    "POST /anchors/batch",
})

CHECKOUT = {
    "endpoint": "POST /billing/checkout",
    "headers": {"X-API-Key": "the key of this request"},
    "body": {"tier": "base"},
}


# --------------------------------------------------------------------- store

async def ensure_table(conn) -> None:
    await conn.execute(_SCHEMA.read_text(encoding="utf-8"))


async def mark(conn, did: str) -> None:
    """Record the choice. Called in the transaction that inserts the agent."""
    await conn.execute("INSERT INTO basic_version_agents (did) VALUES ($1)", did)


async def is_basic(conn, did) -> bool:
    """True when `did` was registered in the basic version.

    Only a table that does not exist yet answers False: before the first
    deployment of this module no DID can have made the choice. Any other failure
    raises, so nothing is signed or given away on a guess.
    """
    if not did:
        return False
    try:
        return await conn.fetchval(
            "SELECT did FROM basic_version_agents WHERE did = $1", did) == did
    except asyncpg.exceptions.UndefinedTableError:
        return False


async def any_basic(conn, dids) -> bool:
    for did in dict.fromkeys(d for d in dids if d):
        if await is_basic(conn, did):
            return True
    return False


# ------------------------------------------------------------------- answers

def notice() -> dict:
    """The field `basic_version` that every check of such an agent carries."""
    return {"anchor": ANCHOR_NONE, "note": LIMITATION}


def with_notice(basic: bool, answer: dict) -> dict:
    """`answer`, with the notice when it is about a basic DID."""
    if basic:
        answer["basic_version"] = notice()
    return answer


def registration_anchor() -> dict:
    """`base_anchor` in the answer to the registration."""
    return {"tx_hash": None, "chain": None, "status": NOT_ANCHORED,
            "reason": REASON, "explorer": None}


def credential_anchor() -> dict:
    """`anchor` of a credential, with the keys the anchored form has."""
    return {"tx_hash": None, "block": None, "status": NOT_ANCHORED, "reason": REASON,
            "merkle_root": None, "merkle_proof": None, "explorer": None}


def _plan_hint() -> dict:
    return {"plans": PLANS_URL, "checkout": CHECKOUT, "basic_version": notice()}


def insufficient_credits(endpoint_key: str) -> JSONResponse:
    """The 402 for a basic DID. The standard one explains how to bind a wallet."""
    body = {
        "error": "insufficient_credits",
        "detail": "The basic version has no free calls and no credits. "
                  "An agent plan, paid by card, covers this call.",
        **_plan_hint(),
    }
    if endpoint_key in ("GET /identity/verify/{did}", "POST /credentials/verify"):
        body["without_key"] = "The same call is free without X-API-Key."
    return JSONResponse(status_code=402, content=body)


async def scope_refusal(conn, did: str, method: str, path: str) -> dict | None:
    """Body of the 403 for a call that is not part of the basic version, or None.

    `did` is a basic DID. Asked for every call that proves the DID, by key or by
    request signature.
    """
    from app.accounts import active_payer_for_did
    from app.credits import get_endpoint_cost

    key = resolve_endpoint_key(method, path.rstrip("/") or "/")
    if key in CHAIN_CALLS:
        return {
            "error": "not_in_basic_version",
            "detail": "This call needs a blockchain, and the basic version works "
                      "without one. No plan adds it.",
            "basic_version": notice(),
        }
    if key in FREE_SCOPE or path.startswith(FREE_PREFIXES):
        return None
    if method in ("GET", "HEAD", "OPTIONS") and get_endpoint_cost(method, path) == 0:
        return None
    if await active_payer_for_did(conn, did):
        return None
    return {
        "error": "not_in_basic_version",
        "detail": "This call is not part of the basic version. An agent plan, paid "
                  "by card, adds it at the price that applies to everyone.",
        **_plan_hint(),
    }
