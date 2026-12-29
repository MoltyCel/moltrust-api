"""Both probes for scripts/check_revoked_did_issues_nothing.py, and the guard
in app/revocation_guard.py on its own, without a database.

The checker is the invariant docs/invariants/c-revoked-did-issues-nothing.yaml:
it is silent on the real app/main.py and reports a handler that lost its
guard, one that writes before asking, and a route that disappeared. The guard
refuses a revoked actor or party with the body did_revoked_refusal has always
returned, answers 503 when the lookup fails, and passes a live DID.
"""
import asyncio
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


# ── the checker ─────────────────────────────────────────────────────────────

def test_silent_on_the_real_main():
    from scripts.check_revoked_did_issues_nothing import check
    source = (REPO / "app" / "main.py").read_text(encoding="utf-8")
    assert check(source) == []


_GUARDED = '''
@app.post("/x/issue")
async def issue(request):
    refused = await _revocation_guard.refusal(conn, did)
    if refused:
        return refused
    await conn.execute("INSERT")
'''

_UNGUARDED = '''
@app.post("/x/issue")
async def issue(request):
    await conn.execute("INSERT")
'''

_LATE = '''
@app.post("/x/issue")
async def issue(request):
    vc = issue_credential(did, "T", {})
    refused = await _revocation_guard.refusal(conn, did)
'''

_WRONG_OBJECT = '''
@app.post("/x/issue")
async def issue(request):
    refused = await something_else.refusal(conn, did)
    await conn.execute("INSERT")
'''


def test_a_guarded_route_is_silent():
    from scripts.check_revoked_did_issues_nothing import check
    assert check(_GUARDED, guarded=("/x/issue",)) == []


def test_a_route_without_the_guard_is_reported():
    from scripts.check_revoked_did_issues_nothing import check
    out = check(_UNGUARDED, guarded=("/x/issue",))
    assert len(out) == 1 and "no revocation guard" in out[0]


def test_a_write_before_the_guard_is_reported():
    from scripts.check_revoked_did_issues_nothing import check
    out = check(_LATE, guarded=("/x/issue",))
    assert len(out) == 1 and "issue_credential" in out[0]


def test_a_same_named_call_elsewhere_is_not_the_guard():
    from scripts.check_revoked_did_issues_nothing import check
    out = check(_WRONG_OBJECT, guarded=("/x/issue",))
    assert len(out) == 1 and "no revocation guard" in out[0]


def test_a_missing_route_is_reported():
    from scripts.check_revoked_did_issues_nothing import check
    out = check(_GUARDED, guarded=("/x/issue", "/x/gone"))
    assert out == ["/x/gone: handler not found"]


def test_the_minimum_routes_are_in_the_list():
    from scripts.check_revoked_did_issues_nothing import GUARDED
    for path in ("/credentials/issue", "/credentials/renew", "/credentials/verify",
                 "/compliance/declaration", "/skill/interaction-proof",
                 "/skill/endorse", "/delegation/create"):
        assert path in GUARDED


# ── ops FIX-WIDERRUF-REST-1217: the remaining routes ────────────────────────

def test_the_remaining_routes_are_in_the_list():
    from scripts.check_revoked_did_issues_nothing import GUARDED, GUARDED_GET, REQUIRED_ROLES
    for path in ("/vc/aae/submit", "/vc/aae/evaluate", "/compliance/assess",
                 "/compliance/incident"):
        assert path in GUARDED
    assert "/music/verify/{credential_id}" in GUARDED_GET
    assert REQUIRED_ROLES["/vc/aae/evaluate"] == "issuer"


def test_the_bindings_and_the_receipt_are_in_the_list():
    """ops FIX-WIDERRUF-ANZEIGE-1223"""
    from scripts.check_revoked_did_issues_nothing import GUARDED, REQUIRED_ROLES
    for path in ("/identity/bind", "/identity/bridge", "/identity/bridge-simple",
                 "/identity/spiffe/bind", "/enforce/check-with-evidence"):
        assert path in GUARDED
    assert REQUIRED_ROLES["/identity/spiffe/bind"] == "subject"


_LATE_RECEIPT = '''
@app.post("/x/receipt")
async def receipt(request):
    response = _receipt.issue(req, signer, now)
    refused = await _revocation_guard.refuse_revoked_key(db_pool, key)
'''


def test_a_receipt_signed_before_the_guard_is_reported():
    from scripts.check_revoked_did_issues_nothing import check
    out = check(_LATE_RECEIPT, guarded=("/x/receipt",))
    assert len(out) == 1 and "issue at line" in out[0]


_FETCHVAL_INSERT = '''
@app.post("/x/issue")
async def issue(request):
    n = await conn.fetchval("""INSERT INTO t (a) VALUES ($1) RETURNING id""", did)
    refused = await _revocation_guard.refusal(conn, did)
'''

_FETCHVAL_READ = '''
@app.post("/x/issue")
async def issue(request):
    n = await conn.fetchval("SELECT 1 FROM t WHERE a = $1", did)
    refused = await _revocation_guard.refusal(conn, did)
    await conn.fetchval("INSERT INTO t (a) VALUES ($1) RETURNING id", did)
'''


def test_an_insert_through_fetchval_is_a_write():
    from scripts.check_revoked_did_issues_nothing import check
    out = check(_FETCHVAL_INSERT, guarded=("/x/issue",))
    assert len(out) == 1 and "INSERT" in out[0]


