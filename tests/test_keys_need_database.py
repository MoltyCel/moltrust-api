"""Without the database no key is refused as wrong and none is handed out
(ops FIX-SCHLUESSEL-503-1225).

The API compares a key with the ones it read from the database at its start. When
that read had failed, every customer key got 403 "Invalid API key", and
POST /auth/signup answered with a key that was stored nowhere. Both say 503 now.
The same with an API process of its own: tests/test_start_without_database.py.
"""
import httpx
import pytest

import app.main as m

ADMIN = "test-admin-key"
# Every route that hands out an API key; tests/test_check_keys_need_database.py
# compares this list with the routes in app/.
ISSUING = {
    "/auth/signup": {"email": "tc-no-database@test.local"},
    "/auth/signup-did": {"public_key": "469c5b9f3a3cf1295cd33bddbcb40fc03ad8e163f443218fac4fadf0951ee65f",
                         "challenge": "c", "signature": "s", "pow_nonce": "1"},
    "/auth/reviewer-access/claim": {"code": "0" * 64},
    "/identity/register-usage": {},
    "/identity/register-batch": {"agents": [{"external_did": "did:web:example.com", "label": "tc"}],
                                 "external_system": "generic"},
}
CHECKS = pytest.mark.parametrize("check, refusal", [(m.verify_api_key, 403), (m._api_key_auth, 401)])


@pytest.fixture
def not_loaded(monkeypatch):
    """The state after a start that could not read the keys."""
    monkeypatch.setattr(m, "API_KEY_DIGESTS", set())
    monkeypatch.setattr(m, "_api_keys_loaded", False, raising=False)


@pytest.mark.parametrize("path", ISSUING)
async def test_no_key_is_issued_without_a_database(monkeypatch, path):
    monkeypatch.setattr(m, "db_pool", None)
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)
    monkeypatch.setenv("ADMIN_KEY", ADMIN)
    transport = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post(path, json=ISSUING[path], headers={"X-Admin-Key": ADMIN})
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": "Database unavailable"}


@CHECKS
def test_a_key_is_not_called_wrong_while_the_keys_are_not_loaded(not_loaded, check, refusal):
    with pytest.raises(m.HTTPException) as e:
        check("mt_of_a_customer")
    assert e.value.status_code == 503
    assert "not loaded" in e.value.detail and "Invalid" not in e.value.detail
    assert e.value.headers == {"Retry-After": str(m.DB_RETRY_SECONDS)}


@CHECKS
def test_what_can_be_decided_without_the_keys_is_decided(not_loaded, monkeypatch, check, refusal):
    """A key from the environment is known; one that is too long never was one."""
    monkeypatch.setattr(m, "API_KEYS", {"mt_from_the_environment"})
    check("mt_from_the_environment")
    with pytest.raises(m.HTTPException) as e:
        check("x" * 129)
    assert e.value.status_code == refusal


@CHECKS
def test_an_unknown_key_is_refused_once_the_keys_are_loaded(monkeypatch, check, refusal):
    monkeypatch.setattr(m, "_api_keys_loaded", True, raising=False)
    with pytest.raises(m.HTTPException) as e:
        check("mt_unknown")
    assert (e.value.status_code, e.value.detail) == (refusal, "Invalid API key")
