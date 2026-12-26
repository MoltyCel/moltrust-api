"""The register routes name the fields they ignored (ops FIX-FELDER-STILL-1223).

Reproduced 23.12.2026 on POST /identity/register-usage: `chain_mode` and
`region` were sent, the answer was 200 and said nothing about either. A caller
that sends `chain_mode: none` believes it registered without a chain, and
/identity/register and /identity/register-pop anchor it all the same.
POST /identity/erc8004/register was left out then and did the same, with an
ERC-8004 identity minted on top (ops FIX-FELDER-ERC8004-1224).

What is pinned, on all four routes:

- the answer names the unknown fields in `ignored_fields`, names only;
- a call with known fields only gets the same keys as before;
- a caller from before the change keeps working, with and without an unknown
  field: the published SDK client runs against the route here;
- a hostile field name costs neither the answer nor a large echo.

No database: the stand-in pools of tests/test_register_referral.py and
tests/test_register_usage.py.
"""
import base64
import importlib.util
import json
import pathlib
import sys
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import app.main as m
from app import erc8004, keyless_register
from tests.test_register_referral import env  # noqa: F401  (fixture)
from tests.test_register_usage import env as usage_env  # noqa: F401  (fixture)

ROOT = pathlib.Path(__file__).resolve().parents[1]
ERC8004 = "erc8004/register"
ROUTES = ("register", "register-pop", "register-usage", ERC8004)

# The keys of each answer before the change, for a call without a referrer.
OLD_KEYS = {
    "register": {"did", "display_name", "status", "badge", "credential", "credits",
                 "base_anchor", "headers"},
    "register-pop": {"did", "display_name", "status", "auth", "public_key", "badge",
                     "credential", "credits", "base_anchor", "headers", "next_step"},
    "register-usage": {"status", "did", "api_key", "key", "auth", "credits",
                       "free_calls_per_hour", "monthly_credit_floor", "idempotency",
                       "headers", "upgrade", "note"},
    ERC8004: {"moltrust_did", "erc8004_agent_id", "base_tx", "base_anchor_status",
              "credential", "erc8004", "credits", "wallet"},
}

# The field that carries the agent's name. The other spelling is an unknown
# field there, and the likeliest one to be sent by mistake.
NAME_FIELD = {"register": "display_name", "register-pop": "display_name", ERC8004: "name"}


def _proof(client):
    """A real challenge, solved and signed, as a keyless caller does it."""
    key = Ed25519PrivateKey.generate()
    challenge = client.get("/identity/register-challenge").json()["challenge"]
    return {
        "public_key": key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex(),
        "challenge": challenge,
        "signature": base64.urlsafe_b64encode(key.sign(challenge.encode())).rstrip(b"=").decode(),
        "pow_nonce": keyless_register.solve_pow(keyless_register.pow_seed(challenge)),
    }


class Route:
    def __init__(self, name, client, anchored, minted):
        self.name, self.client = name, client
        self.anchored, self.minted = anchored, minted
        self.agent = f"ff-{uuid.uuid4().hex[:8]}/1.0"

    def send(self, fields):
        body = dict(fields)
        if self.name in NAME_FIELD:
            body.setdefault(NAME_FIELD[self.name], f"ff-{uuid.uuid4().hex[:6]}")
        if self.name == "register-pop":
            body.update(_proof(self.client))
        # json.dumps, not json=: it escapes a lone surrogate instead of failing.
        return self.client.post(f"/identity/{self.name}", content=json.dumps(body),
                                headers={"Content-Type": "application/json",
                                         "User-Agent": self.agent})


@pytest.fixture(params=ROUTES)
def route(request, monkeypatch):
    client = request.getfixturevalue(
        "usage_env" if request.param == "register-usage" else "env")[-1]
    anchored, minted = [], []

    async def archive(*a, **k):
        return None

    async def anchor(*a, **k):
        anchored.append(a)
        return "0x" + "ab" * 32

    def mint(did):
        minted.append(did)
        return {"agent_id": None, "tx_hash": None, "status": "recorded"}

    monkeypatch.setattr(m._vc_archive, "archive", archive)
    monkeypatch.setattr(m, "anchor_to_base", anchor)
    monkeypatch.setattr(erc8004, "register_onchain_agent", mint)
    return Route(request.param, client, anchored, minted)


# --- the finding -------------------------------------------------------------

