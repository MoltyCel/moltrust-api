"""Attack tests for POST /identity/register, POST /identity/register-pop,
POST /identity/register-batch and POST /auth/signup-did (claims C094-C102).

Handlers alone, unchanged (tests/redteam/lab.py). The rate limit of
register-pop is a decorator, which the isolated handler does not carry; that
part runs against the full application with the limiter reset before and
after. The registration anchor is recorded instead of sent
(factory_b3.anchors).
"""
import time
import uuid

import pytest

from tests.redteam import factory, factory_b2, factory_b3, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture
from tests.redteam.factory_b3 import anchors, referrals_table  # noqa: F401  fixtures

REGISTER = "/identity/register"
POP = "/identity/register-pop"
BATCH = "/identity/register-batch"
SIGNUP_DID = "/auth/signup-did"


async def _register(body, key):
    app = lab.isolated_app("register_agent")
    async with lab.client(app) as c:
        return await c.post(REGISTER, json=body, headers={"X-API-Key": key})


async def _pop(body):
    app = lab.isolated_app("register_agent_pop")
    async with lab.client(app) as c:
        return await c.post(POP, json=body)


async def _agents_named(pool, display_name):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM agents WHERE display_name = $1", display_name)


async def _agents_with_key(pool, pub_hex):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT count(*) FROM agents WHERE public_key_hex = $1", pub_hex)


def _domain():
    return f"rt-{uuid.uuid4().hex[:10]}.invalid"


# ------------------------------------------------------------------ C094

@pytest.mark.asyncio
async def test_c094_email_domain_gate_on_credit_path(issuer_key, pool, anchors):
    """C094: a third DID in 24h from one non-public email domain (fresh key each time) is refused; silence: the two under the limit and a keyless PoP registration succeed."""
    import app.main as main
    domain = _domain()
    limit = main.EMAIL_PATH_MAX_DIDS_PER_DOMAIN_24H
    async with pool.acquire() as conn:
        keys = [await factory_b3.key_with_email(conn, f"rt{i}@{domain}") for i in range(limit + 1)]
    for key in keys[:limit]:
        ok = await _register({"display_name": factory_b3.name(), "platform": "lab"}, key)
        assert ok.status_code == 200, ok.text
        assert ok.json()["credits"]["balance"] == main.FREE_REGISTRATION_CREDITS
    over = factory_b3.name()
    r = await _register({"display_name": over, "platform": "lab"}, keys[limit])
    assert r.status_code == 429 and "domain" in r.json()["detail"]
    assert await _agents_named(pool, over) == 0
    sk, pub = factory_b3.keypair()
    pop = await _pop(factory_b3.Challenge().body(sk, pub, display_name=factory_b3.name()))
    assert pop.status_code == 200, pop.text


# ------------------------------------------------------------------ C095

async def _paid_account(conn, tier, linked):
    payer = f"rt-payer-{uuid.uuid4().hex[:10]}"
    await conn.execute(
        "INSERT INTO billing_subscriptions (stripe_subscription_id, stripe_customer_id, tier, active, payer_ref) "
        "VALUES ($1, $2, $3, true, $4)", f"sub_rt_{uuid.uuid4().hex[:10]}", "cus_rt", tier, payer)
    dids = []
    for _ in range(linked):
        did = await factory.agent(conn)
        await conn.execute("INSERT INTO agent_payer (did, payer_ref) VALUES ($1, $2)", did, payer)
        dids.append(did)
    key = await factory_b3.key_with_email(conn, f"rt@{_domain()}", payer_ref=payer)
    return payer, key, dids


