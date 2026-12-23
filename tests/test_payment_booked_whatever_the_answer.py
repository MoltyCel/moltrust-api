"""A payment is in pool_spend whatever the server answers to it.

On 2026-12-14 GET /api/agent/score answered 402 tx_not_settled and the 0.01
USDC had left 0xd8f5. The scripts that pay x402 booked on HTTP 200 only (ops
FIX-ZAHLUNG-BUCHEN-1223). Both are run here from main() on, with a real
signature by a throwaway key and with book, chain and server replaced.
"""
from __future__ import annotations

import base64
import json
import sys
import urllib.error

import pytest
from eth_account import Account

from scripts import gate_proof, x402_self_payment
from tests.payment_world import World

PAY_TO = "0x" + "5" * 40
OFFER = {"scheme": "exact", "network": "eip155:8453", "asset": x402_self_payment.USDC_BASE,
         "amount": "10000", "payTo": PAY_TO, "maxTimeoutSeconds": 300,
         "extra": {"name": "USD Coin", "version": "2"}}
CHALLENGE = {"x402": {"accepts": [OFFER], "resource": {"url": "https://x"}}}
NOT_SETTLED = {"error": "Payment required", "paymentError": "tx_not_settled"}


class Shop:
    """The paid endpoint. `settles` moves the money, `reply` is what it says."""

    def __init__(self, monkeypatch, reply, settles):
        self.reply, self.settles = reply, settles
        self.world = World(monkeypatch, self.answer)
        self.booked_when_paid = None

    def paid(self, header: str):
        self.booked_when_paid = [dict(r) for r in self.world.book.rows]
        auth = json.loads(base64.b64decode(header.removeprefix("x402 ")))["payload"]["authorization"]
        self.nonce = auth["nonce"]
        if self.settles:
            self.world.chain.used.add(self.nonce[2:])
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def answer(self, url, headers):
        if "payment-signature" in headers:
            return self.paid(headers["payment-signature"])
        return 402, CHALLENGE

    @property
    def rows(self):
        return self.world.book.rows


@pytest.fixture
def wallet(monkeypatch):
    """A throwaway key in the place of the test wallet's."""
    from scripts import wallet_reconcile
    acct = Account.create()
    monkeypatch.setenv("BASE_ANCHOR_KEY", acct.key.hex())
    for module in (x402_self_payment, gate_proof):
        monkeypatch.setattr(module, "TEST_WALLET", acct.address)
    monkeypatch.setitem(wallet_reconcile.GOVERNED, acct.address, "test-wallet")
    return acct


def self_payment(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["x", "--path", "/api/agent/score/0x1", "--purpose", "a probe"])
    return x402_self_payment.main()


ANSWERS = [
    pytest.param((200, {"score": 1}), 0, id="200"),
    pytest.param((402, NOT_SETTLED), 1, id="402-after-the-money-moved"),
    pytest.param((500, {"error": "x"}), 1, id="500"),
    pytest.param(urllib.error.URLError("reset by peer"), 1, id="no-answer"),
]


@pytest.mark.parametrize("reply,code", ANSWERS)
def test_a_payment_that_moved_money_has_its_row(monkeypatch, wallet, reply, code):
    shop = Shop(monkeypatch, reply, settles=True)
    assert self_payment(monkeypatch) == code
    assert [(r["pool"], float(r["usdc"]), r["tx_hash"], r["purpose"], r["state"]) for r in shop.rows] == [
        ("test-wallet", 0.01, f"nonce:{shop.nonce}", "a probe", "spent")]


def test_the_row_is_there_before_the_payment_is_sent(monkeypatch, wallet):
    shop = Shop(monkeypatch, (200, {}), settles=True)
    self_payment(monkeypatch)
    assert [r["tx_hash"] for r in shop.booked_when_paid] == [f"nonce:{shop.nonce}"]


@pytest.mark.parametrize("reply", [(402, NOT_SETTLED), (200, {"charged": "no"})], ids=["402", "200-not-charged"])
def test_a_payment_nobody_collected_leaves_no_row(monkeypatch, wallet, capsys, reply):
    """The other direction: an expired authorization moved nothing."""
    shop = Shop(monkeypatch, reply, settles=False)
    self_payment(monkeypatch)
    assert shop.booked_when_paid and shop.rows == []
    assert shop.world.chain.passed > 360, "taken back only once the authorization has expired"
    assert "zurueckgenommen" in capsys.readouterr().out


def test_a_payment_collected_late_keeps_its_row(monkeypatch, wallet):
    shop = Shop(monkeypatch, (402, NOT_SETTLED), settles=False)
    sleep = shop.world.chain.sleep

    def late(seconds):
        sleep(seconds)
        if shop.world.chain.passed >= 200:
            shop.world.chain.used.add(shop.nonce[2:])
    monkeypatch.setattr("time.sleep", late)
    self_payment(monkeypatch)
    assert len(shop.rows) == 1


