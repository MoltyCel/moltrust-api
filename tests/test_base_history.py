"""app/base_history.py: a read that fails is a 503, never an empty history, and only
this host is answered (ops DEFEKT-BLOCKSCOUT-403-1225).

The real routes through the real app. Ankr is replaced at the transport of httpx.
"""
from __future__ import annotations

import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import base_history as bh
from scripts import check_base_history as check

KEY = "k3y-that-must-not-leave"
WALLET = "0x" + "a1" * 20
OTHER = "0x" + "b2" * 20
REGISTRY = "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432"
TXS = f"/internal/base/transactions/{WALLET}"
TOKENS = f"/internal/base/tokens/{WALLET}?contract={REGISTRY}"


def _tx(n: int, **changes) -> dict:
    return {"hash": f"0x{n:064x}", "from": OTHER.upper().replace("0X", "0x"), "to": WALLET, "value": hex(10**18),
            "timestamp": hex(1_700_000_000 + n), "input": "0x", **changes}


class Ankr:
    """Answers with `pages` one after the other, and records what was asked."""

    def __init__(self):
        self.pages: list = []
        self.asked: list[dict] = []
        self.urls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        self.asked.append(json.loads(request.content))
        page = self.pages[min(len(self.asked), len(self.pages)) - 1]
        if isinstance(page, Exception):
            raise page
        if isinstance(page, httpx.Response):
            return page
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": page})


@pytest.fixture
def ankr(monkeypatch):
    fake = Ankr()
    real = httpx.AsyncClient
    monkeypatch.setattr(bh.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(fake), **kw))
    monkeypatch.setenv("BASE_RPC", f"https://rpc.ankr.com/base/{KEY}")
    return fake


@pytest.fixture
def local():
    return TestClient(main.app, client=("127.0.0.1", 50000), raise_server_exceptions=False)


# ── answers ──────────────────────────────────────────────────────────────────

def test_transactions_are_normalised_and_complete(ankr, local):
    ankr.pages = [{"transactions": [_tx(1), _tx(2, to=None)], "nextPageToken": ""}]
    r = local.get(TXS, params={"order": "asc", "limit": 100})
    assert r.status_code == 200, r.text
    assert r.json() == {"complete": True, "transactions": [
        {"hash": f"0x{1:064x}", "from": OTHER, "to": WALLET, "value": str(10**18), "timestamp": 1_700_000_001},
        {"hash": f"0x{2:064x}", "from": OTHER, "to": None, "value": str(10**18), "timestamp": 1_700_000_002},
    ]}
    assert ankr.urls == [f"https://rpc.ankr.com/multichain/{KEY}"]
    asked = ankr.asked[0]
    assert asked["method"] == "ankr_getTransactionsByAddress"
    assert asked["params"] == {"blockchain": "base", "address": WALLET, "descOrder": False,
                               "includeLogs": False, "pageSize": 100}


def test_short_pages_are_read_on_until_the_limit(ankr, local):
    ankr.pages = [{"transactions": [_tx(1), _tx(2)], "nextPageToken": "p2"},
                  {"transactions": [_tx(3), _tx(4)], "nextPageToken": "p3"}]
    body = local.get(TXS, params={"limit": 3}).json()
    assert len(body["transactions"]) == 3 and body["complete"] is False
    assert [a["params"].get("pageToken") for a in ankr.asked] == [None, "p2"]


@pytest.mark.parametrize("page", [{"transactions": []}, {"transactions": None, "nextPageToken": ""}])
def test_an_address_without_transactions_is_an_answer(ankr, local, page):
    ankr.pages = [page]
    r = local.get(TXS)
    assert (r.status_code, r.json()) == (200, {"complete": True, "transactions": []})


def test_tokens_of_one_contract(ankr, local):
    ankr.pages = [{"assets": [{"contractAddress": REGISTRY.lower(), "tokenId": "21023"},
                              {"contractAddress": OTHER, "tokenId": "7"}], "nextPageToken": ""}]
    r = local.get(TOKENS)
    assert (r.status_code, r.json()) == (200, {"complete": True, "token_ids": ["21023"]})
    assert ankr.asked[0]["params"]["filter"] == [{REGISTRY.lower(): []}]


# ── a failed read ────────────────────────────────────────────────────────────