@pytest.mark.asyncio
async def test_c095_paid_slot_quota_refuses_one_more(issuer_key, pool, anchors):
    """C095: a paid account at (or over) its slot quota cannot register one more agent, and nothing is written; silence: below quota registers, existing agents stay as they were."""
    async with pool.acquire() as conn:
        full_payer, full_key, _ = await _paid_account(conn, "slot", 1)
        over_payer, over_key, over_dids = await _paid_account(conn, "slot", 3)
        room_payer, room_key, _ = await _paid_account(conn, "base", 1)
    for payer, key in ((full_payer, full_key), (over_payer, over_key)):
        n = factory_b3.name()
        r = await _register({"display_name": n, "platform": "lab"}, key)
        assert r.status_code == 402
        assert await _agents_named(pool, n) == 0
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM agent_payer WHERE payer_ref = $1", over_payer) == 3
        assert await conn.fetchval(
            "SELECT count(*) FROM agents WHERE did = ANY($1::text[]) AND revoked_at IS NULL", over_dids) == 3
    ok = await _register({"display_name": factory_b3.name(), "platform": "lab"}, room_key)
    assert ok.status_code == 200, ok.text
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT payer_ref FROM agent_payer WHERE did = $1", ok.json()["did"]) == room_payer
    # Now 2 of 2: the next one is refused.
    assert (await _register({"display_name": factory_b3.name(), "platform": "lab"}, room_key)).status_code == 402


# ------------------------------------------------------------------ C096

@pytest.mark.asyncio
async def test_c096_refused_referrer_leaves_no_registration(issuer_key, pool, anchors, referrals_table):
    """C096: an unknown, a revoked, and (keyless) the registrant's own DID as referrer are refused with no agent row; silence: a valid referrer is accepted and named back."""
    async with pool.acquire() as conn:
        revoked = await factory.agent(conn, revoked=True)
        referrer = await factory.agent(conn)
    bad = [factory.new_did(), revoked]
    for ref in bad:
        async with pool.acquire() as conn:
            key = await factory_b3.key_with_email(conn, f"rt@{_domain()}")
        n = factory_b3.name()
        r = await _register({"display_name": n, "platform": "lab", "referrer_did": ref}, key)
        assert r.status_code == 400, r.text
        assert await _agents_named(pool, n) == 0
        sk, pub = factory_b3.keypair()
        r = await _pop(factory_b3.Challenge().body(sk, pub, display_name=n, referrer_did=ref))
        assert r.status_code == 400, r.text
        assert await _agents_with_key(pool, pub) == 0
    from app.did_derivation import derive_did
    sk, pub = factory_b3.keypair()
    r = await _pop(factory_b3.Challenge().body(sk, pub, display_name=factory_b3.name(),
                                               referrer_did=derive_did(pub)))
    assert r.status_code == 400
    assert await _agents_with_key(pool, pub) == 0

    async with pool.acquire() as conn:
        key = await factory_b3.key_with_email(conn, f"rt@{_domain()}")
    ok = await _register({"display_name": factory_b3.name(), "platform": "lab", "referrer_did": referrer}, key)
    assert ok.status_code == 200, ok.text
    assert ok.json()["referrer"]["did"] == referrer
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT referrer_did FROM agent_referrals WHERE did = $1",
                                   ok.json()["did"]) == referrer
    sk, pub = factory_b3.keypair()
    ok = await _pop(factory_b3.Challenge().body(sk, pub, display_name=factory_b3.name(), referrer_did=referrer))
    assert ok.status_code == 200, ok.text
    assert ok.json()["referrer"]["did"] == referrer


# ------------------------------------------------------------------ C097

@pytest.mark.asyncio
async def test_c097_batch_needs_admin_key(pool, anchors, monkeypatch):
    """C097: register-batch without a key, with an ordinary API key, and with a wrong admin key is refused and bridges nothing; silence: the admin key registers a batch."""
    adm = factory_b2.admin(monkeypatch)
    async with pool.acquire() as conn:
        did = await factory.agent(conn)
        key = await factory.key_for(conn, did)
    ext = f"did:web:rt-{uuid.uuid4().hex[:10]}.example"
    body = {"agents": [{"external_did": ext, "label": factory_b3.name()}], "external_system": "generic"}
    app = lab.isolated_app("register_batch")
    async with lab.client(app) as c:
        for headers in ({}, {"X-API-Key": key}, {"x-admin-key": key}, {"x-admin-key": adm + "x"}):
            r = await c.post(BATCH, json=body, headers=headers)
            assert r.status_code in (401, 403), (headers.keys(), r.status_code)
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM did_bridges WHERE external_did = $1", ext) == 0
        monkeypatch.setenv("ADMIN_KEY", "")
        assert (await c.post(BATCH, json=body, headers={"x-admin-key": ""})).status_code in (401, 403)
        monkeypatch.setenv("ADMIN_KEY", adm)
        ok = await c.post(BATCH, json=body, headers={"x-admin-key": adm})
    assert ok.status_code == 200, ok.text
    assert ok.json()["count"] == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM did_bridges WHERE external_did = $1", ext) == 1


