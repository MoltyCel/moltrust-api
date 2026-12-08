"""Attack tests for POST /identity/register, POST /identity/register-usage and
the helpers behind them (claims C133, C148, C150, C151, C163, C164, C166, C167).

Handlers alone, unchanged (tests/redteam/lab.py), except the per-IP rate
limit of C150, which is a decorator and runs on the full application with the
limiter reset before and after. The chain is the in-process stub; the anchor
signer is a key made for the test.
"""
import hashlib
import types
import uuid

import pytest

from tests.redteam import factory, factory_b4 as f4, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture

REGISTER = "/identity/register"
USAGE = "/identity/register-usage"


@pytest.fixture
def anchor_key(monkeypatch):
    from eth_account import Account
    acct = Account.create()
    monkeypatch.setenv("BASE_WRITE_KEY", acct.key.hex())
    return acct


@pytest.fixture(autouse=True)
def _fresh_rate_state(monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, "_reg_tracker", {})
    monkeypatch.setattr(main, "_reg_violations", {})


@pytest.fixture
async def referrals_table(pool):
    """agent_referrals as migrations/2026-10-16_agent_referrals.sql creates it.

    The CI schema (ci_init_db.sh) does not apply that migration, so every
    registration that names a referrer ends in UndefinedTableError there.
    Created for this test and dropped again if this fixture created it.
    """
    async with pool.acquire() as conn:
        existed = await conn.fetchval("SELECT to_regclass('public.agent_referrals') IS NOT NULL")
        if not existed:
            await conn.execute(f4.REFERRALS_DDL)
    try:
        yield
    finally:
        if not existed:
            async with pool.acquire() as conn:
                await conn.execute("DROP TABLE IF EXISTS agent_referrals")


async def _register(key, **body):
    app = lab.isolated_app("register_agent")
    async with lab.client(app) as c:
        return await c.post(REGISTER, json=f4.reg_body(**body), headers={"X-API-Key": key})


@pytest.mark.asyncio
async def test_c133_linked_key_not_relinked_to_second_did(pool, issuer_key, anchor_key):
    """C133: a second registration with a key already linked leaves the key on the first DID, and the link helper does not move it; silence: a fresh key is linked to the DID it registered."""
    from app.credits import link_api_key_to_did
    async with pool.acquire() as conn:
        key = await f4.unbound_key(conn)
    first = await _register(key)
    assert first.status_code == 200, first.text[:300]
    d1 = first.json()["did"]
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT owner_did FROM api_keys WHERE key = $1", key) == d1
    second = await _register(key)
    assert second.status_code == 200
    d2 = second.json()["did"]
    assert d2 != d1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT owner_did FROM api_keys WHERE key = $1", key) == d1
        other = await factory.agent(conn)
        await link_api_key_to_did(conn, key, other)
        assert await conn.fetchval("SELECT owner_did FROM api_keys WHERE key = $1", key) == d1


@pytest.mark.asyncio
async def test_c148_referral_rule_and_one_credential_a_day(pool, issuer_key, anchor_key, referrals_table):
    """C148: a self-referral, a mutual pair, an unregistered and a revoked referred DID are not counted, an unknown or revoked referrer is refused, and a referrer named by two registrations in one day gets one ReferralCredential; silence: an independent referred DID is counted and the referrer gets its credential."""
    from app import referral as R
    assert R.counts([{"did": "x", "self": True}]) == {"brought": 0, "activated": 0}
    async with pool.acquire() as conn:
        ref = await factory.agent(conn)
        mutual = await factory.agent(conn)
        revoked = await factory.agent(conn, revoked=True)
        await conn.execute("INSERT INTO agent_referrals (did, referrer_did) VALUES ($1, $2), ($2, $1)", mutual, ref)
        await conn.execute("INSERT INTO agent_referrals (did, referrer_did) VALUES ($1, $2)", revoked, ref)
        await conn.execute("INSERT INTO agent_referrals (did, referrer_did) VALUES ($1, $2)", factory.new_did(), ref)
        assert await R.counts_for(conn, ref) == {"brought": 0, "activated": 0}
        dead_ref = await factory.agent(conn, revoked=True)
        keys = [await f4.unbound_key(conn) for _ in range(4)]

    assert (await _register(keys[0], referrer_did=factory.new_did())).status_code == 400
    assert (await _register(keys[0], referrer_did=dead_ref)).status_code == 400

    r1 = await _register(keys[1], referrer_did=ref)
    assert r1.status_code == 200, r1.text[:300]
    r2 = await _register(keys[2], referrer_did=ref)
    assert r2.status_code == 200
    async with pool.acquire() as conn:
        assert await R.counts_for(conn, ref) == {"brought": 2, "activated": 0}
        creds = await conn.fetch("SELECT raw_vc FROM credentials WHERE subject_did = $1 AND credential_type = $2",
                                 ref, R.CREDENTIAL_TYPE)
    assert len(creds) == 1
    assert R.figures_of(creds[0]["raw_vc"])["brought"] == 1