def test_an_unreadable_chain_keeps_the_row_and_says_so(monkeypatch, wallet, capsys):
    shop = Shop(monkeypatch, (402, NOT_SETTLED), settles=False)
    shop.world.chain.down = True
    self_payment(monkeypatch)
    err = capsys.readouterr().err
    assert len(shop.rows) == 1 and "UNGEPRUEFT" in err and shop.nonce in err
    assert "rpc.test" not in err, "the RPC address carries a key"


def test_without_a_book_nothing_is_paid(monkeypatch, wallet, capsys):
    shop = Shop(monkeypatch, (200, {}), settles=True)
    shop.world.book.down = True
    assert self_payment(monkeypatch) == 1
    assert shop.booked_when_paid is None, "nothing was sent"
    assert "Nicht gezahlt" in capsys.readouterr().out


def test_out_keeps_both_answers_with_their_headers(monkeypatch, wallet, tmp_path):
    Shop(monkeypatch, (402, NOT_SETTLED), settles=True)
    monkeypatch.setattr(sys, "argv", ["x", "--path", "/p", "--out", str(tmp_path / "raw")])
    x402_self_payment.main()
    unpaid, paid = ((tmp_path / "raw" / f"{n}.txt").read_text() for n in ("unpaid", "paid"))
    assert unpaid.startswith("HTTP 402\n") and '"accepts"' in unpaid
    assert "x-moltrust-charged: no\n" in paid and "tx_not_settled" in paid


def test_a_dry_run_books_nothing(monkeypatch, wallet):
    shop = Shop(monkeypatch, (200, {}), settles=True)
    monkeypatch.setattr(sys, "argv", ["x", "--path", "/p", "--dry-run"])
    assert x402_self_payment.main() == 0
    assert shop.rows == [] and shop.booked_when_paid is None


# --- gate_proof.py: the same payment at the end of a longer walk ---------------

def gate_world(monkeypatch, reply, settles):
    shop = Shop(monkeypatch, reply, settles)
    payload = base64.urlsafe_b64encode(json.dumps({"track_record": 1}).encode()).decode().rstrip("=")
    steps = {
        "/identity/register-challenge": {"challenge": "c", "pow": {"seed": "s", "difficulty_bits": 0}},
        "/identity/register-pop": {"did": "did:moltrust:0"},
        "/auth/signup-did": {"api_key": "k"},
        "/identity/nonce": {"nonce": "n"},
        "/identity/bind": {}, "/credentials/track-record": {"credential": {"id": "1"}},
        "/skill/trust-score/did:moltrust:0": {"gate_attestation": f"h.{payload}.s"},
        "/guard/moltrust/gate-stats": {},
    }

    def answer(url, headers):
        path = url.removeprefix("https://sandbox.test").split("?")[0]
        if path in steps:
            return 200, steps[path]
        if "payment-signature" in headers:
            return shop.paid(headers["payment-signature"])
        amount = "8000" if "x-moltrust-proof" in headers else "10000"
        return 402, {"x402": {"accepts": [{**OFFER, "amount": amount}]}}
    shop.world.web = answer
    monkeypatch.setattr(gate_proof, "API", "https://sandbox.test")
    monkeypatch.setattr(gate_proof, "GUARD", "https://sandbox.test/guard")
    monkeypatch.setattr(gate_proof, "LOG", [])
    return shop


@pytest.mark.parametrize("reply", [(200, {}), (402, NOT_SETTLED), urllib.error.URLError("reset")],
                         ids=["200", "402", "no-answer"])
def test_gate_proof_books_whatever_the_answer(monkeypatch, wallet, tmp_path, reply):
    shop = gate_world(monkeypatch, reply, settles=True)
    monkeypatch.setattr(sys, "argv", ["x", "--out", str(tmp_path / "p.json")])
    try:
        gate_proof.main()
    except urllib.error.URLError:
        pass  # how the run ends is not the question here
    assert [(float(r["usdc"]), r["tx_hash"], r["purpose"]) for r in shop.rows] == [
        (0.008, f"nonce:{shop.nonce}", "gate-proof")]


def test_gate_proof_probe_only_books_nothing(monkeypatch, wallet, tmp_path):
    shop = gate_world(monkeypatch, (200, {}), settles=True)
    monkeypatch.setattr(sys, "argv", ["x", "--probe-only", "--out", str(tmp_path / "p.json")])
    assert gate_proof.main() == 0
    assert shop.rows == [] and shop.booked_when_paid is None
