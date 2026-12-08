"""Attack tests for what the credential-issuing routes pin to IPFS (claim C128).

Handlers alone, unchanged (tests/redteam/lab.py): POST /credentials/issue from
app.main, POST /canary/issue from app.leak_canary under its /canary prefix,
POST /identity/register-pop from app.main. The IPFS publisher runs unchanged;
its Pinata upload is answered in-process (factory_b3.FakePinata), so every
CID handed out can be resolved to exactly what was pinned.
"""
import pytest

from tests.redteam import factory, factory_b3, lab
from tests.redteam.factory_b2 import issuer_key  # noqa: F401  fixture
from tests.redteam.factory_b3 import anchors  # noqa: F401  fixture

ANSWER_FIELDS = ("renew_at", "ipfs_cid", "ipfs_url")
CANARY_MIGRATIONS = ("2026-10-20_leak_canary.sql", "2026-10-20_leak_canary_token.sql")


def _signed(vc):
    return {k: v for k, v in vc.items() if k not in ANSWER_FIELDS}


def _assert_hash_document_of(doc, vc):
    from app.vc_archive import HASH_ALG, vc_hash
    assert doc == {"vc_hash": vc_hash(_signed(vc)), "hash_alg": HASH_ALG}, doc
    text = repr(doc)
    for leaked in ("proof", "credentialSubject", "issuer", vc["credentialSubject"]["id"]):
        assert leaked not in text


def _canary_app():
    from fastapi import FastAPI
    import app.leak_canary as lc
    app = FastAPI()
    fn, routes = lab.extract_handler("canary_issue", module=lc)
    for methods, path in routes:
        app.add_api_route(lc.router.prefix + path, fn, methods=methods)
    return app


@pytest.mark.asyncio
async def test_c128_only_hash_document_pinned_never_the_credential(issuer_key, pool, anchors, monkeypatch):
    """C128: the CID returned by POST /credentials/issue and by POST /canary/issue resolves to the hash document of the credential, not to the credential; a keyless registration pins nothing; silence: the hash document matches the credential handed out."""
    pinata = factory_b3.FakePinata(monkeypatch)
    async with pool.acquire() as conn:
        for name in CANARY_MIGRATIONS:
            await conn.execute((lab.ROOT / "migrations" / name).read_text(encoding="utf-8"))
        me = await factory.agent(conn)
        key = await factory.key_for(conn, me)
        counterparty = await factory.agent(conn)

    app = lab.isolated_app("issue_vc")
    async with lab.client(app) as c:
        r = await c.post("/credentials/issue", json={"subject_did": me}, headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    vc = r.json()
    assert vc["ipfs_cid"] in pinata.pinned
    _assert_hash_document_of(pinata.pinned[vc["ipfs_cid"]], vc)

    async with lab.client(_canary_app()) as c:
        r = await c.post("/canary/issue", json={"counterparty_did": counterparty}, headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    canary_vc = r.json()["credential"]
    assert canary_vc["ipfs_cid"] in pinata.pinned
    _assert_hash_document_of(pinata.pinned[canary_vc["ipfs_cid"]], canary_vc)

    before = dict(pinata.pinned)
    sk, pub = factory_b3.keypair()
    app = lab.isolated_app("register_agent_pop")
    async with lab.client(app) as c:
        r = await c.post("/identity/register-pop",
                         json=factory_b3.Challenge().body(sk, pub, display_name=factory_b3.name()))
    assert r.status_code == 200, r.text
    assert pinata.pinned == before
    assert len(pinata.pinned) == 2
