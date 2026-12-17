"""Charge and refund for the credit middleware (ops EXT-HASSAN-1214).

Rule: a metered request answered 402 leaves nothing behind.

Until 17.12.2026 the middleware charged after the handler. The pre-check before
it is not atomic, so with a balance that covers one call two concurrent calls
both reached the handler, both wrote, one charge went through and the other
request was answered 402 with its write still stored: a sports commitment that
anyone could verify, or a compliance assessment.

Now the charge comes first, with the same conditional UPDATE as before
(`balance >= cost`, one statement, no race). No row means 402 and the handler
never runs. A handler that answers >= 400 or raises gets the charge back as a
separate ledger row, because credit_transactions is append-only: failed calls
stay free, as they were.

`resolve_endpoint_key` is looked up on app.credits at call time on purpose, so
a test can replace it there (tests/test_credit_middleware.py, DB-error case).

Invariant: docs/invariants/c-no-write-without-charge.yaml.
"""
from __future__ import annotations

import logging

from app import credits as _credits

logger = logging.getLogger(__name__)

# Ledger tx_type of a returned charge: inflow, from_did NULL, to_did = caller,
# same reference as the api_call row it returns.
REFUND_TX_TYPE = "api_refund"


def endpoint_ref(method: str, path: str) -> str:
    return _credits.resolve_endpoint_key(method, path)


async def charge(pool, did: str, cost: int, ref: str) -> int | None:
    """Take `cost` credits from `did` and write the api_call ledger row.

    Returns the balance after the charge, or None if the balance did not cover
    it (or the DID has no balance row). Nothing is written in that case. A
    database error propagates; the caller answers 500 and runs no handler.
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            new_balance = await conn.fetchval(
                "UPDATE credit_balances "
                "SET balance = balance - $1, updated_at = NOW() "
                "WHERE did = $2 AND balance >= $1 "
                "RETURNING balance",
                cost, did,
            )
            if new_balance is None:
                return None
            await conn.execute(
                "INSERT INTO credit_transactions "
                "(from_did, to_did, amount, tx_type, reference, "
                "description, balance_after) "
                "VALUES ($1, NULL, $2, 'api_call', $3, $4, $5)",
                did, cost, ref, f"API call: {ref}", new_balance,
            )
    return new_balance


async def refund(pool, did: str, cost: int, ref: str, reason: str) -> int | None:
    """Return a charge taken by `charge` and write the api_refund ledger row.

    Returns the balance after the refund, or None if it could not be booked.
    Never raises: the caller is already answering a failure, and a refund that
    could not be booked leaves the caller charged, which is the stricter side.
    It is logged as an error so it can be booked by hand.
    """
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                new_balance = await conn.fetchval(
                    "UPDATE credit_balances "
                    "SET balance = balance + $1, updated_at = NOW() "
                    "WHERE did = $2 "
                    "RETURNING balance",
                    cost, did,
                )
                if new_balance is None:
                    logger.error("credit refund: no balance row for %s (cost=%s, ref=%s)",
                                 did, cost, ref)
                    return None
                await conn.execute(
                    "INSERT INTO credit_transactions "
                    "(from_did, to_did, amount, tx_type, reference, "
                    "description, balance_after) "
                    "VALUES (NULL, $1, $2, $3, $4, $5, $6)",
                    did, cost, REFUND_TX_TYPE, ref,
                    f"Refund: API call {reason}: {ref}", new_balance,
                )
        return new_balance
    except Exception as e:  # noqa: BLE001 - see docstring; class only, no message
        logger.error("credit refund failed for %s (cost=%s, ref=%s): %s",
                     did, cost, ref, type(e).__name__)
        return None
