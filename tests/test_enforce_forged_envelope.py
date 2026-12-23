"""POST /enforce/check with a forged mandate (ops ENFORCE-ECHTHEIT-1222).

The endpoint decided over whatever mandate the caller typed. A caller who raised
the limit in a signed mandate and sent the result got PERMIT, also with the
envelope next to it whose signature no longer held. These tests run over HTTP
against the route; the registry is an in-memory stand-in, no database.
"""
import base64
import copy
import json
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app.enforcement.enforce_check import action_digest
from tests.ads_fakes import FakeConn, FakeDB, FakePool

ACTION = {"verb": "transfer", "asset": "USDC", "chain": "base"}
WIDE = {"not_before": "2026-01-01T00:00:00Z", "not_after": "2099-01-01T00:00:00Z"}


# ------------------------------------------------------------- registry stand-in

class RegistryConn(FakeConn):
    """The quota tables of ads_fakes plus the two reads of app/enforcement/did_key.py."""

    async def fetchrow(self, sql, *a):
        if "SELECT public_key_hex, revoked_at FROM agents" in sql:
            if self.db.agents_error is not None:
                raise self.db.agents_error
            return self.db.agents.get(a[0])
        return await super().fetchrow(sql, *a)

    async def fetchval(self, sql, *a):
        if "FROM agent_key_history" in sql:
            return self.db.retired.get(a[0], 0)
        return await super().fetchval(sql, *a)


class RegistryPool(FakePool):
    def acquire(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def cm():
            yield RegistryConn(self.db)
        return cm()


class RegistryDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.agents: dict = {}
        self.retired: dict = {}
        self.agents_error = None

    def pool(self):
        return RegistryPool(self)


class Agent:
    """A did:moltrust with its key, registered unless told otherwise."""

    def __init__(self, db, register=True):
        self.key = Ed25519PrivateKey.generate()
        self.did = f"did:moltrust:{uuid.uuid4().hex[:16]}"
        self.kid = f"{self.did}#key-1"
        self.public = self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        if register:
            db.agents[self.did] = {"public_key_hex": self.public.hex(), "revoked_at": None}


# ------------------------------------------------------------------- envelopes

def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def grant(hi, disposition="allow"):
    return {"action_binding": action_digest(ACTION), "type_fields": ["verb", "asset", "chain"],
            "disposition": disposition,
            "constraints": [{"type": "range", "field": "amount", "lo": 0, "hi": hi}]}


def envelope(issuer, subject, hi=100, *, validity=None, constraints=(), mandate=None, **extra):
    return {"id": f"urn:uuid:{uuid.uuid4()}", "issuer": issuer,
            "credentialSubject": {"id": subject, "aae": {
                "mandate": {"actions": ["transfer"], "grants": [grant(hi)], **(mandate or {})},
                "constraints": list(constraints),
                "validity": {**WIDE, **(validity or {})}}}, **extra}


def sign(agent, vc, **header):
    head = {"alg": "EdDSA", "cty": "aae+json", "kid": agent.kid, **header}
    signing_input = f"{b64u(json.dumps(head).encode())}.{b64u(json.dumps(vc).encode())}"
    return f"{signing_input}.{b64u(agent.key.sign(signing_input.encode()))}"


def with_payload(jws, vc):
    """The same header and signature around another payload: the forgery."""
    head, _payload, sig = jws.split(".")
    return f"{head}.{b64u(json.dumps(vc).encode())}.{sig}"


def mandate_of(vc):
    return vc["credentialSubject"]["aae"]["mandate"]


def tx(amount):
    return {"action": dict(ACTION), "amount": amount}


@pytest.fixture
def db():
    return RegistryDB()


@pytest.fixture
def client(monkeypatch, db):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setattr(m, "db_pool", db.pool())
    m.app.dependency_overrides[m.verify_api_key_or_did] = lambda: {
        "auth_method": "did", "did": "did:moltrust:0000000000000000"}
    try:
        yield TestClient(m.app)
    finally:
        m.app.dependency_overrides.pop(m.verify_api_key_or_did, None)


def check(client, **body):
    # json.dumps, not json=: it escapes a lone surrogate, which httpx cannot encode.
    r = client.post("/enforce/check", content=json.dumps(body))
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def forged(db):
    """(genuine JWS, mandate with the limit raised from 100 to 100000, JWS around it)."""
    issuer, holder = Agent(db), Agent(db)
    vc = envelope(issuer.did, holder.did, hi=100)
    jws = sign(issuer, vc)
    raised = copy.deepcopy(vc)
    mandate_of(raised)["grants"][0]["constraints"][0]["hi"] = 100_000
    return jws, mandate_of(raised), with_payload(jws, raised)


# ------------------------------------------------------------------- the finding

def test_a_mandate_changed_after_signing_is_denied(client, forged):
    _jws, raised, forged_jws = forged
    out = check(client, mandate=raised, aae_jws=forged_jws, transaction=tx(5000))
    assert out["verdict"] == "DENY", f"forged mandate, verdict {out['verdict']}: {out['reason']}"
    assert out["record"]["core"]["verdict"] == "DENY"
    assert out["authenticity"]["status"] == "refused"
    assert out["authenticity"]["code"] == "mandate_signature_invalid"
    assert "signature" in out["reason"]


def test_a_changed_mandate_next_to_the_genuine_envelope_is_denied(client, forged):
    jws, raised, _forged_jws = forged
    out = check(client, mandate=raised, aae_jws=jws, transaction=tx(5000))
    assert out["verdict"] == "DENY", f"forged mandate, verdict {out['verdict']}: {out['reason']}"
    assert out["authenticity"]["code"] == "mandate_differs_from_envelope"


# ------------------------------------------------------------- the two valid forms

def test_the_genuine_envelope_is_decided_on_its_own_mandate(client, forged):
    jws, _raised, _forged_jws = forged
    out = check(client, aae_jws=jws, transaction=tx(50))
    assert out["verdict"] == "PERMIT", out["reason"]
    assert out["authenticity"]["status"] == "verified"
    assert check(client, aae_jws=jws, transaction=tx(5000))["verdict"] == "DENY"


def test_the_bare_form_still_works_and_says_it_was_not_verified(client, forged):
    _jws, raised, _forged_jws = forged
    for body, verdict in (({"mandate": raised, "transaction": tx(5000)}, "PERMIT"),
                          ({"mandate": raised, "transaction": tx(500_000)}, "DENY"),
                          ({"transaction": tx(50)}, "DENY")):
        out = check(client, **body)
        assert out["verdict"] == verdict
        assert out["authenticity"]["status"] == "not_checked"
        assert "not verified" in out["authenticity"]["note"]