# ------------------------------------------------------------------ C098

@pytest.mark.asyncio
async def test_c098_public_key_registers_once_and_held_identifier_not_handed_out(issuer_key, pool, anchors):
    """C098: a public key registered a second time (other name, fresh challenge) is refused, and an identifier another agent holds is not handed out; silence: a fresh key registers a new DID."""
    from app.did_derivation import derive_did
    sk, pub = factory_b3.keypair()
    first = await _pop(factory_b3.Challenge().body(sk, pub, display_name=factory_b3.name()))
    assert first.status_code == 200, first.text
    assert first.json()["did"] == derive_did(pub)
    again = await _pop(factory_b3.Challenge().body(sk, pub, display_name=factory_b3.name()))
    assert again.status_code == 409
    upper = await _pop(factory_b3.Challenge().body(sk, pub.upper(), display_name=factory_b3.name()))
    assert upper.status_code == 409
    assert await _agents_with_key(pool, pub) == 1

    # An existing agent already holds the identifier this key derives to.
    sk2, pub2 = factory_b3.keypair()
    held = derive_did(pub2)
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO agents (did, display_name, platform, agent_type) "
                           "VALUES ($1, 'rt-holder', 'lab', 'external')", held)
    r = await _pop(factory_b3.Challenge().body(sk2, pub2, display_name=factory_b3.name()))
    assert r.status_code == 409
    assert "did" not in r.json()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT display_name, public_key_hex FROM agents WHERE did = $1", held)
    assert row["display_name"] == "rt-holder" and row["public_key_hex"] is None


# ------------------------------------------------------------------ C099

@pytest.mark.asyncio
async def test_c099_keyless_did_has_zero_credits_and_metered_call_refused(issuer_key, pool, anchors):
    """C099: a keyless DID starts at balance 0 and a metered call at 0 is refused; silence: the DID and its signed VC are returned and a free-tier call works.

    The monthly floor of 30 that POST /auth/signup-did announces for the same
    DID is a separate allowance; it is taken as already spent this month, so
    the call meets the balance the registration left.
    """
    import app.main as main
    from app.credentials import verify_credential
    sk, pub = factory_b3.keypair()
    r = await _pop(factory_b3.Challenge().body(sk, pub, display_name=factory_b3.name()))
    assert r.status_code == 200, r.text
    body = r.json()
    did = body["did"]
    assert body["credits"]["balance"] == 0
    assert verify_credential(body["credential"])["valid"] is True
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did) == 0
        key = await factory_b3.key_with_email(conn, f"rt@{_domain()}", did=did)
        await conn.execute(
            "INSERT INTO free_tier_state (did, last_floor_month) VALUES ($1, date_trunc('month', current_date)::date) "
            "ON CONFLICT (did) DO UPDATE SET last_floor_month = EXCLUDED.last_floor_month", did)
        target = await factory.agent(conn)
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            metered = await c.post("/reputation/rate", json={"from_did": did, "to_did": target, "score": 5},
                                   headers={"X-API-Key": key})
            free = await c.get(f"/identity/verify/{target}", headers={"X-API-Key": key})
    finally:
        main.limiter.reset()
    assert metered.status_code == 402
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM ratings WHERE from_did = $1", did) == 0
        assert await conn.fetchval("SELECT balance FROM credit_balances WHERE did = $1", did) == 0
    assert free.status_code == 200, free.text


# ------------------------------------------------------------------ C100

