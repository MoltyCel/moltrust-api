"""A request from a new network leaves no trace at a third party
(ops FIX-IP-DRITTANBIETER-1223).

RequestLoggerMiddleware looked up the network operator and the country of every
new /24 at api.ipinfo.io and, when that failed, at ip-api.com, with the full
address of the caller in the URL. Neither was named in the privacy notice.

The route runs here against the sandbox database. The recorder sits on httpx's
network transport, so the test client itself (ASGITransport) does not pass it.
"""
import asyncio
import urllib.request

import httpx
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app import geo_lang, network_geo

# Documentation range (RFC 5737).
CALLER, NETWORK = "203.0.113.77", "203.0.113.0"
PATH = "/stats"


@pytest_asyncio.fixture
async def call(app_with_lifespan, monkeypatch):
    """One request from CALLER; returns the URLs the process asked meanwhile."""
    import app.main as m
    monkeypatch.setattr(m.limiter, "enabled", False)
    # As in production: a token for the first service, the default for the second.
    monkeypatch.setenv("IPINFO_TOKEN", "token-under-test")
    monkeypatch.setenv("MOLTRUST_IP_ENRICH_BASE", "https://ip-api.com")
    asked = []

    async def record(self, request):
        asked.append(str(request.url))
        raise httpx.ConnectError("no network in this test", request=request)

    def record_urllib(req, *a, **kw):
        asked.append(req if isinstance(req, str) else req.full_url)
        raise OSError("no network in this test")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", record)
    monkeypatch.setattr(urllib.request, "urlopen", record_urllib)

    async def clean():
        async with m.db_pool.acquire() as conn:
            await conn.execute("DELETE FROM ip_geo_cache WHERE ip_prefix = $1", NETWORK)
            await conn.execute("DELETE FROM request_log WHERE ip = $1", NETWORK)

    await clean()

    async def _call():
        transport = ASGITransport(app=app_with_lifespan, client=(CALLER, 40000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get(PATH)
        assert r.status_code == 200, r.text
        # The lookup used to run in a task of its own, after the response.
        await asyncio.gather(*list(getattr(m, "_GEO_TASKS", ())), return_exceptions=True)
        return asked

    async def _rows(query):
        async with m.db_pool.acquire() as conn:
            return [tuple(r) for r in await conn.fetch(query, NETWORK)]

    _call.rows = _rows

    yield _call
    await clean()


async def test_the_address_of_a_caller_is_sent_nowhere(call):
    asked = await call()
    assert [u for u in asked if CALLER in u] == []


async def test_no_lookup_service_is_asked(call):
    asked = await call()
    assert [u for u in asked if "ipinfo" in u or "ip-api" in u] == []


# --- where the answer comes from now ---------------------------------------------

LOG = "SELECT ip, ip_org, ip_country FROM request_log WHERE ip = $1 ORDER BY id"
CACHE = "SELECT ip_org, ip_country, status FROM ip_geo_cache WHERE ip_prefix = $1"


class Db:
    """A DB-IP file with one network; records what it was asked."""

    def __init__(self, record):
        self.record, self.asked = record, []

    def get(self, ip):
        self.asked.append(ip)
        return self.record


def files(monkeypatch, asn, country):
    dbs = Db(asn), Db(country)
    monkeypatch.setattr(network_geo, "_open_asn", lambda: dbs[0])
    monkeypatch.setattr(geo_lang, "_open", lambda: dbs[1])
    return dbs


ASN_RECORD = {"autonomous_system_number": 64500, "autonomous_system_organization": "Example Net Ltd"}
COUNTRY_RECORD = {"country": {"iso_code": "CH", "names": {"de": "Schweiz", "en": "Switzerland"}}}


async def test_operator_and_country_come_from_the_local_files(call, monkeypatch):
    dbs = files(monkeypatch, ASN_RECORD, COUNTRY_RECORD)
    assert await call() == []
    # The first request of a network carries both already, and the files are
    # asked for the network, not for the address.
    assert await call.rows(LOG) == [(NETWORK, "Example Net Ltd", "Switzerland")]
    assert await call.rows(CACHE) == [("Example Net Ltd", "Switzerland", "ok")]
    assert [db.asked for db in dbs] == [[NETWORK], [NETWORK]]
    # The second request reads the table.
    await call()
    assert await call.rows(LOG) == [(NETWORK, "Example Net Ltd", "Switzerland")] * 2
    assert dbs[0].asked == [NETWORK]


async def test_a_network_in_neither_file_is_stored_as_unknown(call, monkeypatch):
    files(monkeypatch, None, None)
    await call()
    assert await call.rows(LOG) == [(NETWORK, None, None)]
    assert await call.rows(CACHE) == [(None, None, "empty")]


async def test_without_a_file_the_known_values_stay(call, monkeypatch):
    import app.main as m
    async with m.db_pool.acquire() as conn:
        await conn.execute("INSERT INTO ip_geo_cache (ip_prefix, ip_org, ip_country, enriched_at) "
                           "VALUES ($1, 'Known Net', 'Norway', now() - interval '2 days')", NETWORK)
    monkeypatch.setattr(network_geo, "_open_asn", lambda: None)
    assert await call() == []
    assert await call.rows(LOG) == [(NETWORK, "Known Net", "Norway")]
    assert await call.rows(CACHE) == [("Known Net", "Norway", "ok")]


def test_lookup_values(monkeypatch):
    files(monkeypatch, {"autonomous_system_number": 64500}, {"country": {"iso_code": "CH"}})
    assert network_geo.lookup(NETWORK) == ("AS64500", "CH")
    files(monkeypatch, {"autonomous_system_organization": "x" * 300}, COUNTRY_RECORD)
    assert network_geo.lookup(NETWORK) == ("x" * 200, "Switzerland")
    for not_an_address in ("unknown", "", None):
        assert network_geo.lookup(not_an_address) is None


def test_a_missing_or_broken_file_is_no_result(monkeypatch, tmp_path):
    monkeypatch.setattr(geo_lang, "_open", lambda: Db(COUNTRY_RECORD))
    monkeypatch.setattr(network_geo, "_reader", None)
    monkeypatch.setattr(network_geo, "ASN_PATH", tmp_path / "missing.mmdb")
    assert network_geo.lookup(NETWORK) is None
    bad = tmp_path / "bad.mmdb"
    bad.write_bytes(b"not a database")
    monkeypatch.setattr(network_geo, "ASN_PATH", bad)
    assert network_geo.lookup(NETWORK) is None
