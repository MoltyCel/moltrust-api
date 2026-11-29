"""Every writing route that acts for a DID refuses a valid key of another agent.

The routes are found, not listed by hand: every POST/PUT/PATCH/DELETE route
that declares the owner dependency from app/authz.py, or whose handler makes
the owner check inline (scripts/route_guards.py), is collected from the app.
Each one needs a request in REQUESTS below; a route found without one fails
test_every_owner_checked_route_has_a_request, so a new owner-checked route
cannot go untested.

Each request names a DID owned by one agent and is sent with the key of another.
The answer has to be 403 with the route's owner-check detail. The detail is
part of the assertion so that a 403 from some earlier check (a signature, a
missing proof) does not count as the owner check holding.

Nothing here reaches a side effect: every request stops at the owner check.
"""
import datetime

import pytest

from scripts import route_guards

FUTURE = (datetime.datetime.now(datetime.timezone.utc)
          + datetime.timedelta(days=3)).isoformat().replace("+00:00", "Z")
PEM_PUBKEY = "0" * 64

# (METHOD, path template) -> (path params, body, owner-check detail).
# A body can be a callable(subject, caller) when it has to be built per run.
# In path and body, "{V}" is the DID of the subject agent and "{A}" the caller's own DID.
REQUESTS = {
    ("POST", "/reputation/rate"): (
        {}, {"from_did": "{V}", "to_did": "{A}", "score": 5},
        "from_did must match your authenticated agent DID"),
    ("POST", "/agents/{did:path}/operator"): (
        {"did": "{V}"}, {"operator_did": "{A}"},
        "Caller is not the agent owner"),
    ("POST", "/identity/bind"): (
        {}, lambda subject, caller: _signed_bind(subject),
        "API key does not own this DID"),
    ("POST", "/identity/bridge"): (
        {}, {"external_did": "did:web:example.com", "moltrust_did": "{V}",
             "wallet_address": "0x" + "1" * 40, "proof": "0x" + "2" * 130,
             "nonce": "n"},
        "API key does not own this MolTrust DID"),
    ("POST", "/identity/import-score"): (
        {}, {"moltrust_did": "{V}", "external_did": "did:web:example.com",
             "external_score": 0.5, "external_system": "generic"},
        "API key does not own this DID"),
    ("POST", "/credentials/issue"): (
        {}, {"subject_did": "{V}"},
        "Not authorized for this DID"),
    ("POST", "/credentials/track-record"): (
        {}, {"did": "{V}"},
        "API key does not own this DID"),
    ("POST", "/credentials/renew"): (
        {}, {"did": "{V}"},
        "API key does not own this DID"),
    ("POST", "/compliance/assess"): (
        {}, {"did": "{V}", "use_case": "test", "intended_purpose": "test"},
        "Not authorized for this DID"),
    ("POST", "/compliance/declaration"): (
        {}, {"subject_did": "{V}", "ai_system_name": "t", "ai_system_reference": "t",
             "provider_name": "t", "provider_address": "t", "place_of_issue": "t",
             "signatory_name": "t", "signatory_function": "t", "on_behalf_of": "t",
             "anchor": False},
        "Not authorized for this DID"),
    ("POST", "/compliance/incident"): (
        {}, {"did": "{V}", "category": "death"},
        "Not authorized for this DID"),
    ("POST", "/credits/transfer"): (
        {}, {"from_did": "{V}", "to_did": "{A}", "amount": 1},
        "API key does not own the source DID"),
    ("POST", "/credits/deposit"): (
        {}, {"tx_hash": "0x" + "3" * 64, "did": "{V}"},
        "API key does not own this DID"),
    ("POST", "/sports/predictions/commit"): (
        {}, {"agent_did": "{V}", "event_id": "test-owner-guard",
             "prediction": {"winner": "home"}, "event_start": FUTURE},
        "API key does not own this agent DID"),
    ("POST", "/sports/signals/register"): (
        {}, {"agent_did": "{V}", "provider_name": "test-owner-guard"},
        "API key does not own this agent DID"),
    ("POST", "/sports/fantasy/lineups/commit"): (
        {}, {"agent_did": "{V}", "contest_id": "test-owner-guard", "platform": "custom",
             "sport": "custom", "contest_start_iso": FUTURE, "lineup": {"qb": "x"}},
        "API key does not own this agent DID"),
    ("POST", "/identity/revoke"): (
        {}, {"did": "{V}"},
        "Not authorized to revoke this agent"),
    ("POST", "/identity/revoke/{did}"): (
        {"did": "{V}"}, {},
        "Not authorized to revoke this agent"),
    ("POST", "/identity/rotate-key"): (
        {}, {"did": "{V}", "new_public_key": PEM_PUBKEY, "signature": "00"},
        "Not authorized to rotate the key of this agent"),
    ("POST", "/delegation/configure"): (
        {}, {"did": "{V}", "delegation_permitted": True, "max_depth": 1},
        "Not authorized to configure delegation for this DID"),
    ("POST", "/delegation/create"): (
        {}, {"delegator_did": "{V}", "audience_did": "{A}",
             "capabilities": {"moltrust:/test": {"read": [{}]}}},
        "caller must be the delegator (or admin)"),
    ("POST", "/music/credential/issue"): (
        {}, {"agent_did": "{V}", "tool": "t", "human_oversight": "true", "rights": "t",
             "track_title": "t"},
        "Not authorized for this DID"),
}

