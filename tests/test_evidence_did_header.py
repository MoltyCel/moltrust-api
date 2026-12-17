"""X-MolTrust-DID alone books nothing on an account (ops EVIDENCE-DID-QUOTA-1217).

The DID header names a DID and proves nothing. On /enforce/check,
/enforce/check-with-evidence and /evidence/usage it used to stand for the
account the DID is bound to: the count, the overage events and the usage
report were those of that account. Now:

- a key books on its account, as before;
- a request signed by the DID (RFC 9421, app/enforcement/request_signature.py)
  books on the DID's account, or under the DID when it has none;
- the header alone books per client address (anonymised as in the request
  log), never on an account and never under the DID; /evidence/usage answers
  it with 401.

Invariant docs/invariants/c-did-header-books-no-account.yaml runs this file.
No database: tests/ads_fakes.py, with the nonce store of request_signature
added here, and the key resolver stubbed to the test key.
"""
from __future__ import annotations

import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import app.main as main
from app import evidence_quota as eq
from app.enforcement import receipt as R
from app.enforcement import request_signature as RS
from tests.ads_fakes import FakeConn
from tests.rfc9421_client import signed_headers
from tests.test_evidence_quota import (  # noqa: F401  fixtures db, client
    FREE_KEY, MK, OPERATOR_KEY, OWN_DID, _mandate, _seed, _tx, client, db,
)

CARD_DID = "did:moltrust:00aa11bb22cc33ee"    # bound to pyr_paid (card on file)
LOOSE_DID = "did:moltrust:1234567890abcdef"   # bound to nothing
PRIV = Ed25519PrivateKey.generate()
PUB = PRIV.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
OTHER = Ed25519PrivateKey.generate()
ADDRESS_PREFIX = "addr:"           # bucket of header-only callers (app/evidence_quota.py)


@pytest.fixture
def did_keys(db, monkeypatch):
    """Keys in force for OWN_DID, CARD_DID and LOOSE_DID, and a nonce store in the fake."""
    db.bind_agent(CARD_DID, "pyr_paid")
    nonces = set()
    orig = FakeConn.fetchval

    async def fetchval(self, sql, *a):
        if "INSERT INTO request_signature_nonces" in sql:
            if a[0] in nonces:
                return None
            nonces.add(a[0])
            return 1
        return await orig(self, sql, *a)

    async def current_key(conn, did, keyid):
        if did in (OWN_DID, CARD_DID, LOOSE_DID) and keyid == did + "#key-1":
            return PUB
        raise RS.KeyResolutionError("no key in force")

    monkeypatch.setattr(FakeConn, "fetchval", fetchval)
    monkeypatch.setattr(RS, "require_current_key", current_key)
    return db


def _body(mandate=None, budget_cents=18_000) -> bytes:
    return json.dumps({"mandate": _mandate() if mandate is None else mandate,
                       "transaction": _tx(budget_cents)}).encode()


def _post(client, path, body: bytes, headers: dict):
    return client.post(path, content=body, headers={"Content-Type": "application/json", **headers})


def _check(client, headers, body=None):
    return _post(client, "/enforce/check", body or _body(), headers)


def _signed(did, body: bytes, path="/enforce/check", method="POST", priv=PRIV, **kw):
    return signed_headers(priv, did, method, path, body, **kw)


def _booked_on(db, ref):
    return sum(v["used"] for (r, _m, _k), v in db.ev_meter.items() if r == ref)


def _address_refs(db):
    return sorted({r for (r, _m, _k) in db.ev_meter if r.startswith(ADDRESS_PREFIX)})


# ── the header alone: nothing on the named DID's account ──────────────────────

def test_header_naming_a_bound_did_books_nothing_on_its_account(client, did_keys):
    r = _check(client, {"X-MolTrust-DID": OWN_DID})
    assert r.status_code == 200, r.text
    assert _booked_on(did_keys, "pyr_operator") == 0
    assert _booked_on(did_keys, "did:" + OWN_DID) == 0


def test_header_naming_a_did_with_a_card_records_no_overage_on_it(client, did_keys):
    _seed(did_keys, "pyr_paid", eq.QUOTA[eq.USAGE_PLAN])
    r = _check(client, {"X-MolTrust-DID": CARD_DID})
    assert r.status_code == 200, r.text
    assert not [e for e in did_keys.ev_overage if e[0] == "pyr_paid"]
    assert did_keys.ev_meter[("pyr_paid", MK, eq.KIND_EVIDENCE)] == {
        "used": eq.QUOTA[eq.USAGE_PLAN], "overage": 0, "warned_80_at": None}


def test_header_naming_a_used_up_free_account_is_not_refused_from_its_quota(client, did_keys):
    _seed(did_keys, "pyr_operator", eq.QUOTA[eq.FREE_PLAN])
    r = _check(client, {"X-MolTrust-DID": OWN_DID})
    assert r.status_code == 200, r.text
    assert did_keys.ev_used("pyr_operator", MK) == eq.QUOTA[eq.FREE_PLAN]


def test_check_with_evidence_header_books_nothing_on_the_account(client, did_keys, monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv(R.KEY_VAR, key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()).hex())
    monkeypatch.delenv(R.ALG_VAR, raising=False)
    from tests.test_enforce_check_with_evidence import _body as ev_body
    r = client.post("/enforce/check-with-evidence", json=ev_body(),
                    headers={"X-MolTrust-DID": OWN_DID})
    assert r.status_code == 200, r.text
    assert _booked_on(did_keys, "pyr_operator") == 0