FAILURES = {
    "browser check": httpx.Response(403, text="<html>Just a moment...</html>"),
    "rate limit": httpx.Response(429, json={}),
    "no connection": httpx.ConnectError(f"https://rpc.ankr.com/multichain/{KEY}"),
    "timeout": httpx.ReadTimeout("slow"),
    "HTML with 200": httpx.Response(200, text="<html></html>"),
    "JSON-RPC error": httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32052, "message": KEY}}),
    "no result": httpx.Response(200, json={"jsonrpc": "2.0", "id": 1}),
    "result without the list": {"nextPageToken": "more"},
    "entry without its fields": {"transactions": [{"hash": "0x1"}], "assets": [{"contractAddress": REGISTRY}]},
}


@pytest.mark.parametrize("path", [TXS, TOKENS], ids=["transactions", "tokens"])
@pytest.mark.parametrize("failure", FAILURES)
def test_a_failed_read_is_a_503_and_never_an_empty_list(ankr, local, caplog, failure, path):
    ankr.pages = [FAILURES[failure]]
    with caplog.at_level(logging.DEBUG, logger="moltrust"):
        r = local.get(path)
    assert r.status_code == 503, r.text
    assert r.json()["error"] == "history_unavailable" and r.json()["reason"]
    assert KEY not in r.text and KEY not in caplog.text


def test_too_many_pages_are_refused_instead_of_cut_off(ankr, local):
    ankr.pages = [{"transactions": [_tx(1)], "nextPageToken": "again"}]
    assert local.get(TXS, params={"limit": 1000}).status_code == 503
    assert len(ankr.asked) == bh.MAX_PAGES


@pytest.mark.parametrize("rpc", ["", "https://mainnet.base.org", "https://rpc.ankr.com/eth/k", "https://evil.example/base/k"])
def test_without_an_ankr_endpoint_nothing_is_asked(ankr, local, monkeypatch, rpc):
    monkeypatch.setenv("BASE_RPC", rpc)
    assert local.get(TXS).status_code == 503
    assert ankr.asked == []


# ── who is answered ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", [TXS, TOKENS], ids=["transactions", "tokens"])
@pytest.mark.parametrize("header", ["X-Real-IP", "X-Forwarded-For", "Forwarded"])
def test_a_request_through_the_proxy_is_refused(ankr, local, path, header):
    assert local.get(path, headers={header: "127.0.0.1"}).status_code == 404
    assert ankr.asked == []


def test_another_host_is_refused(ankr):
    client = TestClient(main.app, client=("192.0.2.7", 50000))
    assert client.get(TXS).status_code == 404
    assert ankr.asked == []


def test_the_routes_are_not_published():
    assert not [p for p in main.app.openapi()["paths"] if p.startswith("/internal/")]


@pytest.mark.parametrize("url", ["/internal/base/transactions/0x1", TXS + "?limit=1001", TXS + "?order=up",
                                 f"/internal/base/tokens/{WALLET}?contract=1"])
def test_unusable_values_are_refused(ankr, local, url):
    assert local.get(url).status_code == 422
    assert ankr.asked == []


# ── the hourly check ─────────────────────────────────────────────────────────

def _asker(txs=(200, {"transactions": [1] * check.WANTED}), tokens=(200, {"token_ids": [check.AGENT_ID]}), outside=404):
    def ask(path, headers=None):
        if headers:
            return outside, "{}"
        status, body = txs if path == check.TRANSACTIONS else tokens
        return status, body if isinstance(body, str) else json.dumps(body)
    return ask


def test_the_check_is_silent_when_the_source_answers(capsys):
    assert check.main(_asker()) == 0
    assert capsys.readouterr().out == "0\n"


@pytest.mark.parametrize("asker", [
    _asker(txs=(503, {"error": "history_unavailable", "reason": "HTTP 403"})),
    _asker(txs=(200, {"complete": True, "transactions": []})),
    _asker(txs=(200, "<html>")),
    _asker(tokens=(200, {"token_ids": []})),
    _asker(tokens=(503, {})),
    _asker(outside=200),
])
def test_the_check_names_a_finding(asker, capsys):
    assert check.main(asker) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and lines[-1] == "1"


def test_an_api_that_does_not_answer_is_a_finding(capsys):
    def down(path, headers=None):
        raise ConnectionRefusedError
    assert check.main(down) == 1
    assert capsys.readouterr().out.endswith("1\n")
