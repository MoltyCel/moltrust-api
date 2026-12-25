"""The agent slots of a paying account: one check for every keyed register route.

A paying account (an api_key with a payer_ref and at least one active
subscription) has a number of agent slots, app/accounts.py slot_quota. Until
ops FIX-SLOT-DUAL-1219 the check stood inside POST /identity/register, and POST
/identity/erc8004/register had none: it created agents past the limit and never
wrote them into agent_payer, so the check of the other route could not count
them either.

`claim` is the check and the record in one step. Call it in the transaction that
inserts the agent, before the INSERT: when the INSERT fails, the slot is free
again. Guarded by scripts/check_slot_gate_on_register.py
(docs/invariants/c-slot-gate-on-register.yaml).
"""
from fastapi import HTTPException

from app import accounts, register_hint


def _refusal(used: int, quota: int) -> HTTPException:
    return HTTPException(402, {
        "error": "slot_limit_reached",
        "message": (
            f"Your plan includes {quota} agent slot(s) and "
            f"{used} are in use. Buy an additional slot "
            f"($6/mo) to register another agent."
        ),
        "used": used,
        "quota": quota,
        "add_slot_tier": "slot",
        "checkout": {
            "endpoint": "POST /billing/checkout",
            "headers": {"X-API-Key": "the key of this request"},
            "body": {"tier": "slot"},
        },
        "pricing_url": "https://moltrust.ch/pricing",
        "register_hint": register_hint.HINT_OBJECT,
    })


async def claim(conn, api_key: str, did: str) -> None:
    """Take one slot of the key's account for `did`, or raise 402.

    A key without an account does nothing here. An account without an active
    paid subscription (quota 0) has no slot limit; its agent is recorded, so it
    counts once the account buys a plan. Create-time only: agents an account
    already has above its quota are never touched.

    Registrations of one account are serialised until the caller's transaction
    ends. Without the lock, parallel calls all read the same count and share the
    last free slot.
    """
    payer_ref = await accounts.payer_ref_for_key(conn, api_key)
    if not payer_ref:
        return
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('agent_slots:' || $1))", payer_ref)
    quota = await accounts.slot_quota(conn, payer_ref)
    if quota > 0:
        used = await accounts.count_agents(conn, payer_ref)
        if used >= quota:
            raise _refusal(used, quota)
    await accounts.link_agent(conn, did, payer_ref)
