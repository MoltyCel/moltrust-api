"""Subjects for the attack tests: agents, keys, scores, revocations.

Every row this creates carries the display-name prefix ``rt-`` so a reader of
the CI database can tell red-team fixtures apart. The CI database is thrown
away after the job; nothing here is cleaned up row by row.
"""
from __future__ import annotations

import uuid


def new_did() -> str:
    return f"did:moltrust:{uuid.uuid4().hex[:16]}"


async def agent(conn, *, platform: str = "lab", agent_type: str = "external",
                revoked: bool = False, wallet: str | None = None) -> str:
    did = new_did()
    await conn.execute(
        "INSERT INTO agents (did, display_name, platform, agent_type) VALUES ($1, $2, $3, $4)",
        did, f"rt-{did[-8:]}", platform, agent_type)
    if revoked:
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' WHERE did = $1",
            did)
    if wallet:
        await conn.execute("UPDATE agents SET wallet_address = $2 WHERE did = $1", did, wallet)
    return did


async def key_for(conn, did: str | None, *, balance: int = 1000) -> str:
    """An API key bound to ``did`` (or to nobody), accepted by verify_api_key."""
    import app.main as main
    key = f"mt_rt_{uuid.uuid4().hex}"
    if did:
        await conn.execute(
            "INSERT INTO credit_balances (did, balance) VALUES ($1, $2) "
            "ON CONFLICT (did) DO UPDATE SET balance = EXCLUDED.balance", did, balance)
    await conn.execute(
        "INSERT INTO api_keys (key, email, owner_did) VALUES ($1, $2, $3)",
        key, f"rt+{uuid.uuid4().hex[:8]}@lab.invalid", did)
    main.API_KEYS.add(key)
    return key


async def seed_score(conn, did: str, score: float) -> None:
    """A behavioural score without endorsements (swarm_seeds.base_score)."""
    await conn.execute(
        "INSERT INTO swarm_seeds (did, base_score) VALUES ($1, $2) "
        "ON CONFLICT (did) DO UPDATE SET base_score = EXCLUDED.base_score", did, score)


def admin_key() -> str:
    import os
    return os.environ.get("ADMIN_KEY") or ""