def test_the_answer_names_the_unknown_fields(route):
    r = route.send({"chain_mode": "none", "region": "CN"})
    assert r.status_code == 200, r.text
    assert r.json().get("ignored_fields") == ["chain_mode", "region"]


def test_an_agent_that_asked_for_no_chain_is_anchored_and_told_so(route):
    """The consequence: the routes with an anchor write it regardless."""
    r = route.send({"chain_mode": "none"})
    assert r.status_code == 200, r.text
    assert len(route.anchored) == (0 if route.name == "register-usage" else 1)
    assert len(route.minted) == (1 if route.name == ERC8004 else 0)
    assert r.json().get("ignored_fields") == ["chain_mode"]


@pytest.mark.parametrize("route", ["register-usage"], indirect=True)
def test_the_repeat_call_names_them_too(route):
    assert route.send({}).status_code == 200
    r = route.send({"region": "CN"})
    assert r.status_code == 409, r.text
    assert r.json().get("ignored_fields") == ["region"]


def test_names_only_never_the_value(route):
    r = route.send({"private_key": "value-that-stays-out"})
    assert r.status_code == 200, r.text
    assert r.json().get("ignored_fields") == ["private_key"]
    assert "value-that-stays-out" not in r.text


# --- callers from before the change ------------------------------------------

def test_a_call_with_known_fields_only_gets_the_same_keys(route):
    r = route.send({"platform": "base", "description": "d", "wallet_address": "0x" + "1" * 40}
                   if route.name == ERC8004 else {"source": "mcp"})
    assert r.status_code == 200, r.text
    assert set(r.json()) == OLD_KEYS[route.name]


def test_a_caller_that_always_sent_an_unknown_field_keeps_every_key(route):
    """A caller may have sent `name` to /identity/register for months, a field
    the route does not have. It is still 200, and the new key is the only
    difference."""
    unknown = "display_name" if route.name == ERC8004 else "name"
    r = route.send({unknown: "Scout"})
    assert r.status_code == 200, r.text
    assert set(r.json()) - {"ignored_fields"} == OLD_KEYS[route.name]


@pytest.mark.parametrize("route", ["register-usage"], indirect=True)
@pytest.mark.parametrize("content", [None, b"{}"])
def test_an_empty_call_gets_the_same_keys(route, content):
    r = route.client.post("/identity/register-usage", content=content,
                          headers={"User-Agent": route.agent,
                                   "Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    assert set(r.json()) == OLD_KEYS["register-usage"]


class _ExtraField:
    """The client's HTTP object, with a field the route does not know."""

    def __init__(self, http, extra):
        self.http, self.extra = http, extra

    def get(self, path):
        return self.http.get(path)

    def post(self, path, json, headers):
        return self.http.post(path, json={**json, **self.extra}, headers=headers)


@pytest.mark.parametrize("route", ["register-pop"], indirect=True)
@pytest.mark.parametrize("extra", [{}, {"chain_mode": "none"}])
def test_the_published_sdk_client_still_registers(route, extra):
    """moltrust-enforce knows nothing of `ignored_fields` and reads the DID."""
    spec = importlib.util.spec_from_file_location(
        "ff_autoregister",
        ROOT / "sdk" / "python" / "src" / "moltrust_enforce" / "autoregister.py")
    sdk = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = sdk  # its dataclass looks its own module up
    try:
        spec.loader.exec_module(sdk)
        entry = sdk._register(_ExtraField(route.client, extra), "0.0.0-test")
    finally:
        del sys.modules[spec.name]
    assert entry["did"].startswith("did:moltrust:")


def test_a_wrong_known_field_is_still_a_422(route):
    known = "platform" if route.name == ERC8004 else "source"
    r = route.send({known: "x" * 65, "region": "CN"})
    assert r.status_code == 422, r.text


# --- hostile names -----------------------------------------------------------

def test_a_name_that_is_not_utf8_does_not_cost_the_answer(route):
    """A lone surrogate is valid JSON input and cannot be encoded on the way
    out. The agent exists by then, and on register-usage the key would be lost."""
    r = route.send({"\ud800": 1})
    assert r.status_code == 200, r.text
    assert r.json().get("ignored_fields") == ["\\ud800"]


def test_the_echo_is_bounded_and_says_so(route):
    r = route.send({"x" * 5000: 1, **{f"f{i}": 1 for i in range(39)}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("ignored_fields") == ["x" * 64 + "…"] + [f"f{i}" for i in range(31)]
    assert body["ignored_fields_total"] == 40
