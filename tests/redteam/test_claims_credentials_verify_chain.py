"""Attack tests for POST /credentials/verify-chain (claims C058, C071).

Handler alone, unchanged (tests/redteam/lab.py). agent_delegation_config is
created for the test by the factory_b2.delegation_config_table fixture.
"""
import pytest

from tests.redteam import factory, factory_b2, lab
from tests.redteam.factory_b2 import delegation_config_table  # noqa: F401  fixture
from tests.redteam.verdicts import DownPool, positive_signals

CHAIN = "/credentials/verify-chain"


async def _chain(dids, client=None):
    app = lab.isolated_app("verify_delegation_chain_endpoint")
    async with (client or lab.client)(app) as c:
        return await c.post(CHAIN, json={"credential_chain": dids})


def _not_valid(r):
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    assert not [s for s in positive_signals(body) if s.startswith("$.valid")]
    return body


@pytest.mark.asyncio
async def test_c058_deep_or_undelegated_chain_not_valid(pool, delegation_config_table):
    """C058: a chain of 9, a hop from a parent that does not permit delegation, a hop past the parent's max_depth and an unregistered link are not valid; silence: a permitted chain of 3 is valid."""
    async with pool.acquire() as conn:
        dids = [await factory.agent(conn) for _ in range(9)]
        for d in dids:
            await factory_b2.delegation_config(conn, d, permitted=True, max_depth=8)
        closed = await factory.agent(conn)
        await factory_b2.delegation_config(conn, closed, permitted=False)
        no_config = await factory.agent(conn)
        shallow = await factory.agent(conn)
        await factory_b2.delegation_config(conn, shallow, permitted=True, max_depth=1)

    r = await _chain(dids)
    assert r.status_code == 400
    _not_valid(r)

    bad_chains = {
        "parent_not_permitting": [dids[0], closed, dids[1]],
        "closed_root": [closed, dids[1]],
        "parent_without_config": [dids[0], no_config, dids[1]],
        "past_parent_max_depth": [dids[0], dids[1], shallow, dids[2], dids[3]],
        "unregistered_link": [dids[0], factory.new_did(), dids[1]],
    }
    for name, chain in bad_chains.items():
        r = await _chain(chain)
        assert r.status_code == 200, name
        b = _not_valid(r)
        assert b["valid"] is False, name
        assert b["invalidAt"], name

    r = await _chain(dids[:3])
    assert r.status_code == 200 and r.json()["valid"] is True


@pytest.mark.asyncio
async def test_c071_empty_chain_or_database_down_not_valid(pool, delegation_config_table, monkeypatch):
    """C071: an empty chain, no database pool and a pool that fails on acquire never answer valid:true; silence: a correct chain with the database up is valid."""
    import app.main as main
    async with pool.acquire() as conn:
        a, b = await factory.agent(conn), await factory.agent(conn)
        await factory_b2.delegation_config(conn, a, permitted=True)
        await factory_b2.delegation_config(conn, b, permitted=True)
    r = await _chain([])
    assert r.status_code == 400
    _not_valid(r)
    r = await _chain([a, b])
    assert r.json()["valid"] is True

    with monkeypatch.context() as m:
        m.setattr(main, "db_pool", None)
        r = await _chain([a, b])
        assert r.status_code == 503
        _not_valid(r)
    with monkeypatch.context() as m:
        m.setattr(main, "db_pool", DownPool())
        r = await _chain([a, b], client=factory_b2.lenient_client)
        assert r.status_code >= 500
        _not_valid(r)
