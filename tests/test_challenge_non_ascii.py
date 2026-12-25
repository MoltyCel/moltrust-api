"""A challenge or PoW nonce with a non-ASCII character is refused, not a 500
(ops FIX-CHALLENGE-ASCII-1225).

Reproduced live on 2026-12-25: `ä.1.a` and `a.1.ä` on /identity/register-pop
and /auth/signup-did answered 500 internal_error. verify_challenge encoded the
body as ASCII and handed the tag to hmac.compare_digest, which takes ASCII
strings only. verify_pow encoded the nonce the same way.

ROUTES holds a body for every caller of verify_challenge under app/. A new
caller fails the first test until it is listed here, and is then sent the same
challenges as the others. No database: a refused challenge must not reach it.
"""
import ast
import pathlib

import pytest
from fastapi.testclient import TestClient

import app.keyless_register as kr
import app.main as m

APP = pathlib.Path(__file__).resolve().parents[1] / "app"

_PROOF = {"public_key": "00" * 32, "signature": "AA"}
ROUTES = {
    "/identity/register-pop": {**_PROOF, "pow_nonce": "0", "display_name": "tc-ascii",
                               "platform": "test"},
    "/auth/signup-did": {**_PROOF, "pow_nonce": "0"},
    "/identity/first-key": {**_PROOF, "did": "did:moltrust:" + "0" * 16},
}

_GOOD_FORM = ["0" * 32, "9999999999", "0" * 64]
CHALLENGES = ["ä.1.a", "a.1.ä", "a.ä.a", "ä.ä.ä", "a.1.á", "a.١.a", "ä"] + [
    ".".join(_GOOD_FORM[:i] + [_GOOD_FORM[i][:-1] + "ä"] + _GOOD_FORM[i + 1:]) for i in range(3)]


def _callers() -> set[str]:
    """Route path, or file:function without a route, of every verify_challenge call in app/."""
    found = set()
    for path in sorted(APP.rglob("*.py")):
        for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not any(isinstance(n, ast.Call)
                       and getattr(n.func, "id", getattr(n.func, "attr", "")) == "verify_challenge"
                       for n in ast.walk(fn)):
                continue
            paths = [d.args[0].value for d in fn.decorator_list
                     if isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "post"]
            found.update(paths or [f"{path.name}:{fn.name}"])
    return found


class _NoPool:
    """Present, so no route stops at 503, and never to be used."""

    def acquire(self, *a, **k):
        raise AssertionError("a refused challenge reached the database")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(m, "db_pool", _NoPool())
    monkeypatch.setattr(m, "CREDITS_ENABLED", False)
    monkeypatch.setattr(m.limiter, "enabled", False)
    monkeypatch.setitem(m.app.dependency_overrides, m.verify_api_key, lambda: "mt_test_key")
    return TestClient(m.app, raise_server_exceptions=False)


def _names_the_challenge(r) -> bool:
    """The refusal is about the challenge, not about another field of the body."""
    detail = r.json()["detail"]
    if r.status_code == 422:
        return [e["loc"] for e in detail] == [["body", "challenge"]]
    return r.status_code == 400 and detail.lower().startswith("invalid challenge: ")


def test_every_caller_is_covered():
    assert _callers() == set(ROUTES)


@pytest.mark.parametrize("challenge", CHALLENGES, ids=ascii)
@pytest.mark.parametrize("route", ROUTES)
def test_a_non_ascii_challenge_is_refused(client, route, challenge):
    r = client.post(route, json={**ROUTES[route], "challenge": challenge})
    assert r.status_code in (400, 422), r.text
    assert _names_the_challenge(r), r.text


@pytest.mark.parametrize("challenge", CHALLENGES, ids=ascii)
def test_verify_challenge_refuses_it_itself(challenge):
    """For callers without a pattern of their own on the field."""
    assert kr.verify_challenge(challenge) == (False, "malformed challenge")


def test_an_issued_challenge_still_passes():
    assert kr.verify_challenge(kr.make_challenge()["challenge"]) == (True, "")


@pytest.mark.parametrize("route", [r for r in ROUTES if "pow_nonce" in ROUTES[r]])
def test_a_non_ascii_pow_nonce_is_refused(client, route):
    challenge = kr.make_challenge()["challenge"]
    r = client.post(route, json={**ROUTES[route], "challenge": challenge, "pow_nonce": "ä"})
    assert r.status_code == 400, r.text
    assert "pow_nonce" in r.json()["detail"]
