"""Repeat-lookup watch hint (ops ADOPT-6-NUDGE, criterion 2).

Trigger and silence for every condition of the rule: the third lookup hints,
the first two do not; a key, another DID, another source, another day, another
route, another method and a non-200 answer stay quiet. The silence probe on
the verdict: the body of a hinted answer is byte-identical to the unhinted one.

No database and no app import: a stand-in app behind the real middleware.
"""
import datetime
import json

from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

from app import nudge

DID = "did:moltrust:d34ed796a4dc4698"
OTHER = "did:moltrust:ambassador0001"
VERDICT = {"did": DID, "verified": True, "trust_score": 71.5, "grade": "B",
           "registry_signature": "sig-over-the-score"}


def _verify(request):
    return JSONResponse({**VERDICT, "did": request.path_params["did"]})


def _missing(request):
    return JSONResponse({"error": "not_found"}, status_code=404)


def _post(request):
    return Response(status_code=405)


class _Clock:
    def __init__(self):
        self.day = datetime.date(2026, 12, 13)

    def __call__(self):
        return self.day


def _client(source="203.0.113.0", clock=None, max_keys=nudge.MAX_KEYS):
    app = Starlette(routes=[
        Route("/identity/verify/{did}", _verify),
        Route("/skill/trust-score/{did:path}", _verify),
        Route("/identity/resolve/{did}", _verify),
        Route("/missing/identity/verify/{did}", _missing),
    ])
    state = {"source": source}
    counter = nudge.RepeatCounter(today=clock or _Clock(), max_keys=max_keys)
    app.add_middleware(nudge.RepeatLookupHintMiddleware,
                       source=lambda request: state["source"], counter=counter)
    return TestClient(app), state


def _hinted(r):
    return r.headers.get("x-moltrust-hint") == "watch"


# --- Trigger -------------------------------------------------------------------

def test_third_lookup_carries_the_hint_first_two_do_not():
    c, _ = _client()
    rs = [c.get(f"/identity/verify/{DID}") for _ in range(4)]
    assert [_hinted(r) for r in rs] == [False, False, True, True]
    assert rs[2].headers["link"] == (
        '<https://moltrust.ch/developers.html#change-subscriptions>; '
        'rel="https://moltrust.ch/rel/watch"')
    assert "link" not in rs[0].headers and "link" not in rs[1].headers


def test_verify_and_trust_score_count_together():
    c, _ = _client()
    c.get(f"/identity/verify/{DID}")
    c.get(f"/skill/trust-score/{DID}")
    assert _hinted(c.get(f"/skill/trust-score/{DID}"))


def test_url_encoded_did_is_the_same_did():
    c, _ = _client()
    c.get(f"/identity/verify/{DID}")
    c.get("/identity/verify/did%3Amoltrust%3Ad34ed796a4dc4698")
    assert _hinted(c.get(f"/identity/verify/{DID}"))


# --- Silence -------------------------------------------------------------------

def test_silence_probe_body_and_verdict_unchanged():
    c, _ = _client()
    first = c.get(f"/identity/verify/{DID}")
    c.get(f"/identity/verify/{DID}")
    third = c.get(f"/identity/verify/{DID}")
    assert _hinted(third) and not _hinted(first)
    assert third.content == first.content
    assert json.loads(third.content) == VERDICT
    assert third.headers["content-length"] == first.headers["content-length"]
    assert third.status_code == first.status_code == 200


def test_keyed_lookups_never_hint():
    c, _ = _client()
    rs = [c.get(f"/identity/verify/{DID}", headers={"X-API-Key": "mt_x"}) for _ in range(5)]
    assert not any(_hinted(r) for r in rs)
    rs = [c.get(f"/identity/verify/{DID}?api_key=mt_x") for _ in range(5)]
    assert not any(_hinted(r) for r in rs)


def test_keyed_lookups_do_not_count_toward_the_keyless_three():
    c, _ = _client()
    for _ in range(5):
        c.get(f"/identity/verify/{DID}", headers={"X-API-Key": "mt_x"})
    assert not _hinted(c.get(f"/identity/verify/{DID}"))


def test_two_dids_from_one_source_stay_quiet():
    c, _ = _client()
    c.get(f"/identity/verify/{DID}")
    c.get(f"/identity/verify/{DID}")
    assert not _hinted(c.get(f"/identity/verify/{OTHER}"))


def test_one_did_from_three_sources_stays_quiet():
    c, state = _client()
    for src in ("203.0.113.0", "198.51.100.0", "192.0.2.0"):
        state["source"] = src
        assert not _hinted(c.get(f"/identity/verify/{DID}"))


def test_new_utc_day_starts_from_zero():
    clock = _Clock()
    c, _ = _client(clock=clock)
    c.get(f"/identity/verify/{DID}")
    c.get(f"/identity/verify/{DID}")
    clock.day = clock.day + datetime.timedelta(days=1)
    assert not _hinted(c.get(f"/identity/verify/{DID}"))


def test_other_routes_methods_and_statuses_stay_quiet():
    c, _ = _client()
    for _ in range(4):
        assert not _hinted(c.get(f"/identity/resolve/{DID}"))
        assert not _hinted(c.get(f"/missing/identity/verify/{DID}"))
        assert not _hinted(c.head(f"/identity/verify/{DID}"))


def test_full_table_does_not_hint_new_pairs():
    c, _ = _client(max_keys=1)
    c.get(f"/identity/verify/{OTHER}")
    rs = [c.get(f"/identity/verify/{DID}") for _ in range(4)]
    assert not any(_hinted(r) for r in rs)


def test_source_failure_answers_without_hint():
    app = Starlette(routes=[Route("/identity/verify/{did}", _verify)])

    def broken(request):
        raise RuntimeError("no address")
    app.add_middleware(nudge.RepeatLookupHintMiddleware, source=broken,
                       counter=nudge.RepeatCounter(today=_Clock()))
    c = TestClient(app)
    rs = [c.get(f"/identity/verify/{DID}") for _ in range(4)]
    assert all(r.status_code == 200 and not _hinted(r) for r in rs)


# --- Pure functions --------------------------------------------------------------

def test_subject_of():
    assert nudge.subject_of("GET", f"/identity/verify/{DID}") == DID
    assert nudge.subject_of("GET", f"/skill/trust-score/{DID}/") == DID
    assert nudge.subject_of("POST", f"/identity/verify/{DID}") is None
    assert nudge.subject_of("GET", "/identity/verify/") is None
    assert nudge.subject_of("GET", f"/identity/verifyer/{DID}") is None
    assert nudge.subject_of("GET", "/identity/verify/notadid") is None
