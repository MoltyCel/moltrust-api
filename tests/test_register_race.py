"""Registrations that arrive at the same moment keep the limits of the route, and
a stranger cannot use up the limit of a mail domain (ops FIX-REGISTER-RENNEN-1225).

The routes counted first and wrote later, in two steps that did not know of each
other: two calls in flight both read the count from before either of them. Every
extra agent carries FREE_REGISTRATION_CREDITS.

The routes run for real against the test database. The chain, the mail and the
caller's address are stand-ins. HOLD keeps every call between its checks and
its INSERT for a moment, so that calls sent together overlap on every run and
not only on a slow one.
"""
import asyncio
import base64
import secrets
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import app.main as m
from app import keyless_register
from app import subscriptions as subs

HOLD = 0.4
CAP_NET = m.EMAIL_PATH_MAX_DIDS_PER_IP_24H
CAP_DOMAIN = m.EMAIL_PATH_MAX_DIDS_PER_DOMAIN_24H


def _net():
    """A network no other test uses: a random IPv6 /64 of the documentation range."""
    return f"2001:db8:{secrets.randbelow(0xffff) + 1:x}:{secrets.randbelow(0xffff) + 1:x}::7"


def _name():
    return f"race-{uuid.uuid4().hex[:12]}"


@pytest.fixture
async def lab(async_client, ephemeral_signing_key, monkeypatch):
    mails = []

    async def anchor(platform, did, ts):
        return None, "not_anchored"

    async def registry(platform, did):
        return {}

    async def none(*a, **k):
        return None

    async def mail(to, *a, **k):
        mails.append(to)

    claim = m._slot_gate.claim

    async def held_claim(*a, **k):
        await asyncio.sleep(HOLD)
        return await claim(*a, **k)

    async def held_referrer(conn, did):
        await asyncio.sleep(HOLD)
        return True, False

    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setattr(m, "_get_client_ip", lambda r: r.headers.get("x-lab-ip") or _net())
    monkeypatch.setattr(m, "anchor_registration", anchor)
    monkeypatch.setattr(m, "erc8004_register_for_platform", registry)
    monkeypatch.setattr(m, "send_welcome_email", mail)
    monkeypatch.setattr(m._agent_profile, "enrich_in_background", none)
    # The keyed routes pass slot_gate.claim between the checks and the INSERT,
    # register-pop passes the check of a named referrer.
    monkeypatch.setattr(m._slot_gate, "claim", held_claim)
    monkeypatch.setattr(m._referral, "known_referrer", held_referrer)
    monkeypatch.setattr(m._referral, "record", none)
    monkeypatch.setattr(m._referral, "refresh_quietly", none)
    return Lab(async_client, mails)


class Lab:
    def __init__(self, client, mails):
        self.client, self.mails = client, mails

    async def key(self, address=None, confirmed=False):
        """What POST /auth/signup hands out; `confirmed` as after the link in the mail."""
        address = address or f"race{uuid.uuid4().hex[:10]}@gmail.com"
        r = await self.client.post("/auth/signup", json={"email": address})
        assert r.status_code == 200, r.text
        if confirmed:
            async with m.db_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO billing_email_confirmations "
                    "(payer_ref, email_norm, token_hash, confirmed_at) VALUES ($1, $2, $3, now())",
                    r.json()["payer_ref"], subs.normalize_email(address), uuid.uuid4().hex)
        return r.json()["api_key"]

    async def plain(self, key=None, net=None, name=None, **fields):
        return await self.client.post(
            "/identity/register", headers={"X-API-Key": key or await self.key(), "x-lab-ip": net or _net()},
            json={"display_name": name or _name(), "platform": "test", **fields})

    async def dual(self, key=None, net=None, name=None):
        return await self.client.post(
            "/identity/erc8004/register",
            headers={"X-API-Key": key or await self.key(), "x-lab-ip": net or _net()},
            json={"name": name or _name(), "platform": "test"})

    async def pop(self, proof, net=None, name=None):
        return await self.client.post(
            "/identity/register-pop", headers={"x-lab-ip": net or _net()},
            json={**proof, "display_name": name or _name(), "platform": "test",
                  "referrer_did": "did:moltrust:0123456789abcdef"})

    async def proof(self):
        private = Ed25519PrivateKey.generate()
        challenge = (await self.client.get("/identity/register-challenge")).json()["challenge"]
        return {
            "public_key": private.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex(),
            "challenge": challenge,
            "signature": base64.urlsafe_b64encode(private.sign(challenge.encode())).rstrip(b"=").decode(),
            "pow_nonce": keyless_register.solve_pow(keyless_register.pow_seed(challenge)),
        }

    async def ready(self, route, **fields):
        """The call, not yet sent: key or proof of work are made beforehand, so
        that they do not pull calls apart that are sent together."""
        if route == "pop":
            return self.pop(await self.proof(), **fields)
        fields.setdefault("key", await self.key())
        return getattr(self, route)(**fields)


