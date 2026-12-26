"""Session tokens reach the caller intact.

Every JSON response passes scrub_secrets() (app/main.py), which replaces what
looks like a leaked secret with "[REDACTED]". One of its patterns is a run of
exactly 40 base64 characters. A secrets.token_urlsafe(32) value contains such
a run about 1.8 % of the time, and until ops OPENAPI-FILTER-1209 it was cut, so roughly one admin login, reseller login or
reseller-admin elevation in fifty handed out a token with "[REDACTED]" in the
middle that matched no session. It showed up as an intermittent 401 in
tests/test_reseller_admin.py, and tests/test_reseller_portal.py had grown a
retry for "a corrupted response yields a short one".

The issuers now use token_hex(32): 256 bits as before, and no hex string can
match the 40-character pattern or the "sk-" one.
"""
import base64
import random
import re
import secrets
from pathlib import Path

from app.main import scrub_secrets

ROOT = Path(__file__).resolve().parents[1]
ISSUERS = ("app/admin_auth.py", "app/reseller.py", "app/reseller_admin.py")


def test_a_hex_token_is_never_redacted():
    for _ in range(5000):
        tok = secrets.token_hex(32)
        assert scrub_secrets({"token": tok}) == {"token": tok}


def test_a_start_password_is_never_redacted():
    from app.password_policy import new_start_password
    for _ in range(5000):
        shown = {"start_password": new_start_password()}
        assert scrub_secrets(dict(shown)) == shown


def test_the_old_format_would_arrive_too():
    """What secrets.token_urlsafe(32) returns, from a fixed seed: about two draws in a million
    look like an API key and are redacted, so fresh ones made this red in 1 % of the runs
    (ops FIX-TEST-ZUFALL-FILTER-1223)."""
    rng = random.Random(1223)
    for _ in range(5000):
        raw = rng.getrandbits(256).to_bytes(32, "big")
        tok = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
        assert scrub_secrets({"token": tok}) == {"token": tok}


# A 32-byte value whose base64url form is "sk-" and 20 letters or digits, the form of an API
# key. One of the 38 found among 20,000,000 (tests/test_register_challenge_survives_scrub.py).
UNLUCKY = ("sk-" + "D7GG2Pu28FFq3TzpXAZk", "-VM9bNXNyQ8Jdg4HSm08")


def test_an_unlucky_draw_does_not_fail_the_test_above(monkeypatch):
    monkeypatch.setattr(secrets, "token_urlsafe", lambda n=None: "".join(UNLUCKY))
    test_the_old_format_would_arrive_too()


def test_a_token_in_the_form_of_an_api_key_is_still_redacted():
    """The filter cannot tell such a token from a key and keeps the key safe. Another reason
    why the issuers use hex."""
    key, rest = UNLUCKY
    assert scrub_secrets({"token": key + rest}) == {"token": "[REDACTED]" + rest}


def test_the_filter_is_on():
    """The negative case: without it the tests above would pass against a
    scrubber that redacts nothing."""
    assert scrub_secrets({"token": "aB3d" * 10}) == {"token": "[REDACTED]"}


def test_the_session_issuers_use_hex():
    for rel in ISSUERS:
        src = (ROOT / rel).read_text()
        assert "secrets.token_hex(32)" in src, rel
        assert not re.search(r"token\s*=\s*secrets\.token_urlsafe", src), rel
