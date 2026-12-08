"""More subjects for the attack tests of batch 2 (claims C040-C090).

Same conventions as factory.py: rows carry the ``rt-`` prefix where a display
name exists, nothing is cleaned up row by row.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import uuid


def admin(monkeypatch) -> str:
    """Configure an admin key for this test and return it (header x-admin-key)."""
    key = f"rt-admin-{uuid.uuid4().hex}"
    monkeypatch.setenv("ADMIN_KEY", key)
    return key


def hash64() -> str:
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


def wallet():
    """A fresh EVM account (eth_account.LocalAccount)."""
    from eth_account import Account
    return Account.create()


def bind_signature(acct, did: str, nonce: str, chain: str = "base") -> str:
    """The signature POST /identity/bind expects, made with ``acct``."""
    from eth_account.messages import encode_defunct
    msg = (f"MolTrust DID Binding\nDID: {did}\nWallet: {acct.address}\n"
           f"Nonce: {nonce}\nChain: {chain}")
    return acct.sign_message(encode_defunct(text=msg)).signature.hex()


def bind_body(acct, did: str, nonce: str | None = None, signer=None) -> dict:
    import app.main as main
    nonce = nonce or main._generate_nonce(did)
    sig = bind_signature(signer or acct, did, nonce)
    if not sig.startswith("0x"):
        sig = "0x" + sig
    return {"did": did, "wallet_address": acct.address, "wallet_chain": "base",
            "wallet_signature": sig, "nonce": nonce}


async def ensure_bind_schema(conn) -> None:
    """agents.wallet_signature, which POST /identity/bind writes.

    The live table has the column; init_db.sql, ci_init_db.sh and migrations/
    do not create it, so without this the handler ends in a 500 on its UPDATE
    before any claim about it can be examined. Additive, idempotent.
    """
    await conn.execute("ALTER TABLE agents ADD COLUMN IF NOT EXISTS wallet_signature TEXT")


async def bound_wallet(conn, did: str, address: str, *, days_ago: float = 0) -> None:
    """A wallet bound by signature (wallet_bound_at set), as /identity/bind leaves it."""
    at = datetime.datetime.utcnow() - datetime.timedelta(days=days_ago)
    await ensure_bind_schema(conn)
    await conn.execute(
        "UPDATE agents SET wallet_address = $2, wallet_chain = 'base', wallet_bound_at = $3, "
        "wallet_signature = '0xrt' WHERE did = $1", did, address, at)


async def prediction(conn, did: str) -> str:
    h = hash64()
    await conn.execute(
        "INSERT INTO sports_predictions (agent_did, event_id, prediction, event_start, commitment_hash) "
        "VALUES ($1, $2, $3::jsonb, now() - interval '1 day', $4)",
        did, f"rt-{h[:8]}", json.dumps({"winner": "home"}), h)
    return h


async def lineup(conn, did: str) -> str:
    h = hash64()
    await conn.execute(
        "INSERT INTO fantasy_lineups (agent_did, contest_id, platform, sport, contest_start, "
        "lineup, lineup_hash, commitment_hash) VALUES ($1, $2, 'draftkings', 'nfl', "
        "now() - interval '1 day', $3::jsonb, $4, $5)",
        did, f"rt-{h[:8]}", json.dumps({"QB": "x"}), h, h)
    return h


def env(monkeypatch, **kv):
    for k, v in kv.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)
    return os.environ


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def fake_blockscout(monkeypatch, wallet_address: str, token_ids: list[int], status: int = 200):
    """Answer the autolink's Blockscout lookup in-process with mints of ``token_ids``."""
    import app.erc8004 as erc

    items = [{"total": {"token_id": str(t)}, "to": {"hash": wallet_address}} for t in token_ids]

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kw):
            return _FakeResponse(status, {"items": items})

    import types
    monkeypatch.setattr(erc, "httpx", types.SimpleNamespace(AsyncClient=Client))
    # app.erc8004 caches its Web3 client, and web3 captures the provider's
    # make_request when the client is built: a client cached by an earlier test
    # would answer from that test's chain stub. Build it anew under this one.
    monkeypatch.setattr(erc, "_w3", None)
    monkeypatch.setattr(erc, "_identity_contract", None)


def owner_of_answer(owner: str) -> str:
    """eth_call result for ownerOf(...) returning ``owner``."""
    return "0x" + "00" * 12 + owner.lower().removeprefix("0x")


def mounted(inner, prefix: str):
    """The isolated app ``inner`` served under ``prefix``, as its router is in app.main."""
    from fastapi import FastAPI
    outer = FastAPI()
    outer.mount(prefix, inner)
    return outer


def lenient_client(app):
    """A client that answers an unhandled exception as the 500 a caller would see."""
    from httpx import ASGITransport, AsyncClient
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                       base_url="http://lab")


