"""The response filter changes no answer that holds no secret, and still takes the secrets
out (ops OPENAPI-FILTER-1209).

Two findings of FILTER-SCAN-1209 (09.12.2026): /openapi.json was served with "#[REDACTED]"
in place of schema references, and a random base64 field was cut with a probability that
grows with its length, from 1.8 % for a 32-byte tag in base64url to 98.5 % for an ML-DSA-65
signature in base64. Everything here goes through the HTTP middleware, where it happened.
"""
import base64
import copy
import importlib.util
import json
import pathlib
import random

import fastapi
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import moltguard_discovery
from tests.test_openapi_guard import GUARD_SPEC

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_openapi_refs", ROOT / "scripts" / "check_openapi_refs.py")
refs_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(refs_check)


@pytest.fixture(scope="module")
def through_filter():
    """What a caller gets when a route answers with this JSON."""
    app, box = fastapi.FastAPI(), {}
    app.middleware("http")(main.content_filter_middleware)

    @app.get("/x")
    def _x():
        return box["answer"]

    client = TestClient(app)

    def send(answer):
        box["answer"] = answer
        r = client.get("/x")
        assert r.status_code == 200
        return r.json()
    return send


# ── /openapi.json ────────────────────────────────────────────────────────────

def test_the_served_openapi_document_is_whole(monkeypatch):
    spec = copy.deepcopy(GUARD_SPEC)
    # Twenty characters with the prefix Guard, like GuardPaymentRequired in production.
    spec["components"]["schemas"]["PaymentRequired"] = {"type": "object"}
    spec["paths"]["/api/molcheck/check"]["post"]["responses"]["402"] = {
        "description": "Payment required", "content": {"application/json": {
            "schema": {"$ref": "#/components/schemas/PaymentRequired"}}}}
    monkeypatch.setattr(moltguard_discovery, "_cache", spec)
    r = TestClient(main.app).get("/openapi.json")
    assert r.status_code == 200
    assert "GuardPaymentRequired" in r.json()["components"]["schemas"]
    assert refs_check.check(r.json()) == []
    assert r.json() == json.loads(json.dumps(main.app.openapi()))


def test_a_schema_name_of_any_length_keeps_its_reference(through_filter):
    names = ["N" * n for n in range(1, 80)]
    doc = {"refs": [{"$ref": f"#/components/schemas/{n}"} for n in names],
           "mapping": {str(len(n)): f"#/components/schemas/{n}" for n in names}}
    assert through_filter(doc) == doc


# ── base64 fields ────────────────────────────────────────────────────────────

def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


@pytest.mark.parametrize("encode", [base64.b64encode, _b64url], ids=["base64", "base64url"])
@pytest.mark.parametrize("size", [32, 64, 256, 2592, 3309])
def test_a_base64_field_is_left_alone(through_filter, size, encode):
    """The lengths of FILTER-SCAN-1209. 2592 bytes are an ML-DSA-87 key, 3309 an ML-DSA-65
    signature. The seed is fixed, and before the fix every case here was red."""
    rng = random.Random(1209)
    doc = {f"field_{i}": encode(rng.getrandbits(8 * size).to_bytes(size, "big")).decode()
           for i in range(400)}
    out = through_filter(doc)
    cut = [k for k in doc if out[k] != doc[k]]
    assert cut == [], f"{len(cut)} of {len(doc)} fields changed"


# ── secrets ──────────────────────────────────────────────────────────────────

# Made up, each in the format of its issuer. The AWS one has 40 characters with / and +.
AWS = "wJa1rXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
SECRETS = {
    "aws": AWS,
    "aws-id": "AKIA" + "Q2W3E4R5T6Y7U8I9",
    "anthropic": "sk-ant-api03-" + "a1B2_-" * 12,
    "openai": "sk-" + "a1B2c3D4" * 6,
    "openai-project": "sk-proj-" + "a1B2_-" * 12,
    "github": "ghp_" + "A1b2C3d4E5f6" * 3,
    "stripe": "sk_live_" + "9aB8" * 6,
    "stripe-webhook": "whsec_" + "9aB8" * 8,
    "xprv": "xprv" + "9s21ZrQH14" * 10,
    "jwt": "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiJ4In0" + ".c2lnbmF0dXJl",
}
# What stands before and after the secret.
AROUND = [("", ""), ("Bearer ", ""), ("KEY=", ""), ("KEY=", ";"), ("the key is ", "."),
          ('{"key": "', '"}'), ("'", "'"), ("https://api.example/x?key=", "&y=1"),
          ("https://user:", "@example.org/"), ("a:", "\n"), ("(", ")")]


def test_the_made_up_aws_key_has_the_length_of_one():
    assert len(AWS) == 40


@pytest.mark.parametrize("around", AROUND)
@pytest.mark.parametrize("name", SECRETS)
def test_a_secret_is_still_taken_out(through_filter, name, around):
    text = around[0] + SECRETS[name] + around[1]
    out = through_filter({"detail": text, "nested": [{"error": text}]})
    for got in (out["detail"], out["nested"][0]["error"]):
        assert "[REDACTED]" in got and SECRETS[name] not in got


def test_a_secret_next_to_a_reference_is_taken_out(through_filter):
    """Exempt is a reference that is the whole string, not a text that contains one."""
    out = through_filter({"$ref": f"#/components/schemas/X {AWS}", "default": AWS})
    assert AWS not in json.dumps(out) and out["default"] == "[REDACTED]"


@pytest.mark.parametrize("name", ["openai", "github", "aws"])
def test_a_secret_under_ref_is_taken_out(through_filter, name):
    """The name $ref alone lets nothing through."""
    assert through_filter({"$ref": SECRETS[name]}) == {"$ref": "[REDACTED]"}
