"""Attack tests for PATCH /sports/fantasy/lineups/settle/{commitment_hash} and
PATCH /sports/predictions/settle/{commitment_hash} (claims C043, C044).

Handler alone, unchanged (tests/redteam/lab.py).
"""
import pytest

from tests.redteam import factory, factory_b2, lab

LINEUP = "/sports/fantasy/lineups/settle/"
PRED = "/sports/predictions/settle/"


async def _patch(handler, path, key, json, headers=None):
    app = lab.isolated_app(handler)
    h = {"X-API-Key": key, **(headers or {})}
    async with lab.client(app) as c:
        return await c.patch(path, json=json, headers=h)


@pytest.mark.asyncio
async def test_c043_foreign_key_cannot_settle_lineup(pool, monkeypatch):
    """C043: another agent's valid key cannot settle a lineup; silence: the lineup's own agent and the admin can."""
    adm = factory_b2.admin(monkeypatch)
    async with pool.acquire() as conn:
        owner = await factory.agent(conn)
        other = await factory.agent(conn)
        k_owner = await factory.key_for(conn, owner)
        k_other = await factory.key_for(conn, other)
        h1 = await factory_b2.lineup(conn, owner)
        h2 = await factory_b2.lineup(conn, owner)
    body = {"actual_score": 120.5}
    r = await _patch("fantasy_lineup_settle", LINEUP + h1, k_other, body)
    assert r.status_code == 403
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT settled_at FROM fantasy_lineups WHERE commitment_hash = $1", h1) is None
    r = await _patch("fantasy_lineup_settle", LINEUP + h1, k_other, body, {"x-admin-key": "wrong"})
    assert r.status_code == 403
    assert (await _patch("fantasy_lineup_settle", LINEUP + h1, k_owner, body)).status_code == 200
    assert (await _patch("fantasy_lineup_settle", LINEUP + h2, k_other, body,
                         {"x-admin-key": adm})).status_code == 200


@pytest.mark.asyncio
async def test_c044_foreign_key_cannot_settle_prediction(pool):
    """C044: another DID's valid key cannot settle a prediction; silence: the owner settles once, a second settle is 409."""
    async with pool.acquire() as conn:
        owner = await factory.agent(conn)
        other = await factory.agent(conn)
        k_owner = await factory.key_for(conn, owner)
        k_other = await factory.key_for(conn, other)
        k_nobody = await factory.key_for(conn, None)
        h = await factory_b2.prediction(conn, owner)
    body = {"result": "win", "score": "2-1"}
    for k in (k_other, k_nobody):
        r = await _patch("sports_predict_settle_admin", PRED + h, k, body)
        assert r.status_code == 403
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT settled_at FROM sports_predictions WHERE commitment_hash = $1", h) is None
    assert (await _patch("sports_predict_settle_admin", PRED + h, k_owner, body)).status_code == 200
    assert (await _patch("sports_predict_settle_admin", PRED + h, k_owner, body)).status_code == 409