class FakeStripe:
    """A stand-in for the ``stripe`` package that records every call, offline."""

    def __init__(self):
        import types
        self.calls = []
        self.api_key = None
        rec = self._rec

        def obj(**kw):
            return types.SimpleNamespace(**kw)

        self.Customer = types.SimpleNamespace(
            retrieve=lambda *a, **kw: rec("Customer.retrieve", obj(id=a[0] if a else "cus_rt", deleted=False)),
            list=lambda **kw: rec("Customer.list", obj(data=[])),
            create=lambda **kw: rec("Customer.create", obj(id="cus_rt")),
            list_tax_ids=lambda *a, **kw: rec("Customer.list_tax_ids", obj(data=[])),
            create_tax_id=lambda *a, **kw: rec("Customer.create_tax_id", obj(id="txi_rt")),
        )
        self.InvoiceItem = types.SimpleNamespace(
            create=lambda **kw: rec("InvoiceItem.create", obj(id="ii_rt")))
        self.Invoice = types.SimpleNamespace(
            create=lambda **kw: rec("Invoice.create", obj(id="in_rt", status="draft", total=0,
                                                          hosted_invoice_url=None, invoice_pdf=None)),
            finalize_invoice=lambda *a, **kw: rec("Invoice.finalize_invoice",
                                                  obj(id="in_rt", status="open", total=0,
                                                      hosted_invoice_url=None, invoice_pdf=None)))

    def _rec(self, name, value):
        self.calls.append(name)
        return value


def install_fake_stripe(monkeypatch) -> FakeStripe:
    import sys
    fake = FakeStripe()
    monkeypatch.setitem(sys.modules, "stripe", fake)
    return fake


import pytest as _pytest  # noqa: E402


@_pytest.fixture
def issuer_key(monkeypatch):
    """A credential-issuer key made for this test (DID_PRIVATE_KEY_HEX), IPFS off.

    tests/conftest.py gives the process a registry key; the credential issuer
    key is separate and unset there. Without this every signing route ends in
    "No signing key available".
    """
    import app.main as main
    monkeypatch.setenv("DID_PRIVATE_KEY_HEX", os.urandom(32).hex())
    monkeypatch.delenv("DID_PRIVATE_KEY_ENCRYPTED", raising=False)
    monkeypatch.setattr(main, "publish_to_ipfs", lambda *_a, **_k: None)


@_pytest.fixture
async def delegation_config_table(pool):
    """agent_delegation_config, for the duration of one test.

    app/main.py reads and writes it (POST /delegation/configure, the chain
    verifier, /delegation/create's policy gate), but no file in init_db.sql,
    ci_init_db.sh or migrations/ creates it, so in the CI schema every chain
    verification ends in UndefinedTableError. Created here with the columns the
    queries use, and dropped again afterwards if this fixture created it, so
    other tests keep the schema they were written against.
    """
    async with pool.acquire() as conn:
        existed = await conn.fetchval("SELECT to_regclass('public.agent_delegation_config') IS NOT NULL")
        if not existed:
            await conn.execute(
                "CREATE TABLE agent_delegation_config (did TEXT PRIMARY KEY, "
                "delegation_permitted BOOLEAN NOT NULL DEFAULT FALSE, max_depth INTEGER NOT NULL DEFAULT 0, "
                "constraint_mode TEXT NOT NULL DEFAULT 'none', updated_at TIMESTAMPTZ DEFAULT now())")
    try:
        yield
    finally:
        if not existed:
            async with pool.acquire() as conn:
                await conn.execute("DROP TABLE IF EXISTS agent_delegation_config")


async def delegation_config(conn, did: str, *, permitted: bool, max_depth: int = 8,
                            mode: str = "none") -> None:
    await conn.execute(
        "INSERT INTO agent_delegation_config (did, delegation_permitted, max_depth, constraint_mode) "
        "VALUES ($1, $2, $3, $4) ON CONFLICT (did) DO UPDATE SET delegation_permitted = $2, "
        "max_depth = $3, constraint_mode = $4", did, permitted, max_depth, mode)


# --- enforce mandates ---------------------------------------------------------------

def ads_action(tool: str, change: str = "other") -> dict:
    """transaction.action of an Amazon Ads MCP tool call, as the SDK adapter builds it."""
    return {"verb": "ads_mcp_call", "tool": tool, "change": change}


def grant(action: dict, *constraints, disposition: str = "allow") -> dict:
    from app.enforcement.enforce_check import action_digest
    return {"action_binding": action_digest(action), "disposition": disposition,
            "type_fields": sorted(action), "constraints": [dict(c) for c in constraints]}


def enum(field: str, *values) -> dict:
    return {"type": "enum", "field": field, "values": list(values)}


def rng(field: str, lo: int, hi: int) -> dict:
    return {"type": "range", "field": field, "lo": lo, "hi": hi}


def mandate(*grants, profile: str | None = None, **extra) -> dict:
    m = {"mandate_version": "1.0", "mandate_id": f"rt-{uuid.uuid4().hex[:8]}",
         "principal": {"did": "did:moltrust:" + "a" * 16}, "grants": list(grants)}
    if profile:
        m["profile"] = profile
    m.update(extra)
    return m
