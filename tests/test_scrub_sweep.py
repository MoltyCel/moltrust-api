"""SCRUB-SWEEP (ops, 13.11.2026): no public route hands out a random base64
value that scrub_secrets() can partly redact.

The 40-character AWS pattern in SENSITIVE_PATTERNS matched any run of 40
base64 characters between two non-alphanumerics, which random base64url values
produce by chance (about 1.7 % of 43-character tags, 2.9 % of 86-character
signatures), until ops OPENAPI-FILTER-1209 tightened its borders. Third case of this class after AR-1024 and the session tokens
(tests/test_session_tokens_survive_scrub.py). Routes found by the sweep:

- GET /auth/github: `redirect_url` carried token_urlsafe(32) as state (now hex).
- subject-binding challenge: `nonce` ended in a 43-character base64url HMAC
  tag (now 64 hex).
- GET /trust-score: `registry_signature`, 86 base64url characters, a public
  detached signature (now exempt by name, like `signature`).
"""
import base64
import random
import re
import secrets
from pathlib import Path

from app.main import _KNOWN_PUBLIC_CREDENTIAL_FIELDS, scrub_secrets
from app.enforcement import subject_binding as sb

ROOT = Path(__file__).resolve().parents[1]
N = 5000


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def test_negative_control_forty_characters_on_their_own_are_redacted():
    """Without this the tests below would pass against a scrubber that
    redacts nothing."""
    assert all(scrub_secrets({"x": secrets.token_hex(20)}) == {"x": "[REDACTED]"}
               for _ in range(N))


def test_random_base64url_is_never_redacted():
    """The seed is fixed: about two draws in a million look like an API key and are redacted,
    so fresh ones made this red in 1 % of the runs (ops FIX-TEST-ZUFALL-FILTER-1223)."""
    rng = random.Random(1209)
    for _ in range(N):
        tag = _b64u(rng.getrandbits(256).to_bytes(32, "big"))
        assert scrub_secrets({"x": tag}) == {"x": tag}


# The draw that made CI run 51434231673 (23.12.2026) red: "sk-" and 30 letters or digits, the
# form of an API key.
UNLUCKY = ("sk-" + "YlR1fK2f4VfwlGzEEjw1BlZyklxT7I", "-bPW-XM7D0")


def test_an_unlucky_draw_does_not_fail_the_test_above(monkeypatch):
    raw = base64.urlsafe_b64decode("".join(UNLUCKY) + "=")
    monkeypatch.setattr(secrets, "token_bytes", lambda n=None: raw)
    test_random_base64url_is_never_redacted()


def test_a_value_in_the_form_of_an_api_key_is_still_redacted():
    """The filter cannot tell such a draw from a key and keeps the key safe."""
    key, rest = UNLUCKY
    assert scrub_secrets({"x": key + rest}) == {"x": "[REDACTED]" + rest}
    assert scrub_secrets({"x": key}) == {"x": "[REDACTED]"}


def test_the_challenge_nonce_is_never_redacted():
    for _ in range(N):
        ch = sb.issue_challenge("urn:aae:probe")
        assert scrub_secrets(ch) == ch
        assert sb._NONCE_RE.match(ch["nonce"])


def test_a_challenge_nonce_verifies_after_the_format_change():
    ch = sb.issue_challenge("urn:aae:probe")
    exp = sb._check_nonce_origin(ch["nonce"], ch["aud"], ch["aae_id"], ch["expires_at"] - 10)
    assert exp == ch["expires_at"]


def test_the_registry_signature_is_exempt_by_name():
    assert "registry_signature" in _KNOWN_PUBLIC_CREDENTIAL_FIELDS
    for _ in range(N):
        sig = _b64u(secrets.token_bytes(64))
        assert scrub_secrets({"registry_signature": sig}) == {"registry_signature": sig}


def test_the_github_redirect_url_is_never_redacted():
    """State and PKCE challenge travel in the body (app/oauth_flow.py)."""
    from app.oauth_flow import Flow, new_verifier
    for _ in range(N):
        flow = Flow(state=secrets.token_hex(32), cookie="", verifier=new_verifier(),
                    session_ref=None, started=0.0)
        url = ("https://github.com/login/oauth/authorize?client_id=x&scope=read:user"
               f"&state={flow.state}&code_challenge={flow.challenge}&code_challenge_method=S256")
        assert scrub_secrets({"redirect_url": url}) == {"redirect_url": url}
