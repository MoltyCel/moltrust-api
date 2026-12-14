"""The chain side of the reconciliation reads Ankr's transfer index.

Blockscout answered every script with a Cloudflare challenge from 2026-12-11
on, and the Sunday run ended in Exit 2. The replacement must keep the two
properties the old reader had earned the hard way: it reads to the last page
or refuses, and it proves completeness against the balance or refuses.
"""
import importlib.util
import io
import json
import os

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "wallet_reconcile", os.path.join(REPO, "scripts", "wallet_reconcile.py"))
wr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wr)

W = "0xd8f5bB747f7459BF3e1cc1aD041E2cA57B946C38"
OTHER = "0x4D24E4fCeb554Bf6EB1FD205F34408995Beb4432"
FAKE_USDC = "0x1111111111111111111111111111111111111111"
KEY_RPC = "https://rpc.ankr.com/base/abc123"


def t(frm, to, units, contract=wr.USDC, ts=1797160429, tx="0xaa"):
    return {"fromAddress": frm.lower(), "toAddress": to.lower(), "contractAddress": contract,
            "valueRawInteger": str(units), "timestamp": ts, "transactionHash": tx,
            "tokenSymbol": "USDC"}


class FakeAnkr:
    """Serves pages in order and records each request body."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append((req.full_url, json.loads(req.data)))
        page = self.pages.pop(0)
        return io.BytesIO(json.dumps(page).encode())


@pytest.fixture
def ankr(monkeypatch):
    monkeypatch.setenv("BASE_RPC", KEY_RPC)

    def install(pages, balance):
        fake = FakeAnkr(pages)
        monkeypatch.setattr(wr.urllib.request, "urlopen", fake)
        monkeypatch.setattr(wr, "usdc_balance", lambda wallet: balance)
        return fake
    return install


def test_reads_every_page_and_keeps_only_real_usdc_outflows(ankr):
    fake = ankr([
        {"result": {"transfers": [t(OTHER, W, 10_000_000, tx="0xin"),
                                  t(W, OTHER, 2_000_000, tx="0xout1"),
                                  t(W, OTHER, 5_000_000, contract=FAKE_USDC, tx="0xfake")],
                    "nextPageToken": "p2"}},
        {"result": {"transfers": [t(W, OTHER, 0, tx="0xpoison"),
                                  t(W, OTHER, 3_000_000, ts=1797163200, tx="0xout2")]}},
    ], balance=5.0)
    out = wr.chain_outflows(W)
    assert [r["tx"] for r in out] == ["0xout1", "0xout2"]
    assert [r["usdc"] for r in out] == [2.0, 3.0]
    assert out[1]["ts"] == "2026-12-13T12:00:00"
    assert len(fake.requests) == 2
    assert fake.requests[1][1]["params"]["pageToken"] == "p2"
    assert fake.requests[0][0] == "https://rpc.ankr.com/multichain/abc123"
    assert fake.requests[0][1]["method"] == "ankr_getTokenTransfers"


def test_a_history_that_misses_the_balance_is_refused(ankr):
    ankr([{"result": {"transfers": [t(OTHER, W, 10_000_000), t(W, OTHER, 2_000_000, tx="0xb")]}}],
         balance=7.5)
    with pytest.raises(RuntimeError, match="unvollstaendig"):
        wr.chain_outflows(W)


def test_a_matching_history_is_silent(ankr):
    """Schweigeprobe: inbound minus outbound equals the balance, no error."""
    ankr([{"result": {"transfers": [t(OTHER, W, 10_000_000), t(W, OTHER, 2_000_001, tx="0xb")]}}],
         balance=7.999999)
    assert len(wr.chain_outflows(W)) == 1


def test_the_page_cap_refuses_instead_of_truncating(ankr, monkeypatch):
    monkeypatch.setattr(wr, "MAX_PAGES", 2)
    ankr([{"result": {"transfers": [], "nextPageToken": "x"}}] * 2, balance=0.0)
    with pytest.raises(RuntimeError, match="Seiten"):
        wr.chain_outflows(W)


def test_an_api_error_is_an_error_not_an_empty_history(ankr):
    ankr([{"error": {"code": -32000, "message": "rate limited"}}], balance=0.0)
    with pytest.raises(RuntimeError, match="Ankr-Fehler"):
        wr.chain_outflows(W)


@pytest.mark.parametrize("rpc", ["", "https://mainnet.base.org", "http://rpc.ankr.com/base/k",
                                 "https://rpc.ankr.com/eth/k", "https://evil.example/base/k",
                                 "https://rpc.ankr.com.evil.example/base/k"])
def test_no_ankr_key_no_history(monkeypatch, rpc):
    monkeypatch.setenv("BASE_RPC", rpc)
    monkeypatch.setattr(wr, "SECRETS", "/nonexistent/secrets")
    with pytest.raises(RuntimeError, match="kein Ankr"):
        wr.ankr_multichain_url()


def test_the_key_is_read_from_the_secrets_file_when_cron_has_no_env(monkeypatch, tmp_path):
    """The Sunday cron line does not `set -a`; the script reads the file."""
    secrets = tmp_path / "secrets"
    secrets.write_text("OTHER=1\nexport BASE_RPC='https://rpc.ankr.com/base/k9'\n")
    monkeypatch.delenv("BASE_RPC", raising=False)
    monkeypatch.setattr(wr, "SECRETS", str(secrets))
    assert wr.ankr_multichain_url() == "https://rpc.ankr.com/multichain/k9"
