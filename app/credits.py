"""MolTrust Credits — Internal credit ledger for API monetisation."""

import logging
import re

from app.api_key_store import lookup_forms, stored_form

logger = logging.getLogger("moltrust.credits")

# ---------------------------------------------------------------------------
# Endpoint pricing table (credits per call)
# ---------------------------------------------------------------------------

ENDPOINT_COSTS = {
    # Free tier
    "GET /health": 0,
    "GET /identity/resolve/{did}": 0,
    "GET /.well-known/did.json": 0,
    "GET /.well-known/agent.json": 0,
    "GET /agents/recent": 0,
    "GET /stats": 0,
    "GET /credits/pricing": 0,
    "GET /credits/balance/{did}": 0,
    "GET /credits/transactions/{did}": 0,
    # The key's own DID, balance and subscriptions (ops ADOPT-3-PATHS). Reading
    # your own balance must not cost from it.
    "GET /agent/me": 0,
    # Change subscriptions on the key's own DID (ops ADOPT-1-WATCH). Free: an
    # agent that is told about changes stops polling a paid lookup daily.
    "POST /caep/subscriptions": 0,
    "GET /caep/subscriptions": 0,
    "DELETE /caep/subscriptions/{id}": 0,
    "POST /caep/subscriptions/{id}/test": 0,
    "GET /caep/changes": 0,
    "POST /credits/transfer": 0,
    "GET /join": 0,
    "POST /auth/signup": 0,
    "POST /auth/signup-did": 0,
    # Test accounts for catalog reviewers (ops ARCADE-KATALOG-1223).
    "POST /auth/reviewer-access": 0,
    "POST /auth/reviewer-access/claim": 0,
    "GET /auth/github": 0,
    "GET /auth/github/callback": 0,
    "GET /skills": 0,
    "POST /payment/lightning/invoice": 0,
    # The board, both ways (ops G5). Declared rather than left to the
    # unknown-endpoint default of 0, because the decision is a decision: a
    # board that costs credits to read stays empty, and one that costs credits
    # to post on is answered by the agents who least need a partner. The rate
    # limit, not a price, is what keeps it from being flooded.
    "GET /board": 0,
    "POST /board": 0,

    # Free — checking an agent, a credential or a delegation, with a key as
    # without one and however many calls (decision Lars, 31.12.2026, ops
    # VERIFIKATION-NULL-1231). Issuing is what costs. The rate limit on each
    # route holds the load. A caller with a key paid 1, 2 and 1 before.
    "GET /identity/verify/{did}": 0,
    "POST /credentials/verify": 0,
    "POST /delegation/verify": 0,

    # Paid — Identity
    "POST /identity/register": 1,

    # Paid — Credentials (heavier compute)
    "POST /credentials/issue": 2,

    # Renewal is free, and listed rather than left to the default below. An
    # unknown endpoint also costs 0, so the price of coming back would then rest
    # on a line nobody wrote; whoever adds a price here has to delete this one.
    "POST /credentials/renew": 0,

    # Leak canary (ops LC-1). A canary is a credential from the same issuance
    # path, so it costs what a credential costs; otherwise it would be the cheap
    # way to get one. Reading one's own canaries, events and holds is free.
    "POST /canary/issue": 2,
    "GET /canary/list": 0,
    "GET /canary/events": 0,
    "GET /canary/holds": 0,
    "POST /canary/holds/release": 0,
    "POST /canary/enforce-hook": 0,
    "GET /canary/trust-list": 0,

    # Paid — Compliance (EU AI Act) — priced analogous to VC issuance
    "POST /compliance/assess": 2,
    "POST /compliance/declaration": 2,
    "GET /compliance/report/{did}": 1,
    "POST /compliance/incident": 2,

    # Paid — Anchoring
    "POST /anchors/batch": 2,

    # Paid — Delegation (UCAN)
    "POST /delegation/create": 2,

    # Paid — Reputation
    "GET /reputation/query/{did}": 1,
    "POST /reputation/rate": 1,
    # Batch: flat/proportional, not N x single price
    "POST /reputation/batch-sync": 2,

    # Paid — A2A
    "GET /a2a/agent-card/{did}": 1,

    # Sports
    "GET /sports/health": 0,
    "POST /sports/predictions/commit": 1,
    "GET /sports/predictions/verify/{hash}": 0,
    "GET /sports/predictions/history/{did}": 1,
    "PATCH /sports/predictions/settle/{hash}": 0,

    # Signal Providers
    "POST /sports/signals/register": 2,
    "GET /sports/signals/verify/{id}": 0,
    "GET /sports/signals/leaderboard": 0,
    "GET /sports/signals/badge/{id}": 0,

    # Fantasy Lineups
    "POST /sports/fantasy/lineups/commit": 1,
    "GET /sports/fantasy/lineups/verify/{hash}": 0,
    "PATCH /sports/fantasy/lineups/settle/{hash}": 0,
    "GET /sports/fantasy/history/{did}": 1,
}

