"""A register-pop challenge reaches the caller intact (ops REG-CHALLENGE).

POST /identity/register-pop refused a challenge fetched a moment earlier with
"invalid challenge: bad challenge signature" — one of three parallel
registrations on 06.11.2026. Not a second worker and not the secret: the
response of GET /identity/register-challenge passes scrub_secrets() like every
JSON response, and its 40-character AWS pattern matched inside the base64url
HMAC tag about 1.9 % of the time. The caller got `<rand>.<exp>.<...>[REDACTED]`,
signed it faithfully, and the server could not recompute the tag.

The tag is hex now; hex cannot form a 40-character run bounded by non-base64
characters, and it has no "sk-" either. Same lesson as
tests/test_session_tokens_survive_scrub.py.
"""
import base64
import hashlib
import hmac
import random

import pytest
from fastapi.testclient import TestClient

import app.keyless_register as kr
import app.main as m
from app.main import scrub_secrets

ROUNDS = 5000  # at the old rate about 94 redacted challenges, never zero


def test_a_challenge_is_never_redacted_and_still_verifies():
    for _ in range(ROUNDS):
        ch = kr.make_challenge()["challenge"]
        out = scrub_secrets({"challenge": ch})["challenge"]
        assert out == ch
        assert kr.verify_challenge(out) == (True, "")


def test_the_old_tag_encoding_would_arrive_too():
    """Since ops OPENAPI-FILTER-1209 the filter leaves a longer base64 run alone. The seed
    is fixed: about two tags in a million look like an API key and are redacted, so fresh
    draws made this red in 1 % of the runs (ops FIX-TEST-ZUFALL-1223)."""
    rng = random.Random(1209)
    for _ in range(ROUNDS):
        raw = rng.getrandbits(256).to_bytes(32, "big")
        old = (f"{rng.getrandbits(128):032x}.1798053059."
               + base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii"))
        assert scrub_secrets({"challenge": old}) == {"challenge": old}


# With POP_CHALLENGE_SECRET "fixed-draw" the old tag of each body has the form of an API
# key, "sk-" and 20 letters or digits. Found among 20,000,000 bodies, 38 of them like this.
UNLUCKY = {
    "000000000000000000000000000b8d42.1798053059":
        ("sk-" + "D7GG2Pu28FFq3TzpXAZk", "-VM9bNXNyQ8Jdg4HSm08"),
    "0000000000000000000000000013aaed.1798053059":
        ("sk-" + "T8eusGl13Rt1uFiCrhk0LrqbwNSoJsKIOkUC8bl8", ""),
}


@pytest.mark.parametrize("body", UNLUCKY)
def test_an_unlucky_challenge_does_not_fail_the_test_above(monkeypatch, body):
    """CI run 51413493939 (23.12.2026) was red because one of its draws was like this."""
    monkeypatch.setenv("POP_CHALLENGE_SECRET", "fixed-draw")
    raw = hmac.new(kr._secret(), body.encode("ascii"), hashlib.sha256).digest()
    assert base64.urlsafe_b64encode(raw).decode() == "".join(UNLUCKY[body]) + "="
    monkeypatch.setattr(kr, "make_challenge", lambda: {"challenge": f"{body}.{kr._tag(body)}"})
    test_the_old_tag_encoding_would_arrive_too()


@pytest.mark.parametrize("body", UNLUCKY)
def test_a_tag_in_the_form_of_an_api_key_is_still_taken_out(body):
    """The filter cannot tell such a tag from a key and keeps the key safe. Another reason
    why the tag is hex."""
    key, rest = UNLUCKY[body]
    assert scrub_secrets({"challenge": f"{body}.{key}{rest}"}) == {
        "challenge": f"{body}.[REDACTED]{rest}"}


def test_the_filter_is_on():
    """The negative case: without it the tests above would pass against a
    scrubber that redacts nothing."""
    assert scrub_secrets({"challenge": "aB3d" * 10}) == {"challenge": "[REDACTED]"}


def test_the_route_hands_out_challenges_that_verify(monkeypatch):
    """Through the HTTP middleware chain, where the redaction happened."""
    monkeypatch.setattr(m.limiter, "enabled", False)
    client = TestClient(m.app)
    for _ in range(300):
        r = client.get("/identity/register-challenge")
        assert r.status_code == 200
        doc = r.json()
        assert "[REDACTED]" not in doc["challenge"]
        assert kr.verify_challenge(doc["challenge"]) == (True, "")
        assert doc["pow"]["seed"] == kr.pow_seed(doc["challenge"])
