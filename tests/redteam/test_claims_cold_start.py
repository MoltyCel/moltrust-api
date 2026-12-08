"""Attack tests for the cold-start score, app/cold_start.py (claim C132),
reached through GET /skill/trust-score/{did} and GET /trust/gate/{did}.

Handlers alone, unchanged (tests/redteam/lab.py). The public-data fetchers
(Blockscout, the ERC-8004 outreach lookup) are replaced per test; the scoring
and the cache run for real.
"""
import pytest

from app import cold_start as CS
from tests.redteam import factory, lab

WALLET = "0x" + "c3" * 20


async def _get(path, **params):
    app = lab.isolated_app("get_trust_score", "trust_gate")
    async with lab.client(app) as c:
        return (await c.get(path, params=params)).json()


@pytest.mark.asyncio
async def test_c132_no_public_data_is_null_and_strong_data_capped(pool, monkeypatch):
    """C132: a DID without endorsers and without any public signal gets cold_start_score null (and the gate denies it even with allow_cold_start), the strongest possible signals never give more than 60; silence: a DID with some public signals gets a cold-start score between 0 and 60."""
    assert CS.calculate_cold_start_score(None, None, False) == (None, "no_public_data", "none")
    huge = {"tx_count": 10 ** 9, "age_days": 10 ** 9, "usdc_volume": 10 ** 12}
    gh = {"public_repos": 10 ** 6, "account_age_days": 10 ** 6, "recent_commits": 10 ** 6}
    s, basis, _ = CS.calculate_cold_start_score(huge, gh, True)
    assert s is not None and 0 < s <= CS.COLD_START_CAP == 60.0

    async with pool.acquire() as conn:
        bare = await factory.agent(conn)
        strong = await factory.agent(conn, wallet=WALLET)
        some = await factory.agent(conn, wallet="0x" + "c4" * 20)
    r = await _get(f"/skill/trust-score/{bare}")
    assert r["endorser_count"] == 0 and r["cold_start_score"] is None
    assert r["cold_start_basis"] == "no_public_data"
    g = await _get(f"/trust/gate/{bare}", allow_cold_start="true", min_score=0)
    assert (g["decision"], g["reason"]) == ("DENY", "score_withheld")

    monkeypatch.setattr(CS, "fetch_blockscout_wallet", lambda w: huge)

    async def match(wallet, conn):
        return True
    monkeypatch.setattr(CS, "check_erc8004_match", match)
    r = await _get(f"/skill/trust-score/{strong}")
    assert r["cold_start_score"] is not None and 0 < r["cold_start_score"] <= 60.0

    monkeypatch.setattr(CS, "fetch_blockscout_wallet", lambda w: {"tx_count": 12, "age_days": 40, "usdc_volume": 0})

    async def nomatch(wallet, conn):
        return False
    monkeypatch.setattr(CS, "check_erc8004_match", nomatch)
    r = await _get(f"/skill/trust-score/{some}")
    assert 0 <= r["cold_start_score"] <= 60.0 and r["cold_start_basis"] == "onchain"
