"""More subjects for the attack tests of batch 3 (claims C091-C130).

Same conventions as factory.py and factory_b2.py: rows carry the ``rt-``
prefix where a display name exists, nothing is cleaned up row by row.
"""
from __future__ import annotations

import random

import pytest as _pytest


def agent_id() -> int:
    """An ERC-8004 agent id no other fixture is likely to hold."""
    return random.randint(10 ** 8, 2 * 10 ** 9)


class FeedbackRecorder:
    """Stands in for app.erc8004.post_reputation_feedback and records each call.

    The feedback write is the productive signer's giveFeedback transaction; a
    call recorded here is a transaction that would have been sent.
    """

    def __init__(self):
        self.calls = []

    def __call__(self, erc8004_agent_id, subject_did, score):
        self.calls.append((erc8004_agent_id, subject_did, score))
        return {"tx_hash": "0x" + "fe" * 32, "status": "posted"}


@_pytest.fixture
def feedback(monkeypatch):
    """Record on-chain feedback instead of signing it; fresh web3 clients per test."""
    import app.erc8004 as erc
    rec = FeedbackRecorder()
    monkeypatch.setattr(erc, "post_reputation_feedback", rec)
    monkeypatch.setattr(erc, "RPC_BACKOFF_SECONDS", 0, raising=False)
    for name in ("_w3", "_identity_contract", "_reputation_contract", "_reputation_write_contract"):
        if hasattr(erc, name):
            monkeypatch.setattr(erc, name, None)
    return rec


async def link_erc8004(conn, did: str, agent_id_: int) -> None:
    await conn.execute("UPDATE agents SET erc8004_agent_id = $2 WHERE did = $1", did, agent_id_)


@_pytest.fixture
def issued(monkeypatch):
    """Every credential app.main signs during the test: a list of (subject, type)."""
    import app.main as main
    calls = []
    real = main.issue_credential

    def wrapper(subject_did, credential_type, *a, **kw):
        calls.append((subject_did, credential_type))
        return real(subject_did, credential_type, *a, **kw)

    monkeypatch.setattr(main, "issue_credential", wrapper)
    return calls


@_pytest.fixture
def anchors(monkeypatch):
    """Record every call into app.main.anchor_to_base, the door to the productive
    signer's anchor transaction, and answer it with a transaction hash."""
    import app.main as main
    calls = []

    async def anchor_to_base(payload, timestamp):
        calls.append((payload, timestamp))
        return "0x" + "a5" * 32

    monkeypatch.setattr(main, "anchor_to_base", anchor_to_base)
    return calls


def future_iso(days: int = 3) -> str:
    import datetime
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


async def ensure_lineup_schema(conn) -> None:
    """fantasy_lineups.credential, which POST /sports/fantasy/lineups/commit writes.

    app/fantasy.py inserts the signed FantasyLineupCredential into this column;
    init_db.sql, ci_init_db.sh and migrations/ do not create it, so without
    this the handler ends in a 500 on its INSERT before any claim about it can
    be examined. Additive, idempotent.
    """
    await conn.execute("ALTER TABLE fantasy_lineups ADD COLUMN IF NOT EXISTS credential JSONB")


# --- keyless registration -------------------------------------------------------

def keypair():
    """A fresh Ed25519 key: (private key, public key as 64 hex characters)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    sk = Ed25519PrivateKey.generate()
    return sk, sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def b64url(raw: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Challenge:
    """A live challenge from app.keyless_register with its PoW solved once."""

    def __init__(self, now: int | None = None):
        from app.keyless_register import make_challenge, pow_seed, solve_pow
        self.challenge = make_challenge(now)["challenge"]
        self.pow_nonce = solve_pow(pow_seed(self.challenge))

    def body(self, sk, pub_hex: str, **extra) -> dict:
        sig = b64url(sk.sign(self.challenge.encode("ascii")))
        return {"public_key": pub_hex, "challenge": self.challenge, "signature": sig,
                "pow_nonce": self.pow_nonce, **extra}


def weak_pow_nonce(seed: str, bits: int) -> str:
    """A nonce whose sha256(seed || nonce) has exactly ``bits`` leading zero bits."""
    import hashlib
    from app.keyless_register import _leading_zero_bits
    i = 0
    while True:
        nonce = format(i, "x")
        if _leading_zero_bits(hashlib.sha256(f"{seed}{nonce}".encode("ascii")).digest()) == bits:
            return nonce
        i += 1


def name() -> str:
    import uuid
    return f"rt-{uuid.uuid4().hex[:12]}"


async def key_with_email(conn, email: str, *, did: str | None = None, payer_ref: str | None = None) -> str:
    """An API key with the given signup email (and payer_ref), accepted by verify_api_key."""
    import uuid
    import app.main as main
    key = f"mt_rt_{uuid.uuid4().hex}"
    await conn.execute(
        "INSERT INTO api_keys (key, email, owner_did, payer_ref) VALUES ($1, $2, $3, $4)",
        key, email, did, payer_ref)
    main.API_KEYS.add(key)
    return key


def doc_ip() -> str:
    """A documentation-range address (RFC 5737) unique enough for one test's rate-limit bucket."""
    return f"198.51.{random.randint(0, 255)}.{random.randint(1, 254)}"


