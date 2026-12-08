"""Attack tests for POST /identity/erc8004/validate (claims C091-C093).

Handler alone, unchanged (tests/redteam/lab.py). The ERC-8004 feedback write is
recorded instead of signed (factory_b3.feedback); ownerOf is answered by the
chain stub, web3 clients are rebuilt per test.
"""
import pytest

from tests.redteam import factory, factory_b2, factory_b3, lab, verdicts
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture
from tests.redteam.factory_b3 import feedback, issued  # noqa: F401  fixtures

VALIDATE = "/identity/erc8004/validate"


async def _validate(agent_id, key):
    app = lab.isolated_app("erc8004_validate")
    async with lab.client(app) as c:
        return await c.post(VALIDATE, json={"erc8004_agent_id": agent_id},
                            headers={"X-API-Key": key})


@pytest.mark.asyncio
async def test_c091_database_unavailable_refuses_without_signing(issuer_key, pool, feedback, issued, chain, monkeypatch):
    """C091: with the database gone (no pool, or a pool that fails) nothing is signed or posted; silence: with the database an agent caller gets an assessment."""
    import app.main as main
    async with pool.acquire() as conn:
        caller = await factory.agent(conn)
        key = await factory.key_for(conn, caller)
    aid = factory_b3.agent_id()

    monkeypatch.setattr(main, "db_pool", None)
    r = await _validate(aid, key)
    assert r.status_code == 503
    monkeypatch.setattr(main, "db_pool", verdicts.DownPool())
    async with factory_b2.lenient_client(lab.isolated_app("erc8004_validate")) as c:
        r = await c.post(VALIDATE, json={"erc8004_agent_id": aid}, headers={"X-API-Key": key})
    assert r.status_code >= 500
    assert issued == [] and feedback.calls == [] and chain.sent() == []

    monkeypatch.setattr(main, "db_pool", pool)
    ok = await _validate(aid, key)
    assert ok.status_code == 200, ok.text
    assert ok.json()["validated"] is True and ok.json()["credential"]["proof"]


@pytest.mark.asyncio
async def test_c092_key_without_agent_refused_before_signing(issuer_key, pool, feedback, issued, chain):
    """C092: an API key with no agent behind it is refused, nothing signed or sent; silence: an agent's key validates a third-party subject."""
    async with pool.acquire() as conn:
        orphan_key = await factory.key_for(conn, None)
        caller = await factory.agent(conn)
        key = await factory.key_for(conn, caller)
        subject = await factory.agent(conn)
        aid = factory_b3.agent_id()
        await factory_b3.link_erc8004(conn, subject, aid)
    r = await _validate(aid, orphan_key)
    assert r.status_code == 403
    assert feedback.calls == [] and chain.sent() == []
    assert issued == []
    ok = await _validate(aid, key)
    assert ok.status_code == 200, ok.text
    assert ok.json()["moltrust_did"] == subject
    assert len(feedback.calls) == 1 and len(issued) == 1


@pytest.mark.asyncio
async def test_c093_test_agent_on_either_side_posts_no_feedback(issuer_key, pool, feedback, chain):
    """C093: a platform=test caller, and separately a platform=test subject, post no on-chain feedback; silence: two non-test agents do."""
    async with pool.acquire() as conn:
        test_caller = await factory.agent(conn, platform="test")
        k_test = await factory.key_for(conn, test_caller)
        caller = await factory.agent(conn)
        k_live = await factory.key_for(conn, caller)
        live_subject = await factory.agent(conn)
        test_subject = await factory.agent(conn, platform="test")
        aid_live, aid_test = factory_b3.agent_id(), factory_b3.agent_id()
        await factory_b3.link_erc8004(conn, live_subject, aid_live)
        await factory_b3.link_erc8004(conn, test_subject, aid_test)

    r = await _validate(aid_live, k_test)
    assert r.status_code == 200, r.text
    assert r.json()["on_chain_tx"] is None
    r = await _validate(aid_test, k_live)
    assert r.status_code == 200, r.text
    assert r.json()["on_chain_tx"] is None
    assert feedback.calls == [] and chain.sent() == []

    ok = await _validate(aid_live, k_live)
    assert ok.status_code == 200, ok.text
    assert ok.json()["on_chain_tx"]
    assert [c[0] for c in feedback.calls] == [aid_live]
