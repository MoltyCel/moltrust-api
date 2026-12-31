"""POST /mandate-check and GET /mandate-check/counts (ops MANDAT-CHECK-1209):
SHAB parsing, outcomes per source, counters, 503 instead of an empty result."""
import datetime as dt
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app import mandate_check_routes as routes
from app import mandate_check_sources as src
from tests.test_mandate_check import _jws, _vc, assessment_findings

KEY = "mandate-check-test-key"
UID = "CHE-115.481.407"

# Fictional people in the wording of real SHAB publications.
PUBS = [
    {"shabDate": "2019-03-01", "shabId": 100, "message":
        '<FT TYPE="F">Beispiel GmbH</FT>, in <FT TYPE="S">Zürich</FT>, CHE-115.481.407, Gesellschaft mit '
        'beschränkter Haftung (SHAB Nr. 1 vom 01.01.2015, Publ. 50). Eingetragene Personen neu oder '
        'mutierend: Muster, Anna, deutsche Staatsangehörige, in München (DE), Gesellschafterin und '
        'Geschäftsführerin, mit Einzelunterschrift, mit einem Stammanteil von CHF 20&apos;000.00 '
        '[bisher: Geschäftsführerin, mit Einzelunterschrift]; Holding AG, in Zug, Gesellschafterin, mit '
        'einem Stammanteil von CHF 20&apos;000.00; Beispiel, Bert, von Bern, in Bern, Gesellschafter, '
        'ohne Zeichnungsberechtigung.'},
    {"shabDate": "2026-09-28", "shabId": 200, "message":
        'Beispiel GmbH, in ZÃ¼rich, CHE-115.481.407, Gesellschaft mit beschrÃ¤nkter Haftung (SHAB Nr. 7 '
        'vom 01.03.2019, Publ. 100). Ausgeschiedene Personen und erloschene Unterschriften: Fall, Cem, '
        'von Basel, in Basel, Geschäftsführer, mit Kollektivunterschrift zu zweien. Eingetragene '
        'Personen neu oder mutierend: Neu, Dora, von Chur, in Chur, mit Kollektivunterschrift zu zweien.'},
]


def test_shab_parser_reads_persons_and_history():
    persons, complete = src.parse_shab_persons(PUBS)
    assert complete is False                     # oldest cites Publ. 50, not in the list
    by = {p.name: p for p in persons}
    assert by["Anna Muster"].signature == "single"
    assert by["Anna Muster"].entered_ref.startswith("on or before")
    assert by["Bert Beispiel"].signature == "none"
    assert by["Holding AG"].signature == "unknown"
    assert by["Dora Neu"].signature == "collective_2"
    assert by["Dora Neu"].entered == dt.date(2026, 9, 28) and by["Dora Neu"].entered_exact
    assert by["Cem Fall"].removed == dt.date(2026, 9, 28)
    _full, complete = src.parse_shab_persons([{**PUBS[0], "message": PUBS[0]["message"].replace(
        "(SHAB Nr. 1 vom 01.01.2015, Publ. 50)", "")}])
    assert complete is True


def test_mojibake_repaired():
    assert src.clean_message("in ZÃ¼rich &apos;x&apos;") == "in Zürich 'x'"


class Conn:
    def __init__(self, store):
        self.store = store

    # Middleware (usage logging, key lookup) shares the pool; only our table is recorded.
    async def execute(self, sql, *a):
        if sql.startswith("INSERT INTO mandate_check_counts"):
            source, outcome = a
            self.store[(source, outcome)] = self.store.get((source, outcome), 0) + 1

    async def fetch(self, sql, *a):
        if "FROM mandate_check_counts" in sql:
            return [{"source": s, "outcome": o, "n": n} for (s, o), n in self.store.items()]
        return []

    async def fetchval(self, sql, *a):
        return None

    async def fetchrow(self, sql, *a):
        return None


class Pool:
    def __init__(self):
        self.store = {}

    @asynccontextmanager
    async def acquire(self):
        yield Conn(self.store)


@pytest.fixture
def env(monkeypatch):
    pool = Pool()
    monkeypatch.setattr(main, "db_pool", pool)
    monkeypatch.setattr(main, "API_KEYS", set(main.API_KEYS) | {KEY})
    routes._calls.clear()
    src._cache.clear()
    return pool


