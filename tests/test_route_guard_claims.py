"""A route whose description says admin, owner or internal has a check in its code.

For every route of the app, the description (docstring, summary, description)
is read for a statement that the route is for admins, for the owner of a DID,
or internal (scripts/route_guards.claims_guard). Each such route has to show a
check in its handler, in a helper the handler calls, or in a dependency it
declares (scripts/route_guards.has_check). A route that claims one and has
none fails this test.

PENDING_OWNERSHIP_CHECK holds the routes pending an ownership check. It is
also checked in the other direction: an entry whose route is gone, or that has
a check now, fails as stale, so the list only shrinks.
"""
import pytest

from scripts import route_guards

# Entries leave this list when their fix is merged; the list should be empty eventually.
PENDING_OWNERSHIP_CHECK = frozenset({
    "POST /identity/bridge-simple",
    "POST /identity/agent-type/{did}",
    "POST /identity/erc8004/register",
    "GET /sports/predictions/history/{did}",
    "PATCH /sports/fantasy/lineups/settle/{commitment_hash}",
    "GET /sports/fantasy/history/{did}",
    "POST /identity/spiffe/bind",
    "POST /test-harness/endorse",
})


@pytest.fixture(scope="module")
def routes():
    from app.main import app
    return {f"{m} {p}": r for m, p, r in route_guards.api_routes(app)}


def test_every_claimed_guard_has_a_check(routes):
    missing = sorted(
        name for name, r in routes.items()
        if name not in PENDING_OWNERSHIP_CHECK
        and route_guards.claims_guard(route_guards.claim_text(r))
        and not route_guards.has_check(r))
    assert not missing, (
        "routes whose description claims an admin, owner or internal guard "
        f"without a check in the code: {missing}")


def test_pending_entries_are_not_stale(routes):
    gone = sorted(n for n in PENDING_OWNERSHIP_CHECK if n not in routes)
    checked = sorted(n for n in PENDING_OWNERSHIP_CHECK
                     if n in routes and route_guards.has_check(routes[n]))
    assert not gone, f"listed routes that no longer exist, remove them: {gone}"
    assert not checked, f"listed routes that have a check now, remove them: {checked}"


# --------------------------------------------------------------------------
# The detector itself: claims, negations, checks.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Admin: settle a lineup.",
    "Admin endpoint: manually settle.",
    "Reinstate a revoked agent. Admin only.",
    "Admin-only. Returns inactive agents.",
    "Aggregated caller list. Admin auth.",
    "Revoke a credential. Requires X-Admin-Key.",
    "Register a seed agent. Requires ADMIN_KEY header.",
    "Configure delegation. Admin or agent owner.",
    "Only the agent's own owner can call this.",
    "Owner-only.",
    "Internal: used by the cron.",
    "Internal only.",
    "For internal use.",
])
def test_claim_is_recognised(text):
    assert route_guards.claims_guard(text)


@pytest.mark.parametrize("text", [
    "No admin key required.",
    "Works without an admin key.",
    "This is not owner-only.",
    "Never needs admin access.",
    "Discovery panel for the admin dashboard.",
    "Internal, partner and test registrations are held out.",
    "Glama connector ownership.",
    "Exposes only the fields the penalty depends on.",
    "",
])
def test_non_claim_is_ignored(text):
    assert not route_guards.claims_guard(text)


def _route(app, method, path):
    return next(r for m, p, r in route_guards.api_routes(app) if (m, p) == (method, path))


def _toy_app():
    import os
    import secrets
    from fastapi import FastAPI, HTTPException, Request

    async def resolve_did_from_api_key(conn, key):  # noqa: ARG001 - shape only
        return None

    app = FastAPI()

    @app.post("/owner/{did}")
    async def owner(request: Request, did: str):
        caller = await resolve_did_from_api_key(None, "k")
        if caller != did:
            raise HTTPException(403, "no")

    @app.post("/resolved-not-compared/{did}")
    async def resolved_not_compared(did: str):
        caller = await resolve_did_from_api_key(None, "k")
        if caller == did:
            return {"same": True}
        raise HTTPException(409, "conflict")

    @app.post("/admin-key")
    async def admin_key(request: Request):
        given = request.headers.get("x-admin-key", "")
        if not secrets.compare_digest(given, os.environ.get("ADMIN_KEY", "")):
            raise HTTPException(403, "no")

    @app.post("/nothing/{did}")
    async def nothing(did: str):
        return {"did": did}

    return app


def test_detector_sees_checks_and_their_absence():
    app = _toy_app()
    assert route_guards.has_check(_route(app, "POST", "/owner/{did}"))
    assert route_guards.owner_checks(_route(app, "POST", "/owner/{did}"))
    assert route_guards.has_check(_route(app, "POST", "/admin-key"))
    # A comparison that does not lead to 401/403 is not a check.
    assert not route_guards.has_check(_route(app, "POST", "/resolved-not-compared/{did}"))
    assert not route_guards.has_check(_route(app, "POST", "/nothing/{did}"))
