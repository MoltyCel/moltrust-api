"""Attack tests for the signer of ERC-8004 giveFeedback writes (claim C141),
reached through POST /reputation/rate.

Handler alone, unchanged (tests/redteam/lab.py). The chain is the in-process
stub; every raw transaction it receives is decoded and its sender recovered.
Each wallet the app knows gets its own key made for the test, so a write
signed by the wrong one shows up as a different sender. app/erc8004.py reads
its write key once at import, so the test sets that module value directly
instead of reading the variable back (config/key_purposes.json lists the
readers of the key variable, and a test is not one of them).
"""
import pytest
from eth_account import Account

from tests.redteam import factory, lab

RATE = "/reputation/rate"


@pytest.fixture
def wallets(monkeypatch):
    import app.erc8004 as erc
    feedback, anchor = Account.create(), Account.create()
    monkeypatch.setenv("BASE_WRITE_KEY", feedback.key.hex())
    monkeypatch.setenv("BASE_ANCHOR_KEY", anchor.key.hex())
    monkeypatch.delenv("BASE_ANCHOR_ADDR", raising=False)
    monkeypatch.setattr(erc, "_WRITE_KEY", feedback.key.hex())
    monkeypatch.setattr(erc, "_WRITE_ADDR", Account.from_key(erc._WRITE_KEY).address)
    for name in ("_w3", "_identity_contract", "_reputation_contract", "_reputation_write_contract"):
        monkeypatch.setattr(erc, name, None)
    return feedback, anchor


def _senders(chain):
    return [Account.recover_transaction(p[0]) for p in chain.sent()]


@pytest.mark.asyncio
async def test_c141_feedback_signed_only_by_designated_signer(pool, chain, wallets):
    """C141: the giveFeedback transaction a rating triggers comes from the address of chain_keys.reputation_feedback_signer and from no other wallet the app holds; silence: a rating of a dual-registered agent sends exactly one feedback transaction from that signer."""
    from app.chain_keys import reputation_feedback_signer, vc_anchor_signer
    feedback, anchor = wallets
    async with pool.acquire() as conn:
        rater = await factory.agent(conn)
        rated = await factory.agent(conn)
        await conn.execute("UPDATE agents SET erc8004_agent_id = $2 WHERE did = $1", rated, 987654321)
        key = await factory.key_for(conn, rater)
    app = lab.isolated_app("rate_agent")
    async with lab.client(app) as c:
        r = await c.post(RATE, json={"from_did": rater, "to_did": rated, "score": 4}, headers={"X-API-Key": key})
    assert r.status_code == 200, r.text[:300]
    assert r.json()["erc8004_tx"]
    senders = _senders(chain)
    assert senders == [reputation_feedback_signer()[1]]
    assert senders[0] == feedback.address
    assert anchor.address not in senders and vc_anchor_signer()[1] not in senders