def _zefix(monkeypatch, firm=None, search_status=200, firm_status=200, raise_exc=None):
    firm = firm or {"name": "Beispiel GmbH", "ehraid": 1, "uidFormatted": UID,
                    "status": "EXISTIEREND", "deleteDate": None, "shabPub": PUBS}

    def handler(req: httpx.Request):
        if raise_exc:
            raise raise_exc
        if req.url.path.endswith("/firm/search.json"):
            return httpx.Response(search_status, json={"list": [{"uidFormatted": UID, "ehraid": 1}]})
        return httpx.Response(firm_status, json=firm)

    real = httpx.AsyncClient
    monkeypatch.setattr(src.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def _post(body):
    return TestClient(main.app).post("/mandate-check", json=body, headers={"X-API-Key": KEY})


def test_example_returns_deviation_with_source(env, monkeypatch):
    _zefix(monkeypatch)
    r = _post({"company_id": "CHE115481407", "signatory": "Dora Neu",
               "envelope": _jws(_vc(not_before="2026-09-01T00:00:00Z"))})
    assert r.status_code == 200, r.text
    j = r.json()
    assert sorted(d["code"] for d in j["deviations"]) == ["signatory_entered_after_start", "signature_count"]
    assert all(d["register"]["reference"] == "SHAB 28.09.2026, Publ. 200" for d in j["deviations"])
    assert j["envelope"]["signature_verified"] is False
    assert assessment_findings(j) == []
    assert env.store == {("zefix", "deviations"): 1}


def test_person_absent_from_incomplete_history_is_unresolved(env, monkeypatch):
    _zefix(monkeypatch)
    j = _post({"company_id": UID, "signatory": "Erna Unbekannt", "envelope": _vc()}).json()
    assert j["deviations"] == []
    assert any(u["field"] == "signatory" and "does not reach" in u["reason"] for u in j["unresolved"])
    assert env.store == {("zefix", "no_deviations"): 1}


@pytest.mark.parametrize("kw,outcome,status", [
    ({"search_status": 500}, "source_unavailable", 503),
    ({"firm_status": 502}, "source_unavailable", 503),
    ({"raise_exc": httpx.ConnectTimeout("x")}, "source_unavailable", 503),
])
def test_unreadable_register_is_503_not_empty(env, monkeypatch, kw, outcome, status):
    _zefix(monkeypatch, **kw)
    r = _post({"company_id": UID, "envelope": _vc()})
    assert r.status_code == status and r.json()["error"] == outcome
    assert "deviations" not in r.json()
    assert env.store == {("zefix", outcome): 1}


def test_handelsregister_counted_and_503(env):
    r = _post({"company_id": "HRB 12345, Amtsgericht München", "envelope": _vc()})
    assert r.status_code == 503 and "60 per hour" in r.json()["reason"]
    assert env.store == {("handelsregister", "source_unavailable"): 1}


def test_bad_inputs_counted(env):
    assert _post({"company_id": "nope", "envelope": _vc()}).status_code == 400
    assert _post({"company_id": UID, "envelope": "a.b"}).status_code == 400
    assert env.store == {("unknown", "bad_request"): 1, ("zefix", "bad_request"): 1}


def test_key_required(env):
    r = TestClient(main.app).post("/mandate-check", json={"company_id": UID, "envelope": _vc()})
    assert r.status_code in (401, 403)
    assert env.store == {}


def test_counts_endpoint(env, monkeypatch):
    _zefix(monkeypatch)
    _post({"company_id": UID, "envelope": _vc()})
    _post({"company_id": "HRB 1, Amtsgericht Köln", "envelope": _vc()})
    j = TestClient(main.app).get("/mandate-check/counts?days=7").json()
    assert j["sources"]["zefix"]["calls"] == 1 and j["sources"]["zefix"]["no_deviations"] == 1
    assert j["sources"]["handelsregister"]["source_unavailable"] == 1


def test_counter_failure_does_not_change_answer(env, monkeypatch):
    _zefix(monkeypatch)

    class BrokenConn(Conn):
        async def execute(self, sql, *a):
            if sql.startswith("INSERT INTO mandate_check_counts"):
                raise OSError("db down")

    class Broken(Pool):
        @asynccontextmanager
        async def acquire(self):
            yield BrokenConn(self.store)

    monkeypatch.setattr(main, "db_pool", Broken())
    r = _post({"company_id": UID, "envelope": _vc()})
    assert r.status_code == 200 and r.json()["deviation_count"] == 0
