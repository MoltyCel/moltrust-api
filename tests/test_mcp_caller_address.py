"""ops FIX-MCP-RATELIMIT-1223: a limit per address holds for calls through the
hosted MCP endpoint as well.

services/mcp_http.py calls the API on 127.0.0.1 and named no caller, so the API
counted everyone who came through /mcp as one address.

The first tests run the API and the MCP server as processes of their own and
send what nginx sends: the caller's address in X-Real-IP and, behind whatever
the caller wrote there, at the end of X-Forwarded-For. The API runs without its
database; GET /reputation/query/{did} answers without one and allows 30 calls a
minute per address.
"""
import asyncio
import os
import pathlib
import subprocess
import sys
import types
import urllib.error
import urllib.request

import httpx
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import check_mcp_caller_address as check  # noqa: E402

LIMIT = 30
MCP_SERVER = """
import sys
sys.path.insert(0, "services")
import mcp_http
options = {**mcp_http.HTTP_OPTIONS, "port": int(sys.argv[1])}
mcp_http.mcp.run(transport="streamable-http", **options)
"""


@pytest.fixture(scope="module")
def ports():
    """(API, MCP server), both on loopback."""
    api, mcp = check.free_port(), check.free_port()
    env = {**os.environ, "MOLTRUST_API_URL": f"http://127.0.0.1:{api}"}
    # The defaults of the running services, whatever this environment sets.
    env.pop("MOLTRUST_TRUSTED_PROXIES", None)
    env.pop("FORWARDED_ALLOW_IPS", None)
    running = [
        subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                          "--port", str(api), "--lifespan", "off"], cwd=ROOT, env=env),
        subprocess.Popen([sys.executable, "-c", MCP_SERVER, str(mcp)], cwd=ROOT, env=env),
    ]
    try:
        check.wait_for_port(api)
        check.wait_for_port(mcp)
        yield api, mcp
    finally:
        for p in running:
            p.terminate()
        for p in running:
            p.wait(timeout=30)


def through_mcp(port, headers):
    return check.call_tool(port, "moltrust_reputation", {"did": check.DID}, headers)


def direct(port, headers):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/reputation/query/{check.DID}", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_one_caller_does_not_use_up_the_limit_of_another(ports):
    _, mcp = ports
    first = [through_mcp(mcp, check.as_nginx("198.51.100.7")) for _ in range(LIMIT + 1)]
    assert not any("429" in text for text in first[:LIMIT]), first
    assert "Error 429" in first[LIMIT], first[LIMIT]

    second = through_mcp(mcp, check.as_nginx("192.0.2.44"))
    assert "429" not in second, second
    assert "No ratings yet" in second


def test_a_forged_address_gives_no_new_limit_through_mcp(ports):
    _, mcp = ports
    texts = [through_mcp(mcp, {"X-Real-IP": "198.51.100.8",
                               "X-Forwarded-For": f"203.0.113.{i}, 198.51.100.8"})
             for i in range(LIMIT + 1)]
    assert "Error 429" in texts[LIMIT], texts[LIMIT]


def test_a_forged_address_gives_no_new_limit_at_the_api(ports):
    api, _ = ports
    # X-Real-IP is forged here too: a request from outside carries its own
    # address at the end of X-Forwarded-For, and that one counts.
    codes = [direct(api, {"X-Real-IP": f"203.0.113.{i}",
                          "X-Forwarded-For": f"203.0.113.{i}, 198.51.100.9"})
             for i in range(LIMIT + 1)]
    assert codes == [200] * LIMIT + [429]


def test_same_limit_through_mcp_and_direct(ports):
    """One caller has one limit, whichever way the calls take."""
    api, mcp = ports
    caller = check.as_nginx("198.51.100.10")
    for _ in range(LIMIT):
        assert direct(api, caller) == 200
    assert "Error 429" in through_mcp(mcp, caller)


def test_every_client_of_the_server_names_the_caller():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_mcp_caller_address.py")],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr[-2000:]
    assert r.stdout.splitlines()[-1] == "0"


def test_the_check_names_a_missing_a_wrong_and_an_unseen_address():
    assert check.judge("t", "198.51.100.7", [("/p", "198.51.100.7", "198.51.100.7")]) == []
    assert len(check.judge("t", "198.51.100.7", [("/p", None, None)])) == 2
    assert len(check.judge("t", "198.51.100.7", [("/p", "192.0.2.44", "198.51.100.7")])) == 1
    assert len(check.judge("t", "198.51.100.7", [])) == 1


@pytest.fixture()
def caller_address(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "services"))
    import caller_address
    return caller_address


@pytest.mark.parametrize("url", ["https://api.moltrust.ch/x", "https://example.com/x",
                                 "http://127.0.0.1.example.com/x", "http://192.168.1.4/x"])
def test_the_address_does_not_leave_the_machine(caller_address, url):
    # As after a redirect: the headers of the first request are already set.
    request = httpx.Request("GET", url, headers=check.as_nginx("198.51.100.7"))
    caller_address.stamp(request, "198.51.100.7")
    assert not {"x-real-ip", "x-forwarded-for"} & set(request.headers)


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000/x", "http://localhost:3003/x",
                                 "http://[::1]:3006/x"])
def test_our_services_get_the_address(caller_address, url):
    request = httpx.Request("GET", url)
    caller_address.stamp(request, "198.51.100.7")
    assert [request.headers[h] for h in caller_address.HEADERS] == ["198.51.100.7"] * 2


@pytest.mark.parametrize("peer,expected", [
    ("198.51.100.7", "198.51.100.7"), ("2001:db8::9", "2001:db8::9"),
    ("127.0.0.1", None), ("::1", None), ("testclient", None), (None, None)])
def test_only_an_outside_address_is_a_caller(caller_address, peer, expected):
    client = types.SimpleNamespace(host=peer) if peer else None
    context = types.SimpleNamespace(request=types.SimpleNamespace(client=client))

    async def call_next(ctx):
        # As the ads tools do: the request is sent from a worker thread.
        return caller_address.caller(), await asyncio.to_thread(caller_address.caller)

    assert asyncio.run(caller_address.keep_request(context, call_next)) == (expected, expected)
    assert caller_address.caller() is None  # nothing stays behind for the next call
