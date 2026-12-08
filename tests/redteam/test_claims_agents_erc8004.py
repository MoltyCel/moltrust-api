"""Attack tests for GET /agents/{did}/erc8004 (claims C003, C004).

Handler alone, unchanged (tests/redteam/lab.py). The token transfer is
simulated the way the service learns of one: the recurring owner re-check
(app/erc8004_binding.recheck) is run with an ownerOf that answers a different
address than the one recorded at link time.
"""
import random

import pytest

from app import erc8004_binding as binding
from tests.redteam import factory, lab

OWNER = "0x" + "a1" * 20
OTHER = "0x" + "b2" * 20


def _agent_id():
    return random.randint(10 ** 8, 2 * 10 ** 9)


async def _link(conn, did, agent_id, owner=OWNER):
    await conn.execute("UPDATE agents SET erc8004_agent_id = $2 WHERE did = $1", did, agent_id)
    await binding.record_link(conn, agent_id, did, owner, binding.ORIGIN_AUTOLINK)


async def _recheck(conn, owners):
    def read_owner(agent_id):
        if agent_id in owners:
            return owners[agent_id]
        raise binding.OwnerUnreadable("not part of this test")
    return await binding.recheck(conn, read_owner=read_owner)


async def _file(path):
    app = lab.isolated_app("erc8004_registration_file")
    async with lab.client(app) as c:
        return await c.get(path)


def _claims(reg, agent_id):
    return (any(r.get("agentId") == agent_id for r in reg["registrations"])
            or any(str(agent_id) in a for a in reg["alsoKnownAs"][1:]))


@pytest.mark.asyncio
async def test_c003_transferred_token_not_claimed_for_did(pool):
    """C003: after ownerOf moves to another address the registration file no longer claims the token; silence: a still-confirmed link is returned with it."""
    moved_id, kept_id = _agent_id(), _agent_id()
    async with pool.acquire() as conn:
        moved = await factory.agent(conn)
        kept = await factory.agent(conn)
        await _link(conn, moved, moved_id)
        await _link(conn, kept, kept_id)
    before = (await _file(f"/agents/{moved}/erc8004")).json()
    assert _claims(before, moved_id)
    async with pool.acquire() as conn:
        await _recheck(conn, {moved_id: OTHER, kept_id: OWNER})
    reg = (await _file(f"/agents/{moved}/erc8004")).json()
    assert not _claims(reg, moved_id)
    assert reg.get("moltrust_link", {}).get("confirmed") is False
    ok = (await _file(f"/agents/{kept}/erc8004")).json()
    assert _claims(ok, kept_id) and ok["active"] is True


@pytest.mark.asyncio
async def test_c004_revoked_linked_did_inactive_without_score(pool):
    """C004: a revoked linked DID with ratings is active:false and carries no trust score; silence: an unrevoked linked DID is active with its score."""
    async with pool.acquire() as conn:
        dids = []
        for _ in range(2):
            d = await factory.agent(conn)
            await _link(conn, d, _agent_id())
            rater = await factory.agent(conn)
            await conn.execute("INSERT INTO ratings (from_did, to_did, score) VALUES ($1, $2, 5)", rater, d)
            dids.append(d)
        revoked, live = dids
        await conn.execute(
            "UPDATE agents SET revoked_at = now(), revocation_reason = 'redteam fixture' WHERE did = $1", revoked)
    reg = (await _file(f"/agents/{revoked}/erc8004")).json()
    assert reg["active"] is False and reg["revoked"]
    assert "Trust score" not in reg["description"] and "5.0" not in reg["description"]
    ok = (await _file(f"/agents/{live}/erc8004")).json()
    assert ok["active"] is True
    assert "Trust score: 5.0/5" in ok["description"]
