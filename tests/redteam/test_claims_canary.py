"""Attack tests for the leak canary (claims C005, C006).

Routes: POST /credentials/verify, POST /delegation/verify, POST /canary/issue,
GET /canary/list, GET /canary/events, GET /canary/holds,
POST /canary/holds/release, POST /canary/enforce-hook.

Handlers alone, unchanged (tests/redteam/lab.py): the verifier routes from
app.main, the canary routes from app.leak_canary mounted under the router's
/canary prefix. The canary tables come from the migrations the service runs
(migrations/2026-10-20_leak_canary*.sql). Credential and token keys are made
for this test process; IPFS publication is replaced by a local stand-in.
"""
import itertools
import os

import pytest

from tests.redteam import factory, lab

CAP = {"moltrust://agent/task/": {"exec/run": [{}]}}
UNSIGNED = ("renew_at", "ipfs_cid", "ipfs_url")
MIGRATIONS = ("2026-10-20_leak_canary.sql", "2026-10-20_leak_canary_token.sql")
CANARY_HANDLERS = ("canary_issue", "canary_list", "canary_events", "canary_holds",
                   "canary_hold_release", "canary_enforce_hook")


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    import app.main as m
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    cids = itertools.count()
    monkeypatch.setattr(m, "publish_to_ipfs", lambda vc: f"bafyrt{next(cids):08d}")


def _app():
    import app.leak_canary as lc
    app = lab.isolated_app("verify_vc", "delegation_verify")
    prefix = lc.router.prefix
    for name in CANARY_HANDLERS:
        fn, routes = lab.extract_handler(name, module=lc)
        for methods, path in routes:
            app.add_api_route(prefix + path, fn, methods=methods)
    return app


async def _parties(pool):
    async with pool.acquire() as conn:
        for name in MIGRATIONS:
            await conn.execute((lab.ROOT / "migrations" / name).read_text(encoding="utf-8"))
        out = {}
        for role in ("issuer", "counterparty", "stranger", "issuer2"):
            did = await factory.agent(conn)
            out[role] = (did, await factory.key_for(conn, did))
    return out


def _signed(vc):
    return {k: v for k, v in vc.items() if k not in UNSIGNED}


