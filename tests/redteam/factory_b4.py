"""More subjects for the attack tests of batch 4 (claims C131-C169).

Same conventions as factory.py: rows carry the ``rt-`` prefix where a display
name exists, nothing is cleaned up row by row.
"""
from __future__ import annotations

import json
import uuid


async def envelope(conn, *, constraints=None, validity=None) -> tuple[str, str]:
    """A stored AAE envelope (aae_envelopes); returns (aae_ref, aae_id).

    aae_ref is computed by the table's trigger from raw_canonical.
    """
    aae_id = f"urn:rt:vc:{uuid.uuid4().hex[:12]}"
    raw = json.dumps({"id": aae_id, "rt": uuid.uuid4().hex}).encode()
    row = await conn.fetchrow(
        "INSERT INTO aae_envelopes (aae_id, issuer_did, envelope_signature, mandate_scope, "
        "constraints, validity, scope_canonical, aae_version, taxonomy_version, raw_canonical) "
        "VALUES ($1,'did:moltrust:rtissuer00000000','sig','{}'::jsonb,$2::jsonb,$3::jsonb,$4,'1.0','1.0',$5) "
        "RETURNING aae_ref, aae_id",
        aae_id, json.dumps(constraints or []), json.dumps(validity or {}), b"sc-" + raw, raw)
    return row["aae_ref"], row["aae_id"]


def ctx(agent_did: str, aae_ref: str, vc_id: str, **kw) -> dict:
    base = {"aae_ref": aae_ref, "vc_id": vc_id, "agent_did": agent_did, "action": "pay",
            "nonce": uuid.uuid4().hex}
    base.update(kw)
    return base


def ed25519():
    """(private key, raw public key hex)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k = Ed25519PrivateKey.generate()
    return k, k.public_key().public_bytes_raw().hex()


async def keyed_agent(conn, factory_mod) -> tuple[str, object]:
    """An agent whose key in force (agents.public_key_hex) is a fresh Ed25519 key."""
    did = await factory_mod.agent(conn)
    priv, pub = ed25519()
    await conn.execute("UPDATE agents SET public_key_hex = $2 WHERE did = $1", did, pub)
    return did, priv


async def unbound_key(conn) -> str:
    """An API key bound to no DID, with a public-provider email.

    POST /identity/register caps registrations per non-public email domain
    (EMAIL_PATH_MAX_DIDS_PER_DOMAIN_24H); factory.key_for uses lab.invalid,
    which every test shares. A public provider is exempt from that cap.
    """
    import app.main as main
    key = f"mt_rt_{uuid.uuid4().hex}"
    await conn.execute("INSERT INTO api_keys (key, email, owner_did) VALUES ($1, $2, NULL)",
                       key, f"rt+{uuid.uuid4().hex[:8]}@proton.me")
    main.API_KEYS.add(key)
    return key


def reg_body(**kw) -> dict:
    b = {"display_name": f"rt-{uuid.uuid4().hex[:10]}", "platform": "lab"}
    b.update(kw)
    return b


def peer_client(app, host: str):
    """A client whose requests arrive from the TCP peer ``host``."""
    from httpx import ASGITransport, AsyncClient
    return AsyncClient(transport=ASGITransport(app=app, client=(host, 40000)), base_url="http://lab")


REFERRALS_DDL = ("CREATE TABLE agent_referrals (did varchar PRIMARY KEY, referrer_did varchar NOT NULL, "
                 "recorded_at timestamptz NOT NULL DEFAULT now(), CHECK (did <> referrer_did))")


class FakeSmtp:
    """Stand-in for the aiosmtplib module; keeps every message it was asked to send."""

    def __init__(self):
        self.sent = []

    async def send(self, msg, **kw):
        self.sent.append(msg)


SECRET_DSN = "postgresql://moltstack:rt-SECRET-pw-4711@db.internal:5432/moltstack"


class LeakyDbError(Exception):
    """A database error whose message carries the connection string, as asyncpg's can."""

    def __init__(self):
        super().__init__(f"connection to {SECRET_DSN} failed: server closed the connection")


class FailingOnPool:
    """Wraps a real pool; any statement containing ``needle`` raises LeakyDbError."""

    def __init__(self, pool, needle: str):
        self._pool, self._needle = pool, needle

    def __getattr__(self, name):
        return getattr(self._pool, name)

    def acquire(self, *a, **kw):
        outer = self
        ctx = self._pool.acquire(*a, **kw)

        class _Conn:
            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                attr = getattr(self._conn, name)
                if name in ("execute", "fetch", "fetchrow", "fetchval"):
                    async def wrapped(query, *args, **kwargs):
                        if outer._needle in query:
                            raise LeakyDbError()
                        return await attr(query, *args, **kwargs)
                    return wrapped
                return attr

        class _Ctx:
            async def __aenter__(self_inner):
                return _Conn(await ctx.__aenter__())

            async def __aexit__(self_inner, *exc):
                return await ctx.__aexit__(*exc)

        return _Ctx()


# --- ML-DSA stand-in ----------------------------------------------------------------
# This process has no native liboqs. The stand-in below takes the place of the
# `oqs` module only: app/crypto/dilithium.py loads the key, calls
# oqs.Signature(...).sign and .verify exactly as with the real library. The
# "signature" is a hash over (public key, payload), so it verifies under one
# public key and no other, which is the property the binding tests need; it is
# not a secure scheme and is never used outside these tests.

MLDSA_SK_BYTES = 4032