# Patterns to collapse concrete paths into pricing keys
_ROUTE_PATTERNS = [
    (re.compile(r"^/identity/verify/(.+)$"), "/identity/verify/{did}"),
    (re.compile(r"^/identity/resolve/(.+)$"), "/identity/resolve/{did}"),
    (re.compile(r"^/reputation/query/(.+)$"), "/reputation/query/{did}"),
    (re.compile(r"^/compliance/report/(.+)$"), "/compliance/report/{did}"),
    (re.compile(r"^/a2a/agent-card/(.+)$"), "/a2a/agent-card/{did}"),
    (re.compile(r"^/credits/balance/(.+)$"), "/credits/balance/{did}"),
    (re.compile(r"^/caep/subscriptions/[^/]+/test$"), "/caep/subscriptions/{id}/test"),
    (re.compile(r"^/caep/subscriptions/[^/]+$"), "/caep/subscriptions/{id}"),
    (re.compile(r"^/credits/transactions/(.+)$"), "/credits/transactions/{did}"),
    (re.compile(r"^/sports/predictions/verify/(.+)$"), "/sports/predictions/verify/{hash}"),
    (re.compile(r"^/sports/predictions/history/(.+)$"), "/sports/predictions/history/{did}"),
    (re.compile(r"^/sports/predictions/settle/(.+)$"), "/sports/predictions/settle/{hash}"),
    (re.compile(r"^/sports/signals/verify/(.+)$"), "/sports/signals/verify/{id}"),
    (re.compile(r"^/sports/signals/badge/(.+)$"), "/sports/signals/badge/{id}"),
    (re.compile(r"^/sports/fantasy/lineups/verify/(.+)$"), "/sports/fantasy/lineups/verify/{hash}"),
    (re.compile(r"^/sports/fantasy/lineups/settle/(.+)$"), "/sports/fantasy/lineups/settle/{hash}"),
    (re.compile(r"^/sports/fantasy/history/(.+)$"), "/sports/fantasy/history/{did}"),
]


def resolve_endpoint_key(method: str, path: str) -> str:
    """Map a concrete request path to its pricing key."""
    for pattern, template in _ROUTE_PATTERNS:
        if pattern.match(path):
            return f"{method} {template}"
    return f"{method} {path}"


def get_endpoint_cost(method: str, path: str) -> int:
    """Return the credit cost for a request. Unknown endpoints default to 0."""
    key = resolve_endpoint_key(method, path)
    return ENDPOINT_COSTS.get(key, 0)


# ---------------------------------------------------------------------------
# Database helpers (all take an asyncpg connection)
# ---------------------------------------------------------------------------

async def get_balance(conn, did: str) -> int:
    """Return the credit balance for a DID, or 0 if no row exists."""
    row = await conn.fetchval(
        "SELECT balance FROM credit_balances WHERE did = $1", did
    )
    return row if row is not None else 0