def test_a_read_through_fetchval_is_not_a_write():
    from scripts.check_revoked_did_issues_nothing import check
    assert check(_FETCHVAL_READ, guarded=("/x/issue",)) == []


_WITH_ROLE = '''
@app.post("/x/evaluate")
async def evaluate(request):
    refused = await did_revoked_refusal(conn, principal)
    refused = await _revocation_guard.refusal(conn, None, {"issuer": issuer})
    await evaluate_envelope(ref, ctx, conn)
'''


def test_a_route_that_does_not_ask_about_the_required_party_is_reported():
    from scripts.check_revoked_did_issues_nothing import check
    roles = {"/x/evaluate": "issuer"}
    assert check(_WITH_ROLE, guarded=("/x/evaluate",), roles=roles) == []
    without = "\n".join(ln for ln in _WITH_ROLE.splitlines() if '"issuer"' not in ln)
    out = check(without, guarded=("/x/evaluate",), roles=roles)
    assert len(out) == 1 and "issuer" in out[0]


_GET_ROUTE = '''
@app.get("/x/verify/{i}")
async def verify(i):
    return dict(valid=not row["revoked"])
'''


def test_a_get_route_is_checked_as_a_get_route():
    from scripts.check_revoked_did_issues_nothing import check
    out = check(_GET_ROUTE, guarded=(), guarded_get=("/x/verify/{i}",))
    assert len(out) == 1 and "no revocation guard" in out[0]
    # A POST handler on the same path does not stand in for the GET one.
    out = check(_GUARDED, guarded=(), guarded_get=("/x/issue",))
    assert out == ["/x/issue: handler not found"]


def test_invariant_file_reads():
    """In the catalogue scripts/selftest.py loads, and it runs this checker."""
    import yaml
    path = REPO / "docs" / "invariants" / "c-revoked-did-issues-nothing.yaml"
    inv = yaml.safe_load(path.read_text())
    assert inv["id"] == path.stem
    assert inv["abfrage"]["art"] == "shell"
    assert "scripts/check_revoked_did_issues_nothing.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
    assert "17.12.2026" in inv["herkunft"]


# ── the guard, with a fake connection ───────────────────────────────────────

class _Conn:
    """Answers revoked_among's query from a dict, or raises."""

    def __init__(self, revoked=None, error=None):
        self.revoked = revoked or {}
        self.error = error

    async def fetch(self, sql, dids):
        if self.error:
            raise self.error
        import datetime
        at = datetime.datetime(2026, 12, 12, tzinfo=datetime.timezone.utc)
        return [{"did": d, "revoked_at": at, "revocation_reason": self.revoked[d]}
                for d in dids if d in self.revoked]


def _run(coro):
    return asyncio.run(coro)


def _body(resp):
    import json
    return json.loads(resp.body)


def test_guard_refuses_a_revoked_actor_with_the_usual_body():
    from app.revocation_guard import refusal
    resp = _run(refusal(_Conn({"did:moltrust:a": "r"}), "did:moltrust:a"))
    assert resp.status_code == 403
    body = _body(resp)
    assert body["code"] == "did_revoked"
    assert body["detail"] == "the DID this API key belongs to is revoked"
    assert body["revoked"]["reason"] == "r" and body["revoked"]["at"]


def test_guard_refuses_a_revoked_party_and_names_it():
    from app.revocation_guard import refusal
    resp = _run(refusal(_Conn({"did:moltrust:b": "r"}), "did:moltrust:a",
                        {"endorsed": "did:moltrust:b"}))
    assert resp.status_code == 403
    body = _body(resp)
    assert body["code"] == "did_revoked"
    assert body["role"] == "endorsed" and body["did"] == "did:moltrust:b"


def test_guard_passes_live_dids():
    from app.revocation_guard import refusal
    assert _run(refusal(_Conn({"did:moltrust:z": "r"}), "did:moltrust:a",
                        {"endorsed": "did:moltrust:b"})) is None


@pytest.mark.parametrize("error", ["postgres", "connection", "timeout"])
def test_guard_refuses_when_the_lookup_fails(error):
    import asyncpg
    from app.revocation_guard import refusal
    exc = {"postgres": asyncpg.exceptions.UndefinedTableError("no agents"),
           "connection": ConnectionResetError("reset"),
           "timeout": asyncio.TimeoutError()}[error]
    resp = _run(refusal(_Conn(error=exc), "did:moltrust:a"))
    assert resp.status_code == 503
    assert _body(resp)["code"] == "revocation_status_unavailable"


def test_guard_without_a_pool_refuses():
    from app.revocation_guard import refuse_revoked, refuse_revoked_key
    assert _run(refuse_revoked(None, "did:moltrust:a")).status_code == 503
    assert _run(refuse_revoked_key(None, "mt_key")).status_code == 503


def test_an_unnamed_error_is_not_swallowed():
    from app.revocation_guard import refusal
    with pytest.raises(KeyError):
        _run(refusal(_Conn(error=KeyError("bug")), "did:moltrust:a"))


def test_subject_of_a_credential():
    from app.revocation_guard import subject_did_of
    assert subject_did_of({"credentialSubject": {"id": "did:moltrust:a"}}) == "did:moltrust:a"
    assert subject_did_of({"credentialSubject": [{"id": "did:moltrust:a"}]}) == "did:moltrust:a"
    assert subject_did_of({"credentialSubject": [{"id": "x"}, {"id": "y"}]}) is None
    assert subject_did_of({"credentialSubject": {}}) is None
    assert subject_did_of("not a dict") is None
