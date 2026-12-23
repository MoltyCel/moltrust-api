"""The schema of the real app names no admin or internal route (ops FIX-ASVS-7).

ASVS V13.4.5. On 23.12.2026 /openapi.json and /docs of api.moltrust.ch listed
38 paths under /admin with their parameters, five more with /admin/ inside the
path, and admin-key routes such as POST /swarm/seed and POST /violation/record.
No database: the schema is generated from the registered routes.
"""
import pytest
from fastapi.testclient import TestClient

import app.main as main

# Admin-only routes under a public prefix: without the admin key every caller
# is refused, so they are no part of the public contract.
ADMIN_KEY_ONLY = [
    ("get", "/agents/inactive"),
    ("post", "/identity/register-batch"),
    ("delete", "/identity/spiffe/bind/{spiffe_uri}"),
    ("post", "/identity/unrevoke/{did}"),
    ("post", "/music/credential/{credential_id}/revoke"),
    ("post", "/swarm/seed"),
    ("post", "/violation/record"),
    ("post", "/violation/{record_id}/reverse"),
]


def _served_paths() -> dict:
    # No `with`: the lifespan opens the database pool, the schema needs none.
    r = TestClient(main.app).get("/openapi.json")
    assert r.status_code == 200
    return r.json()["paths"]


def test_no_path_under_admin():
    under_admin = sorted(p for p in _served_paths() if p.startswith("/admin"))
    assert len(under_admin) == 0, f"{len(under_admin)} paths: {under_admin}"


def test_no_admin_or_internal_segment_anywhere():
    found = sorted(p for p in _served_paths()
                   if {"admin", "internal", "test-harness"} & set(p.split("/")))
    assert found == []


@pytest.mark.parametrize("method,path", ADMIN_KEY_ONLY)
def test_admin_key_route_is_not_listed(method, path):
    assert method not in _served_paths().get(path, {})


def test_identity_index_names_no_admin_route():
    # GET /identity builds its list from the schema.
    named = {(m.lower(), e["path"])
             for e in TestClient(main.app).get("/identity").json()["endpoints"]
             for m in e["methods"]}
    assert named and not named & set(ADMIN_KEY_ONLY)


def test_the_routes_themselves_still_answer():
    """Hidden from the schema, not removed: a call without a login is refused."""
    client = TestClient(main.app)
    for path in ("/admin/me", "/admin/usage", "/admin/billing/referrals",
                 "/admin/evidence/meter"):
        assert client.get(path).status_code == 401, path
    # 503 where RESELLER_ADMIN_TOTP_KEY is not set: refused before the login.
    assert client.get("/admin/reseller/list").status_code in (401, 503)
    assert client.get("/agents/inactive").status_code == 403


def test_public_routes_stay_listed():
    paths = _served_paths()
    for method, path in [("get", "/identity/verify/{did}"),
                         ("post", "/identity/revoke/{did}"),
                         ("get", "/violation/{record_id}"),
                         ("get", "/swarm/stats"),
                         ("get", "/identity/spiffe/{spiffe_uri}"),
                         ("post", "/evidence/charge"),
                         ("post", "/reseller/login")]:
        assert method in paths.get(path, {}), (method, path)