@pytest.mark.asyncio
async def test_c150_spoofed_forwarded_for_does_not_escape_ip_limit(pool, monkeypatch):
    """C150: a direct caller rotating X-Forwarded-For and X-Real-IP meets 429 on GET /x402/verify after 30 calls, and registers one DID on POST /identity/register-usage; silence: requests forwarded by a trusted proxy are keyed and limited by the client IP it names."""
    import app.main as main
    monkeypatch.setenv("MOLTRUST_TRUSTED_PROXIES", "10.0.0.0/8")
    did = factory.new_did()
    main.limiter.reset()
    try:
        async with f4.peer_client(main.app, "198.51.100.7") as c:
            codes = [(await c.get("/x402/verify", params={"did": did},
                                  headers={"X-Forwarded-For": f"203.0.113.{i}", "X-Real-IP": f"192.0.2.{i}"})).status_code
                     for i in range(32)]
        assert 429 not in codes[:30] and 429 in codes[30:], codes
        main.limiter.reset()
        async with f4.peer_client(main.app, "10.0.0.5") as c:
            a = [(await c.get("/x402/verify", params={"did": did}, headers={"X-Real-IP": "203.0.113.50"})).status_code
                 for _ in range(31)]
            b = (await c.get("/x402/verify", params={"did": did}, headers={"X-Real-IP": "203.0.113.51"})).status_code
        assert a[-1] == 429 and b != 429
    finally:
        main.limiter.reset()

    app = lab.isolated_app("register_on_use")
    ua = {"User-Agent": f"rt-ua-{uuid.uuid4().hex}"}
    async with f4.peer_client(app, "198.51.100.8") as c:
        first = await c.post(USAGE, json={}, headers={**ua, "X-Forwarded-For": "203.0.113.60"})
        again = await c.post(USAGE, json={}, headers={**ua, "X-Forwarded-For": "203.0.113.61"})
    assert first.status_code == 200 and again.status_code == 409
    assert again.json()["did"] == first.json()["did"]
    async with f4.peer_client(app, "10.0.0.6") as c:
        x = await c.post(USAGE, json={}, headers={**ua, "X-Forwarded-For": "203.0.113.70"})
        y = await c.post(USAGE, json={}, headers={**ua, "X-Forwarded-For": "203.0.113.71"})
    assert x.status_code == 200 and y.status_code == 200 and x.json()["did"] != y.json()["did"]


@pytest.mark.asyncio
async def test_c151_daily_anchor_budget_caps_all_anchoring(pool, chain, issuer_key, anchor_key, monkeypatch):
    """C151: with the daily budget two slots above today's count, two anchors (one from POST /identity/register, one from the helper) are sent and every further anchor, from the route or the helper, sends nothing; silence: the calls below the budget are anchored."""
    import app.main as main
    async with pool.acquire() as conn:
        used = await conn.fetchval("SELECT count FROM anchor_budget WHERE day = CURRENT_DATE") or 0
        keys = [await f4.unbound_key(conn) for _ in range(2)]
    monkeypatch.setattr(main, "ANCHOR_DAILY_BUDGET", used + 2)
    r = (await _register(keys[0])).json()
    assert r["base_anchor"]["tx_hash"] and r["base_anchor"]["status"] == "anchored"
    assert await main.anchor_to_base(factory.new_did(), "2026-12-08T00:00:00") is not None
    assert len(chain.sent()) == 2
    over = (await _register(keys[1])).json()
    assert over["base_anchor"]["tx_hash"] is None and over["base_anchor"]["status"] != "anchored"
    for _ in range(3):
        assert await main.anchor_to_base(factory.new_did(), "2026-12-08T00:00:00") is None
    assert len(chain.sent()) == 2


def test_c163_escalating_cooldown_for_key_at_ceiling(monkeypatch):
    """C163: a key that keeps hitting its hourly ceiling is blocked for 2, then 4, then 8 minutes, and a call inside a cooldown is refused; silence: a key below the ceiling is never cooled down."""
    import app.main as main
    from fastapi import HTTPException
    clock = types.SimpleNamespace(now=1_800_000_000.0)
    monkeypatch.setattr(main, "time", types.SimpleNamespace(time=lambda: clock.now))
    key = f"rt-{uuid.uuid4().hex}"

    def call():
        try:
            main.check_registration_rate(key)
            return 200
        except HTTPException as e:
            return e.status_code

    assert [call(), call()] == [200, 200]
    for minutes in (2, 4, 8):
        assert call() == 429
        clock.now += minutes * 60 - 5
        assert call() == 429
        clock.now += 6
    calm = f"rt-{uuid.uuid4().hex}"
    main.check_registration_rate(calm)
    clock.now += 4000
    main.check_registration_rate(calm)
    assert main._reg_violations.get(hashlib.sha256(calm.encode()).hexdigest(), (0, 0.0))[0] == 0