async def ensure_balance_row(conn, did: str, initial: int = 0):
    """Create a balance row if it doesn't exist yet."""
    await conn.execute(
        "INSERT INTO credit_balances (did, balance) VALUES ($1, $2) ON CONFLICT (did) DO NOTHING",
        did, initial,
    )


async def grant_credits(conn, did: str, amount: int, reference: str, description: str):
    """Add credits to an agent and log the transaction."""
    await conn.execute(
        "UPDATE credit_balances SET balance = balance + $1, updated_at = NOW() WHERE did = $2",
        amount, did,
    )
    balance_after = await get_balance(conn, did)
    await conn.execute(
        """INSERT INTO credit_transactions
           (from_did, to_did, amount, tx_type, reference, description, balance_after)
           VALUES (NULL, $1, $2, 'grant', $3, $4, $5)""",
        did, amount, reference, description, balance_after,
    )


async def deduct_credits(conn, did: str, amount: int, reference: str):
    """Deduct credits atomically. Raises ValueError if insufficient funds."""
    row = await conn.fetchrow(
        "SELECT balance FROM credit_balances WHERE did = $1 FOR UPDATE", did
    )
    if row is None or row["balance"] < amount:
        current = row["balance"] if row else 0
        raise ValueError(f"Insufficient credits: have {current}, need {amount}")
    new_balance = row["balance"] - amount
    await conn.execute(
        "UPDATE credit_balances SET balance = $1, updated_at = NOW() WHERE did = $2",
        new_balance, did,
    )
    await conn.execute(
        """INSERT INTO credit_transactions
           (from_did, to_did, amount, tx_type, reference, description, balance_after)
           VALUES ($1, NULL, $2, 'api_call', $3, $4, $5)""",
        did, amount, reference, f"API call: {reference}", new_balance,
    )


async def transfer_credits(conn, from_did: str, to_did: str, amount: int, reference: str):
    """Atomic agent-to-agent transfer. Locks rows in sorted order to prevent deadlocks."""
    # The credits of a reviewer account are for the review (app/reviewer_access.py).
    from app.reviewer_access import is_reviewer_did
    if await is_reviewer_did(conn, from_did):
        raise ValueError("Credits of a reviewer test account cannot be transferred")
    dids = sorted([from_did, to_did])
    # Lock both rows in deterministic order
    for d in dids:
        await conn.fetchrow(
            "SELECT balance FROM credit_balances WHERE did = $1 FOR UPDATE", d
        )

    sender_balance = await get_balance(conn, from_did)
    if sender_balance < amount:
        raise ValueError(f"Insufficient credits: have {sender_balance}, need {amount}")

    new_sender = sender_balance - amount
    await conn.execute(
        "UPDATE credit_balances SET balance = $1, updated_at = NOW() WHERE did = $2",
        new_sender, from_did,
    )

    receiver_balance = await get_balance(conn, to_did)
    new_receiver = receiver_balance + amount
    await conn.execute(
        "UPDATE credit_balances SET balance = $1, updated_at = NOW() WHERE did = $2",
        new_receiver, to_did,
    )

    # Log both sides
    await conn.execute(
        """INSERT INTO credit_transactions
           (from_did, to_did, amount, tx_type, reference, description, balance_after)
           VALUES ($1, $2, $3, 'transfer', $4, $5, $6)""",
        from_did, to_did, amount, reference, f"Transfer to {to_did}", new_sender,
    )
    await conn.execute(
        """INSERT INTO credit_transactions
           (from_did, to_did, amount, tx_type, reference, description, balance_after)
           VALUES ($1, $2, $3, 'transfer', $4, $5, $6)""",
        from_did, to_did, amount, reference, f"Transfer from {from_did}", new_receiver,
    )


