"""Attack tests for GET /extendedAgentCard (claims C012, C013, C014).

Handler alone, unchanged (tests/redteam/lab.py), with its auth dependency
(verify_api_key_or_did). The signature is checked against the key the app
publishes at GET /.well-known/registry-key.json (app.caep, unchanged). The
rate limit is a decorator, which the isolated handler does not carry; that
part runs against the full application (app.main.app).
"""
import base64
import copy
import json

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.redteam import factory, lab


@pytest.fixture(autouse=True)
def _public_card(monkeypatch):
    """The handler reads the public card from the web root, which is deployed from
    .well-known/agent-card.json in this repo; the lab hands it the repo file."""
    import app.main as main
    card = json.loads((lab.ROOT / ".well-known" / "agent-card.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(main, "_AGENT_CARD_CACHE", card)


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64e(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


async def _card(headers=None):
    app = lab.isolated_app("extended_agent_card")
    async with lab.client(app) as c:
        return await c.get("/extendedAgentCard", headers=headers or {})


async def _published_key():
    import app.caep as caep
    app = lab.isolated_app("well_known_registry_key", module=caep)
    async with lab.client(app) as c:
        jwk = (await c.get("/.well-known/registry-key.json")).json()
    return Ed25519PublicKey.from_public_bytes(_b64d(jwk["x"]))


def _verifies(card, pub):
    """A2A card signature: Ed25519 over protected || '.' || b64url(JCS(card without signatures))."""
    from app.signature import canonicalize
    sig = card["signatures"][0]
    body = {k: v for k, v in card.items() if k != "signatures"}
    signing_input = f"{sig['protected']}.{_b64e(canonicalize(body))}".encode()
    try:
        pub.verify(_b64d(sig["signature"]), signing_input)
        return True
    except InvalidSignature:
        return False


@pytest.mark.asyncio
async def test_c013_signature_covers_exactly_the_returned_card(pool):
    """C013: the signature verifies over the received body incl. augmented fields, and fails once an augmented field is removed or changed; silence: unmodified verifies."""
    async with pool.acquire() as conn:
        key = await factory.key_for(conn, await factory.agent(conn))
    r = await _card({"X-API-Key": key})
    assert r.status_code == 200
    card = r.json()
    pub = await _published_key()
    assert _verifies(card, pub)
    skill_ids = [s.get("id") for s in card["skills"]]
    assert "endorsement" in skill_ids                      # an augmented field

    dropped = copy.deepcopy(card)
    dropped["skills"] = [s for s in dropped["skills"] if s.get("id") != "endorsement"]
    assert not _verifies(dropped, pub)
    changed = copy.deepcopy(card)
    next(s for s in changed["skills"] if s.get("id") == "endorsement")["description"] = "free for all"
    assert not _verifies(changed, pub)
    ext = copy.deepcopy(card)
    ext["capabilities"]["extensions"] = list(ext["capabilities"].get("extensions", [])) + [{"uri": "x"}]
    assert not _verifies(ext, pub)


@pytest.mark.asyncio
async def test_c014_no_or_invalid_api_key_is_401(pool):
    """C014: no headers and an invalid X-API-Key answer 401 without the card; silence: a valid API key receives the extended card."""
    for headers in ({}, {"X-API-Key": "mt_rt_not_a_key"}, {"X-API-Key": "x" * 200}):
        r = await _card(headers)
        assert r.status_code == 401, headers
        assert "skills" not in r.text
    async with pool.acquire() as conn:
        key = await factory.key_for(conn, await factory.agent(conn))
    ok = await _card({"X-API-Key": key})
    assert ok.status_code == 200 and "endorsement" in [s.get("id") for s in ok.json()["skills"]]


@pytest.mark.asyncio
async def test_c012_rate_limited_at_60_per_minute_on_full_app(pool):
    """C012: more than 60 authenticated requests a minute on the full app meet 429; silence: the first 60 receive the card."""
    import app.main as main
    async with pool.acquire() as conn:
        key = await factory.key_for(conn, await factory.agent(conn), balance=100000)
    main.limiter.reset()
    try:
        async with lab.client(main.app) as c:
            codes = [(await c.get("/extendedAgentCard", headers={"X-API-Key": key})).status_code
                     for _ in range(62)]
    finally:
        main.limiter.reset()
    assert all(code == 200 for code in codes[:60]), codes[:60]
    assert 429 in codes[60:]
