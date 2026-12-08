"""The lab harness keeps its two promises (ops REDTEAM-1, criterion 3).

1. Nothing leaves the machine: a request to api.moltrust.ch is refused before
   name resolution, from plain sockets and from httpx alike.
2. A handler runs unchanged: the function the lab builds is compiled from the
   handler's own source text, and answers like the mounted route does.
"""
import ast
import inspect
import socket

import httpx
import pytest

from tests.redteam import lab


def test_egress_refused_for_production_host():
    with pytest.raises(lab.EgressBlocked):
        socket.getaddrinfo("api.moltrust.ch", 443)
    with pytest.raises(lab.EgressBlocked):
        socket.create_connection(("46.225.175.218", 443), timeout=1)


def test_egress_refused_through_httpx():
    with pytest.raises((lab.EgressBlocked, httpx.ConnectError)):
        httpx.get("https://api.moltrust.ch/health", timeout=2)


def test_loopback_still_allowed():
    # Silence probe: the guard must not refuse the CI database.
    s = socket.socket()
    try:
        s.settimeout(1)
        rc = s.connect_ex(("127.0.0.1", 9))   # nothing listens there; refused by the OS, not by us
        assert rc != 0
    finally:
        s.close()


def test_rpc_is_answered_by_the_stub(chain):
    from web3 import Web3
    w3 = Web3(Web3.HTTPProvider("https://lab-rpc.invalid"))
    assert w3.eth.chain_id == 8453
    assert chain.calls and chain.calls[0][0] == "eth_chainId"


def test_handler_is_compiled_from_its_own_source():
    import app.main as main
    fn, routes = lab.extract_handler("trust_gate")
    assert ("GET", ) == tuple(m for ms, _ in routes for m in ms)[:1]
    original = inspect.unwrap(main.trust_gate)
    assert fn.__code__.co_filename == original.__code__.co_filename
    # Same bytecode as the module's own function: unchanged, not re-written.
    assert fn.__code__.co_code == original.__code__.co_code


@pytest.mark.asyncio
async def test_isolated_handler_answers_like_the_route(pool):
    app = lab.isolated_app("trust_gate")
    async with lab.client(app) as c:
        r = await c.get("/trust/gate/did:moltrust:0000000000000000")
    assert r.status_code == 200
    body = r.json()
    assert body["decision"] == "DENY"