async def _together(*calls):
    """The status codes of calls sent at the same moment, sorted."""
    return sorted(r.status_code for r in await asyncio.gather(*calls))


async def _agents(column, value):
    async with m.db_pool.acquire() as conn:
        return await conn.fetchval(f"SELECT count(*) FROM agents WHERE {column} = $1", value)


# ── the name ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("first, second", [
    ("plain", "plain"), ("dual", "dual"), ("pop", "pop"),
    ("plain", "dual"), ("plain", "pop"), ("dual", "pop"),
])
async def test_one_name_sent_twice_at_once_is_registered_once(lab, first, second):
    name = _name()
    codes = await _together(await lab.ready(first, name=name), await lab.ready(second, name=name))
    assert codes == [200, 409], codes
    assert await _agents("display_name", name) == 1


# ── the network ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("routes", [["plain"] * 5, ["dual"] * 5, ["plain", "dual"] * 2 + ["plain"]])
async def test_one_network_gets_its_limit_and_no_more_at_once(lab, routes):
    net = _net()
    codes = await _together(*[await lab.ready(r, net=net) for r in routes])
    assert codes == [200] * CAP_NET + [429] * (len(routes) - CAP_NET), codes
    assert await _agents("registration_ip", m._anonymize_ip(net)) == CAP_NET


# ── the mail domain ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("route", ["plain", "dual"])
async def test_one_confirmed_domain_gets_its_limit_and_no_more_at_once(lab, route):
    domain = f"race-{uuid.uuid4().hex[:12]}.example"
    codes = await _together(*[
        await lab.ready(route, key=await lab.key(f"a{i}@{domain}", confirmed=True)) for i in range(5)])
    assert codes == [200] * CAP_DOMAIN + [429] * (5 - CAP_DOMAIN), codes


@pytest.mark.parametrize("confirmed", [True, False])
async def test_a_stranger_cannot_use_up_the_limit_of_a_domain(lab, confirmed):
    """Anyone can name an address at the domain; nobody has to read mail there."""
    domain = f"race-{uuid.uuid4().hex[:12]}.example"
    for i in range(CAP_DOMAIN):
        assert (await lab.plain(key=await lab.key(f"stranger{i}@{domain}"))).status_code == 200
    r = await lab.plain(key=await lab.key(f"holder@{domain}", confirmed=confirmed))
    assert r.status_code == 200, r.text


async def test_a_confirmation_counts_for_its_own_account_only(lab):
    domain = f"race-{uuid.uuid4().hex[:12]}.example"
    await lab.key(f"holder@{domain}", confirmed=True)
    for _ in range(CAP_DOMAIN):
        stranger = await lab.key(f"holder@{domain}")
        assert (await lab.plain(key=stranger)).status_code == 200
    r = await lab.plain(key=await lab.key(f"holder@{domain}", confirmed=True))
    assert r.status_code == 200, r.text


# ── calls that share nothing ─────────────────────────────────────────────────

async def test_silence_calls_that_share_nothing_all_pass(lab):
    calls = [await lab.ready(r) for r in ("plain", "plain", "dual", "pop")]
    assert await _together(*calls) == [200] * 4


async def test_silence_a_refused_call_leaves_nothing_locked(lab):
    name, net = _name(), _net()
    assert (await lab.plain(name=name, net=net)).status_code == 200
    assert (await lab.plain(name=name, net=net)).status_code == 409
    assert (await asyncio.wait_for(lab.plain(net=net), 10)).status_code == 200
    assert (await asyncio.wait_for(lab.plain(net=net), 10)).status_code == 429


# ── the welcome mail ─────────────────────────────────────────────────────────

async def test_no_welcome_mail_to_an_address_nobody_confirmed(lab):
    r = await lab.plain(email="victim@race.example")
    await asyncio.sleep(0)
    assert r.status_code == 200, r.text
    assert lab.mails == []
    assert r.json()["welcome_email"]["status"] == "not_sent"
    assert r.json()["welcome_email"]["reason"] == "address_not_confirmed"
    assert "victim@race.example" not in r.text


async def test_a_confirmed_account_cannot_send_it_to_another_address(lab):
    own = f"own@race-{uuid.uuid4().hex[:12]}.example"
    r = await lab.plain(key=await lab.key(own, confirmed=True), email="victim@race.example")
    await asyncio.sleep(0)
    assert r.status_code == 200 and lab.mails == [], (r.text, lab.mails)


async def test_silence_the_confirmed_address_gets_its_welcome_mail(lab):
    own = f"own@race-{uuid.uuid4().hex[:12]}.example"
    r = await lab.plain(key=await lab.key(own, confirmed=True), email=own)
    await asyncio.sleep(0)
    assert r.status_code == 200, r.text
    assert lab.mails == [own]
    assert r.json()["welcome_email"] == {"status": "queued"}


async def test_silence_without_an_address_the_answer_says_nothing_about_mail(lab):
    r = await lab.plain()
    assert r.status_code == 200 and "welcome_email" not in r.json(), r.text