def test_header_naming_an_unbound_did_books_nothing_under_that_did(client, did_keys):
    r = _check(client, {"X-MolTrust-DID": LOOSE_DID})
    assert r.status_code == 200, r.text
    assert _booked_on(did_keys, "did:" + LOOSE_DID) == 0


def test_header_naming_itself_as_principal_is_not_an_own_agent(client, did_keys):
    """Own-agent classification needs proof; the header alone is a foreign receipt."""
    r = _check(client, {"X-MolTrust-DID": LOOSE_DID}, body=_body(_mandate(principal=LOOSE_DID)))
    assert r.status_code == 200, r.text
    assert r.headers["X-MolTrust-Receipt-Kind"] == "evidence"
    assert not [k for k in did_keys.ev_meter if k[2] == eq.KIND_AGENT_PLAN]


def test_header_alone_counts_per_client_address_whatever_did_it_names(client, did_keys):
    """Switching DIDs gives no fresh free quota: one bucket per client address."""
    _check(client, {"X-MolTrust-DID": LOOSE_DID}, body=_body(budget_cents=18_000))
    _check(client, {"X-MolTrust-DID": OWN_DID}, body=_body(budget_cents=18_100))
    refs = _address_refs(did_keys)
    assert len(refs) == 1, did_keys.ev_meter
    assert did_keys.ev_used(refs[0], MK) == 2
    assert "testclient" not in refs[0]     # the address is not stored in clear


def test_header_alone_from_a_used_up_address_is_402(client, did_keys):
    _check(client, {"X-MolTrust-DID": LOOSE_DID}, body=_body(budget_cents=18_000))
    ref = _address_refs(did_keys)[0]
    _seed(did_keys, ref, eq.QUOTA[eq.FREE_PLAN])
    r = _check(client, {"X-MolTrust-DID": OWN_DID}, body=_body(budget_cents=18_300))
    assert r.status_code == 402, r.text
    assert did_keys.ev_used("pyr_operator", MK) == 0


# ── usage: the header alone reads no account ─────────────────────────────────

@pytest.mark.parametrize("did", [OWN_DID, LOOSE_DID])
def test_usage_with_the_header_alone_is_401_without_account_data(client, did_keys, did):
    _check(client, {"X-API-Key": OPERATOR_KEY})
    r = client.get("/evidence/usage", headers={"X-MolTrust-DID": did})
    assert r.status_code == 401, r.text
    assert "pyr_operator" not in r.text
    assert "RFC 9421" in r.json()["detail"]


# ── silence: key and signature book on the account ───────────────────────────

def test_key_books_on_its_account(client, did_keys):
    r = _check(client, {"X-API-Key": OPERATOR_KEY})
    assert r.status_code == 200, r.text
    assert did_keys.ev_used("pyr_operator", MK) == 1
    assert _address_refs(did_keys) == []


def test_signed_request_books_on_the_did_account(client, did_keys):
    body = _body()
    r = _check(client, _signed(OWN_DID, body), body=body)
    assert r.status_code == 200, r.text
    assert did_keys.ev_used("pyr_operator", MK) == 1
    assert _address_refs(did_keys) == []


def test_signed_request_of_an_unbound_did_books_under_the_did(client, did_keys):
    body = _body()
    r = _check(client, _signed(LOOSE_DID, body), body=body)
    assert r.status_code == 200, r.text
    assert did_keys.ev_used("did:" + LOOSE_DID, MK) == 1


def test_signed_request_about_itself_is_on_the_agent_plan(client, did_keys):
    body = _body(_mandate(principal=LOOSE_DID))
    r = _check(client, _signed(LOOSE_DID, body), body=body)
    assert r.status_code == 200, r.text
    assert did_keys.ev_used("did:" + LOOSE_DID, MK, eq.KIND_AGENT_PLAN) == 1


def test_signed_check_with_evidence_books_on_the_did_account(client, did_keys, monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv(R.KEY_VAR, key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption()).hex())
    monkeypatch.delenv(R.ALG_VAR, raising=False)
    from tests.test_enforce_check_with_evidence import _body as ev_body
    body = json.dumps(ev_body()).encode()
    r = _post(client, "/enforce/check-with-evidence", body,
              _signed(OWN_DID, body, path="/enforce/check-with-evidence"))
    assert r.status_code == 200, r.text
    assert _booked_on(did_keys, "pyr_operator") == 1


def test_signed_usage_shows_the_did_account(client, did_keys):
    _check(client, {"X-API-Key": OPERATOR_KEY})
    r = client.get("/evidence/usage",
                   headers=_signed(OWN_DID, b"", path="/evidence/usage", method="GET"))
    assert r.status_code == 200, r.text
    assert r.json()["account"] == "pyr_operator"
    assert r.json()["evidence"]["used"] == 1


# ── a signature that does not prove possession books nothing ─────────────────

def test_signature_by_another_key_is_401_and_books_nothing(client, did_keys):
    body = _body()
    r = _check(client, _signed(OWN_DID, body, priv=OTHER), body=body)
    assert r.status_code == 401, r.text
    assert did_keys.ev_meter == {}


def test_replayed_signature_is_401(client, did_keys):
    body = _body()
    headers = _signed(OWN_DID, body, nonce="replay-nonce-0001")
    assert _check(client, headers, body=body).status_code == 200
    again = _check(client, headers, body=body)
    assert again.status_code == 401, again.text
    assert did_keys.ev_used("pyr_operator", MK) == 1


def test_signed_usage_by_another_key_is_401(client, did_keys):
    r = client.get("/evidence/usage",
                   headers=_signed(OWN_DID, b"", path="/evidence/usage", method="GET",
                                   priv=OTHER))
    assert r.status_code == 401, r.text
    assert "pyr_operator" not in r.text