@pytest.mark.asyncio
async def test_c100_pop_needs_signature_live_challenge_pow_and_hex_key(issuer_key, pool, anchors):
    """C100: a signature by another key, a signature over another challenge, an invented and an expired challenge, 17-bit and 0-bit PoW, and a base64 key are refused with no row; silence: a correct body registers."""
    import base64
    import app.keyless_register as kr
    sk, pub = factory_b3.keypair()
    intruder, _ = factory_b3.keypair()
    ch = factory_b3.Challenge()
    good = ch.body(sk, pub, display_name=factory_b3.name())

    attempts = [
        (ch.body(intruder, pub, display_name=factory_b3.name()), 401),
        (dict(good, signature=factory_b3.Challenge().body(sk, pub)["signature"]), 401),
    ]
    rand, exp, _tag = ch.challenge.split(".")
    invented = f"{uuid.uuid4().hex}.{exp}.{'0' * 64}"
    attempts.append((dict(good, challenge=invented, signature=factory_b3.b64url(sk.sign(invented.encode())),
                          pow_nonce=kr.solve_pow(kr.pow_seed(invented))), 400))
    stale = factory_b3.Challenge(now=int(time.time()) - kr.CHALLENGE_TTL_SECONDS - 5)
    attempts.append((stale.body(sk, pub, display_name=factory_b3.name()), 400))
    seed = kr.pow_seed(ch.challenge)
    attempts.append((dict(good, pow_nonce=factory_b3.weak_pow_nonce(seed, kr.POW_DIFFICULTY_BITS - 1)), 400))
    attempts.append((dict(good, pow_nonce=factory_b3.weak_pow_nonce(seed, 0)), 400))
    attempts.append((dict(good, public_key=base64.b64encode(bytes.fromhex(pub)).decode()), 422))
    for body, code in attempts:
        r = await _pop(body)
        assert r.status_code == code, (code, r.text)
    assert kr.POW_DIFFICULTY_BITS == 18
    assert await _agents_with_key(pool, pub) == 0

    ok = await _pop(good)
    assert ok.status_code == 200, ok.text
    assert ok.json()["public_key"] == pub
    assert await _agents_with_key(pool, pub) == 1


# ------------------------------------------------------------------ C101

@pytest.mark.asyncio
async def test_c101_signup_did_binds_key_only_with_own_keypair_proof(issuer_key, pool, anchors):
    """C101: a key for someone else's DID (its public key, a proof from another key) is refused and none is bound; silence: the DID's own keypair proof gets a key bound to it."""
    victim_sk, victim_pub = factory_b3.keypair()
    reg = await _pop(factory_b3.Challenge().body(victim_sk, victim_pub, display_name=factory_b3.name()))
    assert reg.status_code == 200, reg.text
    victim = reg.json()["did"]
    intruder_sk, _ = factory_b3.keypair()
    ch = factory_b3.Challenge()
    forged = ch.body(intruder_sk, victim_pub)
    app = lab.isolated_app("signup_by_signature")
    async with lab.client(app) as c:
        r = await c.post(SIGNUP_DID, json=forged)
        assert r.status_code in (400, 401, 403)
        assert "api_key" not in r.json()
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM api_keys WHERE owner_did = $1", victim) == 0
        ok = await c.post(SIGNUP_DID, json=ch.body(victim_sk, victim_pub))
    assert ok.status_code == 200, ok.text
    assert ok.json()["did"] == victim
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT owner_did FROM api_keys WHERE key = $1", ok.json()["api_key"]) == victim


# ------------------------------------------------------------------ C102

@pytest.mark.asyncio
async def test_c102_register_pop_rate_limited_per_ip_on_full_app(issuer_key, pool, anchors):
    """C102: the 31st register-pop from one IP within the hour meets 429 on the full app; silence: the first 30 are processed and another IP is still served."""
    import app.main as main
    ip, other_ip = factory_b3.doc_ip(), factory_b3.doc_ip()
    ch = factory_b3.Challenge()
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            codes = []
            for _ in range(31):
                sk, pub = factory_b3.keypair()
                r = await c.post(POP, json=ch.body(sk, pub, display_name=factory_b3.name()),
                                 headers={"X-Real-IP": ip})
                codes.append(r.status_code)
            sk, pub = factory_b3.keypair()
            elsewhere = await c.post(POP, json=ch.body(sk, pub, display_name=factory_b3.name()),
                                     headers={"X-Real-IP": other_ip})
    finally:
        main.limiter.reset()
    assert codes[:30] == [200] * 30, codes
    assert codes[30] == 429
    assert elsewhere.status_code == 200