async def get_transactions(conn, did: str, limit: int = 50, offset: int = 0) -> list[dict]:
    """Return transaction history for a DID, newest first."""
    rows = await conn.fetch(
        """SELECT id, from_did, to_did, amount, tx_type, reference, description,
                  balance_after, created_at
           FROM credit_transactions
           WHERE from_did = $1 OR to_did = $1
           ORDER BY created_at DESC
           LIMIT $2 OFFSET $3""",
        did, limit, offset,
    )
    return [
        {
            "id": r["id"],
            "from_did": r["from_did"],
            "to_did": r["to_did"],
            "amount": r["amount"],
            "tx_type": r["tx_type"],
            "reference": r["reference"],
            "description": r["description"],
            "balance_after": r["balance_after"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# API key ↔ DID linking
# ---------------------------------------------------------------------------

async def resolve_did_from_api_key(conn, key: str) -> str | None:
    """Return the owner_did for an API key, or None."""
    return await conn.fetchval(
        "SELECT owner_did FROM api_keys WHERE key = ANY($1::text[])", lookup_forms(key)
    )


# One write per agent per this interval, not one per request. The point is to
# know whether an agent is talking to us, and a five-minute resolution answers
# that; a write on every call would put a row update on the hot path of an
# endpoint whose own design avoids network calls while a request is in flight.
_LAST_SEEN_THROTTLE_MIN = 5


async def touch_last_seen(conn, did: str) -> bool:
    """Mark `did` as having spoken, from the one place every key call passes.

    Before this, `last_seen` moved only where a handler remembered to call
    `update_last_seen` -- eight of them -- so an agent could hold a valid key,
    call us every half hour, and still age into "inactive". Measured on
    2026-10-06: of 265 agents with calls attributable in seven days, 19 had a
    `last_seen` more than a day behind their newest call and 4 more than a
    week. The identity is already resolved here for billing; the field it
    implies costs one throttled update.

    Never raises: this runs inside the credit middleware, before the request is
    served, and an agent must not get a 500 because a bookkeeping write failed.
    """
    try:
        # Beide Werte als Bindeparameter. Das Intervall kam vorher aus einer
        # f-Zeichenkette; bandit B608 meldete das, und zu Recht: eine Abfrage,
        # die aus Python zusammengesetzt wird, bleibt eine solche Abfrage, auch
        # wenn der eingesetzte Wert heute eine Konstante ist.
        await conn.execute(
            "UPDATE agents SET last_seen = now(), last_active_at = now() "
            "WHERE did = $1 AND (last_seen IS NULL "
            "OR last_seen < now() - make_interval(mins => $2))",
            did, _LAST_SEEN_THROTTLE_MIN,
        )
        return True
    except Exception as exc:  # noqa: BLE001 - bookkeeping must not fail a request
        logger.warning("touch_last_seen(%s) failed: %s", did, type(exc).__name__)
        return False


async def link_api_key_to_did(conn, key: str, did: str):
    """Link an API key to an agent DID (only if not already linked).

    Handles both DB-issued keys and env-var hardcoded keys:
    if the key doesn't exist in api_keys yet, insert it first.
    """
    result = await conn.execute(
        "UPDATE api_keys SET owner_did = $1 WHERE key = ANY($2::text[]) AND owner_did IS NULL",
        did, lookup_forms(key),
    )
    if result == "UPDATE 0":
        # Key might not be in DB (env-var key) — insert it, then link. A key that is
        # there under either form and already linked keeps its owner: ON CONFLICT
        # alone would not see a row that still holds the key itself.
        await conn.execute(
            "INSERT INTO api_keys (key, email, owner_did) SELECT $1::text, $2::text, $3::text "
            "WHERE NOT EXISTS (SELECT 1 FROM api_keys WHERE key = ANY($4::text[])) "
            "ON CONFLICT (key) DO UPDATE SET owner_did = $3 WHERE api_keys.owner_did IS NULL",
            stored_form(key), "env-hardcoded", did, lookup_forms(key),
        )