# Owner-checked routes whose subject is not a DID in path or body: the owner
# is read from a stored record that the path names.
NOT_A_DID_SUBJECT = {
    ("PATCH", "/sports/predictions/settle/{commitment_hash}"),
}


def _signed_bind(did: str) -> dict:
    """A bind request that passes the nonce and the wallet signature, so the
    owner check is what answers. The wallet is a throwaway key."""
    from eth_account import Account
    from eth_account.messages import encode_defunct
    import app.main as m
    acct = Account.create()
    chain = m.WalletBindRequest.model_fields["wallet_chain"].default
    nonce = m._generate_nonce(did)
    message = (f"MolTrust DID Binding\nDID: {did}\nWallet: {acct.address}\n"
               f"Nonce: {nonce}\nChain: {chain}")
    sig = Account.sign_message(encode_defunct(text=message), acct.key).signature.hex()
    return {"did": did, "wallet_address": acct.address, "wallet_chain": chain,
            "wallet_signature": sig if sig.startswith("0x") else "0x" + sig,
            "nonce": nonce}


def _owner_checked_routes():
    from app.main import app
    return sorted(
        (m, p) for m, p, r in route_guards.api_routes(app)
        if m in route_guards.WRITE_METHODS
        and (route_guards.uses_owner_guard(r) or route_guards.owner_checks(r)))


def _fill(value, subject, caller):
    if isinstance(value, str):
        return value.replace("{V}", subject).replace("{A}", caller)
    if isinstance(value, dict):
        return {k: _fill(v, subject, caller) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, subject, caller) for v in value]
    return value


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False, raising=False)


def test_every_owner_checked_route_has_a_request():
    found = set(_owner_checked_routes()) - NOT_A_DID_SUBJECT
    missing = sorted(found - set(REQUESTS))
    stale = sorted(set(REQUESTS) - found)
    assert not missing, f"owner-checked routes without a request in REQUESTS: {missing}"
    assert not stale, f"REQUESTS entries that are no longer owner-checked routes: {stale}"


def test_the_owner_dependency_is_found():
    """The collector sees the dependency: both revoke routes and
    /delegation/configure use it."""
    from app.main import app
    with_dep = {(m, p) for m, p, r in route_guards.api_routes(app)
                if route_guards.uses_owner_guard(r)}
    assert {("POST", "/identity/revoke"), ("POST", "/identity/revoke/{did}"),
            ("POST", "/delegation/configure")} <= with_dep


@pytest.mark.parametrize("method,path", sorted(REQUESTS), ids=lambda x: str(x))
async def test_foreign_key_is_refused(method, path, async_client, credit_test_agent):
    subject, _ = await credit_test_agent(balance=1000)
    caller, caller_key = await credit_test_agent(balance=1000)
    params, body, detail = REQUESTS[(method, path)]
    if callable(body):
        body = body(subject, caller)
    url = path
    for name, value in params.items():
        url = url.replace("{" + name + ":path}", _fill(value, subject, caller))
        url = url.replace("{" + name + "}", _fill(value, subject, caller))
    resp = await async_client.request(
        method, url, json=_fill(body, subject, caller),
        headers={"X-API-Key": caller_key})
    assert resp.status_code == 403, (
        f"{method} {path}: expected 403 for a foreign key, got "
        f"{resp.status_code} {resp.text[:300]}")
    assert detail in resp.text, (
        f"{method} {path}: 403 did not come from the owner check: {resp.text[:300]}")


def test_covered_route_count():
    covered = len(REQUESTS)
    found = len(set(_owner_checked_routes()) - NOT_A_DID_SUBJECT)
    print(f"\nowner-guard routes covered with a foreign key: {covered} of {found}")
    assert covered == found