@_pytest.fixture
async def referrals_table(pool):
    """agent_referrals, for the duration of one test.

    app/referral.py writes one row per accepted referral (both registration
    paths). The table comes from migrations/2026-10-16_agent_referrals.sql,
    which is applied by hand and not by .github/scripts/ci_init_db.sh, so in
    the CI schema an accepted referral ends in UndefinedTableError. The
    migration is applied here, unchanged, and the table dropped again
    afterwards if this fixture created it.
    """
    from tests.redteam.lab import ROOT
    async with pool.acquire() as conn:
        existed = await conn.fetchval("SELECT to_regclass('public.agent_referrals') IS NOT NULL")
        if not existed:
            await conn.execute((ROOT / "migrations" / "2026-10-16_agent_referrals.sql").read_text())
    try:
        yield
    finally:
        if not existed:
            async with pool.acquire() as conn:
                await conn.execute("DROP TABLE IF EXISTS agent_referrals")


# --- AAE envelopes ---------------------------------------------------------------

async def envelope(conn, *, constraints=None, validity=None) -> tuple[str, str]:
    """A stored AAE envelope: (aae_ref, aae_id). Constraints and validity empty by default."""
    import json
    import uuid
    aae_id = f"urn:rt:vc:{uuid.uuid4().hex[:12]}"
    raw = uuid.uuid4().hex.encode()
    row = await conn.fetchrow(
        "INSERT INTO aae_envelopes (aae_id, issuer_did, envelope_signature, mandate_scope, "
        "constraints, validity, scope_canonical, aae_version, taxonomy_version, raw_canonical) "
        "VALUES ($1, 'did:moltrust:rtissuer0000000', 'sig', '{}'::jsonb, $2::jsonb, $3::jsonb, $4, "
        "'1.0', '1.0', $5) RETURNING aae_ref, aae_id",
        aae_id, json.dumps(constraints or []), json.dumps(validity or {}), b"sc-" + raw, raw)
    return row["aae_ref"], row["aae_id"]


def action_context(agent_did: str, aae_ref: str, vc_id, **kw) -> dict:
    import uuid
    ctx = {"aae_ref": aae_ref, "vc_id": vc_id, "agent_did": agent_did, "action": "pay",
           "nonce": uuid.uuid4().hex, "timestamp": "2026-06-01T12:00:00Z"}
    ctx.update(kw)
    return ctx


def signed_request(priv, did: str, path: str, payload: dict, *, kid: str | None = None):
    """(body bytes, headers) of a JSON POST signed as RFC 9421 by ``priv`` for ``did``.

    Built from the profile text the app publishes (tests/rfc9421_client.py does
    the same for the unit tests); the server's own verifier is not used here.
    """
    import base64
    import hashlib
    import json
    import time
    import uuid
    body = json.dumps(payload).encode()
    kid = kid or f"{did}#key-1"
    digest = "sha-256=:" + base64.b64encode(hashlib.sha256(body).digest()).decode() + ":"
    comps = ("@method", "@path", "x-moltrust-did", "content-digest")
    values = {"@method": "POST", "@path": path, "x-moltrust-did": did, "content-digest": digest}
    params = ("(" + " ".join(f'"{c}"' for c in comps) + ")"
              + f';created={int(time.time())};nonce="{uuid.uuid4().hex}";keyid="{kid}";alg="ed25519"')
    base = "\n".join([f'"{c}": {values[c]}' for c in comps] + [f'"@signature-params": {params}'])
    sig = base64.b64encode(priv.sign(base.encode())).decode()
    return body, {"X-MolTrust-DID": did, "Content-Digest": digest, "Signature-Input": f"sig1={params}",
                  "Signature": f"sig1=:{sig}:", "Content-Type": "application/json"}


class FakePinata:
    """Answers app.ipfs_publisher's Pinata upload in-process.

    ``pinned`` maps each CID handed out to the JSON document that was sent for
    pinning, so "fetch the CID" is a dict lookup. The publisher itself runs
    unchanged; only its urllib transport and its JWT lookup are replaced.
    """

    def __init__(self, monkeypatch):
        import itertools
        import json
        import types
        import urllib.request
        import app.ipfs_publisher as pub
        self.pinned = {}
        counter = itertools.count()

        class _Resp:
            def __init__(self, data):
                self._data = data

            def read(self):
                return self._data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            sent = json.loads(req.data)
            cid = f"bafyrt{next(counter):010d}"
            self.pinned[cid] = sent["pinataContent"]
            return _Resp(json.dumps({"IpfsHash": cid}).encode())

        monkeypatch.setattr(pub, "_load_pinata_jwt", lambda: "rt-jwt")
        monkeypatch.setattr(pub, "urllib", types.SimpleNamespace(
            request=types.SimpleNamespace(Request=urllib.request.Request, urlopen=urlopen)))
        import app.main as main
        monkeypatch.setattr(main, "publish_to_ipfs", pub.publish_to_ipfs)