def _expand(seed: bytes, n: int) -> bytes:
    import hashlib
    out = b""
    i = 0
    while len(out) < n:
        out += hashlib.sha256(seed + i.to_bytes(4, "big")).digest()
        i += 1
    return out[:n]


def mldsa_pk(sk: bytes) -> bytes:
    from app.crypto import dilithium
    return _expand(b"pk|" + sk, dilithium.PUBLIC_KEY_BYTES)


def mldsa_sig(pk: bytes, payload: bytes) -> bytes:
    import hashlib
    from app.crypto import dilithium
    return _expand(b"sig|" + hashlib.sha256(pk + payload).digest(), dilithium.SIGNATURE_BYTES)


class _FakeSignature:
    def __init__(self, alg, secret_key=None):
        self.alg, self.sk = alg, secret_key

    def sign(self, payload):
        return mldsa_sig(mldsa_pk(self.sk), payload)

    def verify(self, payload, signature, public_key):
        return signature == mldsa_sig(public_key, payload)


def install_mldsa(monkeypatch, sk: bytes | None = None) -> tuple[bytes, bytes]:
    """Configure an ML-DSA keypair (env) and the oqs stand-in; returns (sk, pk)."""
    import os
    import sys
    import types
    from app.crypto import dilithium
    sk = sk or os.urandom(MLDSA_SK_BYTES)
    pk = mldsa_pk(sk)
    monkeypatch.setitem(sys.modules, "oqs", types.SimpleNamespace(Signature=_FakeSignature))
    monkeypatch.setattr(dilithium, "_native_liboqs_loadable", lambda: True)
    monkeypatch.setenv("DILITHIUM_PUBLIC_KEY_HEX", pk.hex())
    monkeypatch.setenv("DILITHIUM_PRIVATE_KEY_HEX", sk.hex())
    monkeypatch.delenv("DILITHIUM_PRIVATE_KEY_ENCRYPTED", raising=False)
    monkeypatch.delenv("MOLTRUST_ENV", raising=False)
    dilithium.clear_cache()
    return sk, pk


# --- admin login / reseller-admin TOTP ------------------------------------------------

TOTP_KEY = "rt-totp-key-" + "0" * 20


def admin_user(monkeypatch, username: str | None = None, role: str = "admin") -> tuple[str, str]:
    """An entry in app.admin_auth.ADMIN_USERS for this test; returns (username, password)."""
    import uuid
    import bcrypt
    from app import admin_auth
    username = username or f"rt-adm-{uuid.uuid4().hex[:8]}"
    password = "pw-" + uuid.uuid4().hex
    h = bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=4)).decode()
    monkeypatch.setitem(admin_auth.ADMIN_USERS, username, {"hash": h, "role": role})
    return username, password


async def enroll_totp(conn, username: str, key: str = TOTP_KEY, confirmed: bool = True) -> str:
    """Store a TOTP secret for `username` the way /admin/reseller/2fa/enroll does."""
    import app.reseller_admin as ra
    secret = ra._b32_secret()
    await ra._store_secret(conn, username, secret, key)
    if confirmed:
        await conn.execute("UPDATE reseller_admin_2fa SET confirmed = true WHERE username = $1", username)
    return secret


def totp_now(secret: str, offset_steps: int = 0) -> str:
    import time
    import app.reseller_admin as ra
    return ra.totp_at(secret, time.time() + 30 * offset_steps)


# --- sealed egress: scripted resolver and server --------------------------------------


class SealedNet:
    """Name resolution from a table and a scripted HTTPS server, for app/egress.py.

    table: name -> list of address lists; each lookup of the name takes the
    next list (the last one repeats), which is how a rebinding name behaves.
    routes: (host, path) -> (status, headers, body). Every request is recorded
    with the address the connection was made to. Nothing leaves the process.
    """

    def __init__(self, table, routes):
        import types
        self.table = {k: list(v) for k, v in table.items()}
        self.routes = routes
        self.lookups = []
        self.requests = []
        outer = self

        class Conn:
            def __init__(self, host, address, port, *, timeout, context):
                self.host, self.address = host, address

            def request(self, method, path, body=None, headers=None):
                self.method, self.path = method, path
                outer.requests.append({"host": self.host, "address": self.address,
                                       "method": method, "path": path})

            def getresponse(self):
                status, headers, body = outer.routes.get((self.host, self.path), (404, {}, b""))
                data = body if isinstance(body, (bytes, bytearray)) else None

                def read(n):
                    if data is not None:
                        return bytes(data[:n])
                    return b"x" * n  # a body without end
                return types.SimpleNamespace(status=status, getheaders=lambda: list(headers.items()),
                                             read=read)

            def close(self):
                pass

        self.cls = Conn

    def getaddrinfo(self, name, port, *a, **kw):
        import socket as _s
        self.lookups.append(name)
        seq = self.table.get(name)
        if not seq:
            raise _s.gaierror(f"lab: {name} not in table")
        ips = seq.pop(0) if len(seq) > 1 else seq[0]
        return [(_s.AF_INET, _s.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]

    def install(self, monkeypatch):
        import socket as _socket
        import types
        from app import egress
        proxy = types.SimpleNamespace(**{k: getattr(_socket, k) for k in dir(_socket)
                                         if not k.startswith("__")})
        proxy.getaddrinfo = self.getaddrinfo
        monkeypatch.setattr(egress, "socket", proxy)
        monkeypatch.setattr(egress, "_CONNECTION", self.cls)
        return self
