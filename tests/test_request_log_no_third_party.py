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
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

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

    yield _call
    await clean()


async def test_the_address_of_a_caller_is_sent_nowhere(call):
    asked = await call()
    assert [u for u in asked if CALLER in u] == []


async def test_no_lookup_service_is_asked(call):
    asked = await call()
    assert [u for u in asked if "ipinfo" in u or "ip-api" in u] == []