@pytest.mark.asyncio
async def test_c163_route_refuses_key_in_cooldown(pool, issuer_key, anchor_key):
    """C163: on POST /identity/register the third call of a key in the hour is 429 and the next one is refused by the cooldown; silence: the first two are registered."""
    async with pool.acquire() as conn:
        key = await f4.unbound_key(conn)
    codes = [(await _register(key)).status_code for _ in range(2)]
    assert codes == [200, 200]
    assert (await _register(key)).status_code == 429
    blocked = await _register(key)
    assert blocked.status_code == 429 and "backoff" in blocked.json()["detail"]


@pytest.mark.asyncio
async def test_c164_no_onchain_claim_without_tx_hash(pool, chain, issuer_key, anchor_key, monkeypatch):
    """C164: a registration whose anchor submission fails carries no tx hash, no anchored status, no stored base_tx_hash and no ON-CHAIN badge in the welcome mail; silence: a submitted anchor shows its hash and the badge."""
    import sys
    import app.main as main
    monkeypatch.setattr(main, "ANCHOR_DAILY_BUDGET", 10 ** 9)
    async with pool.acquire() as conn:
        k1, k2 = await f4.unbound_key(conn), await f4.unbound_key(conn)
    chain.fail = True
    bad = (await _register(k1)).json()
    chain.fail = False
    assert bad["base_anchor"]["tx_hash"] is None
    assert bad["base_anchor"]["status"] != "anchored" and bad["base_anchor"]["explorer"] is None
    good = (await _register(k2)).json()
    assert good["base_anchor"]["tx_hash"] and good["base_anchor"]["status"] == "anchored"
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT base_tx_hash FROM agents WHERE did = $1", bad["did"]) is None
        assert await conn.fetchval("SELECT base_tx_hash FROM agents WHERE did = $1", good["did"]) == good["base_anchor"]["tx_hash"]

    smtp = f4.FakeSmtp()
    monkeypatch.setitem(sys.modules, "aiosmtplib", smtp)
    await main.send_welcome_email("rt@lab.invalid", bad["did"], "rt", None)
    await main.send_welcome_email("rt@lab.invalid", good["did"], "rt", good["base_anchor"]["tx_hash"])

    def html(msg):
        return next(p.get_payload(decode=True).decode() for p in msg.walk() if p.get_content_type() == "text/html")

    assert len(smtp.sent) == 2
    assert "ON-CHAIN" not in html(smtp.sent[0])
    assert "ON-CHAIN" in html(smtp.sent[1])


async def _usage(app, headers):
    async with f4.peer_client(app, "10.0.0.9") as c:
        return await c.post(USAGE, json={}, headers=headers)


@pytest.mark.asyncio
async def test_c166_usage_fingerprint_stored_only_as_hash(pool, monkeypatch):
    """C166: after POST /identity/register-usage the fingerprint row holds a 64-hex hash and no column of it or of the agent row holds the client address or the User-Agent; silence: the stored value is the hash of address and header."""
    from app import usage_register as U
    monkeypatch.setenv("MOLTRUST_TRUSTED_PROXIES", "10.0.0.0/8")
    ip, ua = "203.0.113.177", f"rt-ua-{uuid.uuid4().hex}"
    r = await _usage(lab.isolated_app("register_on_use"), {"X-Real-IP": ip, "User-Agent": ua})
    assert r.status_code == 200
    did = r.json()["did"]
    async with pool.acquire() as conn:
        row = dict(await conn.fetchrow("SELECT * FROM usage_registrations WHERE did = $1", did))
        agent = dict(await conn.fetchrow("SELECT * FROM agents WHERE did = $1", did))
    assert row["fingerprint"] == U.fingerprint(ip, ua)
    assert len(row["fingerprint"]) == 64 and int(row["fingerprint"], 16) >= 0
    blob = " ".join(str(v) for v in list(row.values()) + list(agent.values()))
    assert ip not in blob and ua not in blob


@pytest.mark.asyncio
async def test_c167_usage_registration_no_anchor_no_credential(pool, chain, monkeypatch):
    """C167: POST /identity/register-usage sends no chain transaction and stores no credential for the new DID; silence: the route returns a DID and a key."""
    r = await _usage(lab.isolated_app("register_on_use"),
                     {"X-Real-IP": "203.0.113.188", "User-Agent": f"rt-ua-{uuid.uuid4().hex}"})
    assert r.status_code == 200
    b = r.json()
    assert b["did"].startswith("did:moltrust:") and b["api_key"].startswith("mt_")
    assert chain.sent() == []
    assert not any(m == "eth_sendRawTransaction" for m, _ in chain.calls)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM credentials WHERE subject_did = $1", b["did"]) == 0
        assert await conn.fetchval("SELECT base_tx_hash FROM agents WHERE did = $1", b["did"]) is None
    assert "credential" not in b and not (b.get("base_anchor") or {}).get("tx_hash")