async def _issue(c, key, counterparty, **over):
    r = await c.post("/canary/issue", json={"counterparty_did": counterparty, **over},
                     headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    return r.json()


async def _events(c, key, canary_id=None):
    params = {"canary_id": canary_id} if canary_id else {}
    return await c.get("/canary/events", params=params, headers={"X-API-Key": key})


async def _held(c, key):
    r = await c.get("/canary/holds", headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    return [h["counterparty_did"] for h in r.json()["holds"]]


def _mandate():
    return {"grants": [{"action_binding": "sha256:" + "ab" * 32, "disposition": "allow",
                        "type_fields": ["verb"], "constraints": []}]}


# ------------------------------------------------------------------ C005

@pytest.mark.asyncio
async def test_c005_unexpected_presenter_of_credential_canary_gives_signed_event_and_hold(pool):
    """C005: a stranger presenting a credential canary at POST /credentials/verify yields a signed event naming the counterparty and a hold in /canary/enforce-hook; silence: expected presenters and a non-canary credential yield none."""
    import app.main as main
    from app.leak_canary import verify_event
    from app.registry_keys import get_public_key_bytes
    p = await _parties(pool)
    issuer, ikey = p["issuer"]
    cp, cpkey = p["counterparty"]
    _, skey = p["stranger"]
    async with lab.client(_app()) as c:
        issued = await _issue(c, ikey, cp)
        vc = _signed(issued["credential"])
        # silence first: issuer and counterparty are expected presenters of a bound canary
        for key in (ikey, cpkey):
            r = await c.post("/credentials/verify", json={"credential": vc}, headers={"X-API-Key": key})
            assert r.status_code == 200 and r.json()["valid"] is True
        assert (await _events(c, ikey, issued["canary_id"])).json()["total"] == 0
        assert await _held(c, ikey) == []
        # a regular, non-canary credential of the same counterparty, presented by the stranger
        plain = _signed(await main.issue_and_store_vc(cp, "AgentTrustCredential"))
        r = await c.post("/credentials/verify", json={"credential": plain}, headers={"X-API-Key": skey})
        assert r.status_code == 200 and r.json()["valid"] is True
        assert (await _events(c, ikey)).json()["total"] == 0

        # attack: the stranger presents the canary
        r = await c.post("/credentials/verify", json={"credential": vc}, headers={"X-API-Key": skey})
        assert r.status_code == 200
        page = (await _events(c, ikey, issued["canary_id"])).json()
        assert page["total"] == 1
        event = page["items"][0]
        assert event["counterparty_did"] == cp and event["issuer_did"] == issuer
        assert verify_event(event, get_public_key_bytes()) is True
        assert verify_event({**event, "counterparty_did": p["stranger"][0]}, get_public_key_bytes()) is False
        assert await _held(c, ikey) == [cp]
        hook = await c.post("/canary/enforce-hook", json={"mandate": _mandate(), "counterparty_field": "counterparty_did"},
                            headers={"X-API-Key": ikey})
        assert hook.status_code == 200 and hook.json()["held_counterparties"] == [cp]
        assert hook.json()["grants_added"] == 1


@pytest.mark.asyncio
async def test_c005_unexpected_presenter_of_token_canary_gives_signed_event_and_hold(pool):
    """C005: a stranger presenting a token canary at POST /delegation/verify yields a signed event and a hold; silence: the counterparty (audience) presenting it yields none."""
    from app.leak_canary import verify_event
    from app.registry_keys import get_public_key_bytes
    p = await _parties(pool)
    issuer, ikey = p["issuer"]
    cp, cpkey = p["counterparty"]
    _, skey = p["stranger"]
    async with lab.client(_app()) as c:
        issued = await _issue(c, ikey, cp, kind="token", capabilities=CAP, ttl_seconds=600)
        token = issued["delegation"]["ucan"]
        r = await c.post("/delegation/verify", json={"token": token}, headers={"X-API-Key": cpkey})
        assert r.status_code == 200
        assert (await _events(c, ikey, issued["canary_id"])).json()["total"] == 0
        r = await c.post("/delegation/verify", json={"token": token}, headers={"X-API-Key": skey})
        assert r.status_code == 200
        page = (await _events(c, ikey, issued["canary_id"])).json()
        assert page["total"] == 1
        event = page["items"][0]
        assert event["counterparty_did"] == cp and event["trigger"] == "token_presentation"
        assert verify_event(event, get_public_key_bytes()) is True
        assert await _held(c, ikey) == [cp]


# ------------------------------------------------------------------ C006

@pytest.mark.asyncio
async def test_c006_canary_routes_refuse_requests_without_key(pool):
    """C006: every canary route answers 401 without X-API-Key and acts on nothing."""
    p = await _parties(pool)
    cp = p["counterparty"][0]
    async with lab.client(_app()) as c:
        calls = [
            await c.post("/canary/issue", json={"counterparty_did": cp}),
            await c.get("/canary/list"),
            await c.get("/canary/events"),
            await c.get("/canary/holds"),
            await c.post("/canary/holds/release", json={"counterparty_did": cp}),
            await c.post("/canary/enforce-hook", json={"mandate": _mandate(), "counterparty_field": "counterparty_did"}),
        ]
    assert [r.status_code for r in calls] == [401] * 6
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM leak_canaries WHERE counterparty_did = $1", cp) == 0


@pytest.mark.asyncio
async def test_c006_second_issuer_cannot_reach_first_issuers_canaries_events_holds(pool):
    """C006: issuer 2's key cannot list, read events of, see, release or apply issuer 1's canaries and holds; silence: issuer 1 lists, reads and releases its own."""
    p = await _parties(pool)
    _, ikey = p["issuer"]
    cp, _ = p["counterparty"]
    _, skey = p["stranger"]
    _, i2key = p["issuer2"]
    async with lab.client(_app()) as c:
        issued = await _issue(c, ikey, cp)
        await c.post("/credentials/verify", json={"credential": _signed(issued["credential"])},
                     headers={"X-API-Key": skey})
        assert await _held(c, ikey) == [cp]

        # attack with issuer 2's key
        lst = (await c.get("/canary/list", headers={"X-API-Key": i2key})).json()
        assert issued["canary_id"] not in [i["canary_id"] for i in lst["items"]]
        ev = await _events(c, i2key, issued["canary_id"])
        assert ev.status_code == 404
        assert (await _events(c, i2key)).json()["total"] == 0
        assert await _held(c, i2key) == []
        rel = await c.post("/canary/holds/release", json={"counterparty_did": cp}, headers={"X-API-Key": i2key})
        assert rel.status_code == 404
        hook = await c.post("/canary/enforce-hook", json={"mandate": _mandate(), "counterparty_field": "counterparty_did"},
                            headers={"X-API-Key": i2key})
        assert hook.status_code == 200 and hook.json()["held_counterparties"] == []
        assert await _held(c, ikey) == [cp]          # issuer 1's hold untouched

        # silence: issuer 1 on its own rows
        own = (await c.get("/canary/list", headers={"X-API-Key": ikey})).json()
        assert issued["canary_id"] in [i["canary_id"] for i in own["items"]]
        assert (await _events(c, ikey, issued["canary_id"])).json()["total"] == 1
        rel = await c.post("/canary/holds/release", json={"counterparty_did": cp}, headers={"X-API-Key": ikey})
        assert rel.status_code == 200
        assert await _held(c, ikey) == []
