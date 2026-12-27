"""Every booking stands for one transfer, and every transfer has a booking.

Until 2026-12-23 the reconciliation compared two sums that did not count the
same things: booked transfers between our own wallets were in the book and not
in the chain total. The book was ahead for that reason alone, only a chain that
runs ahead raised the alarm, and unbooked spending below the gap passed as
reconciled (ops GELD-ABGLEICH-1216).
"""
import importlib.util
import json
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "wallet_reconcile", os.path.join(REPO, "scripts", "wallet_reconcile.py"))
wr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wr)

TEST_WALLET, ESCROW_WALLET = wr.GOVERNED
WORKER = "0x1111111111111111111111111111111111111111"
NONCE = "0x" + "ab" * 32
# keccak("AuthorizationUsed(address,bytes32)"), read from USDC receipts on Base.
AUTHORIZATION_USED = "0x98de503528ee59b575ef0c0a2576a82497bfc029a5685b209e9ec333479b10a5"


def flow(tx, usdc, wallet=TEST_WALLET, block=1000, internal=False, ts="2026-12-14T23:18:49"):
    return {"wallet": wallet, "block": block, "ts": ts, "usdc": usdc, "tx": tx, "internal": internal,
            "to": ESCROW_WALLET if internal else WORKER}


_ids = iter(range(1, 10_000))


def booking(tx, usdc, pool="test-wallet", purpose="x402 self-payment"):
    return {"id": next(_ids), "pool": pool, "usdc": usdc, "tx": tx, "purpose": purpose,
            "ts": "2026-12-14T23:18:49", "state": "spent"}


def topic(address):
    return "0x" + "0" * 24 + address.lower()[2:]


def authorization_receipt(wallet, nonce, contract=wr.USDC):
    return {"from": WORKER, "blockNumber": hex(1000),
            "logs": [{"address": contract, "topics": [AUTHORIZATION_USED, topic(wallet), nonce]}]}


def relay_receipt(block):
    return {"from": WORKER, "blockNumber": hex(block),
            "logs": [{"address": wr.USDC, "topics": ["0xddf252ad", topic(WORKER), topic(WORKER)]}]}


def match(outflows, book, receipts=None):
    receipts = receipts or {}
    return wr.match_bookings(outflows, book, receipt=lambda tx: receipts.get(tx))


# ---------------------------------------------------------------------------
# The three ways a booking names its transfer
# ---------------------------------------------------------------------------

def test_a_booked_hash_is_the_transfer_whatever_its_case():
    m = match([flow("0xAa", 5.0)], [booking("0xaA", 5.0)])
    assert [p["how"] for p in m["pairs"]] == ["hash"]
    assert m["unbooked"] == [] and m["without_transfer"] == []


def test_a_nonce_booking_finds_its_transfer_through_the_receipt():
    m = match([flow("0x1", 0.01), flow("0x2", 0.01)], [booking(f"nonce:{NONCE}", 0.01)],
              {"0x2": authorization_receipt(TEST_WALLET, NONCE)})
    assert [(p["how"], p["flow"]["tx"]) for p in m["pairs"]] == [("nonce", "0x2")]
    assert [f["tx"] for f in m["unbooked"]] == ["0x1"]


@pytest.mark.parametrize("receipt", [
    authorization_receipt(WORKER, NONCE),
    authorization_receipt(TEST_WALLET, "0x" + "cd" * 32),
    authorization_receipt(TEST_WALLET, NONCE, contract=WORKER),
])
def test_somebody_elses_authorization_is_not_ours(receipt):
    m = match([flow("0x1", 0.01)], [booking(f"nonce:{NONCE}", 0.01)], {"0x1": receipt})
    assert m["pairs"] == []
    assert len(m["unbooked"]) == 1 and len(m["without_transfer"]) == 1


def test_a_relay_hash_finds_the_deposit_right_before_it():
    """Four equal escrows seconds apart, as in round 3: each relay takes the
    deposit before it and none is taken twice."""
    deposits = [flow(f"0xd{i}", 0.541, ESCROW_WALLET, block=1000 + 4 * i) for i in range(4)]
    book = [booking(f"0xe{i}", 0.541, "taskmarket") for i in range(4)]
    m = match(deposits, book, {f"0xe{i}": relay_receipt(1001 + 4 * i) for i in range(4)})
    assert [(p["book"]["tx"], p["flow"]["tx"]) for p in m["pairs"]] == [(f"0xe{i}", f"0xd{i}") for i in range(4)]
    assert {p["how"] for p in m["pairs"]} == {"relay"}


@pytest.mark.parametrize("blocks", [0, 15, 45, 150])
def test_a_slow_relay_still_finds_its_deposit(blocks):
    """15 blocks lay between the two on 2026-12-25 (0x093da24f…, 0x548b8158…),
    after 0 to 3 for the twelve escrows before."""
    m = match([flow("0xd", 2.5, ESCROW_WALLET, block=1000)], [booking("0xe", 2.5, "taskmarket")],
              {"0xe": relay_receipt(1000 + blocks)})
    assert [p["how"] for p in m["pairs"]] == ["relay"] and m["unbooked"] == []


@pytest.mark.parametrize("deposit", [
    flow("0xd", 0.540, ESCROW_WALLET, block=1000),
    flow("0xd", 0.541, TEST_WALLET, block=1000),
    flow("0xd", 0.541, ESCROW_WALLET, block=1002),
    flow("0xd", 0.541, ESCROW_WALLET, block=850),
])
def test_a_relay_does_not_reach_for_a_deposit_that_is_not_its_own(deposit):
    """Other amount, other wallet, after the relay, or too long before it."""
    m = match([deposit], [booking("0xe", 0.541, "taskmarket")], {"0xe": relay_receipt(1001)})
    assert m["pairs"] == []
    assert len(m["unbooked"]) == 1 and len(m["without_transfer"]) == 1


def test_an_eth_transfer_of_ours_is_not_looked_for_in_usdc():
    eth = {"from": TEST_WALLET.lower(), "blockNumber": hex(1000), "logs": []}
    m = match([], [booking("0xeth", 0.001949)], {"0xeth": eth})
    assert len(m["not_usdc"]) == 1 and m["without_transfer"] == []


def test_a_booked_hash_the_chain_does_not_know_stays_visible():
    m = match([], [booking("0xgone", 1.0), booking(None, 0.004, "taskmarket")])
    assert [r["usdc"] for r in m["without_transfer"]] == [1.0, 0.004]


def test_an_unreadable_receipt_is_an_error_not_a_missing_booking():
    def broken(tx):
        raise RuntimeError("429")
    with pytest.raises(RuntimeError):
        wr.match_bookings([], [booking("0xe", 1.0)], receipt=broken)


def test_two_outflows_in_one_transaction_are_refused():
    with pytest.raises(RuntimeError, match="nicht eindeutig"):
        match([flow("0x1", 1.0), flow("0x1", 2.0)], [])


# ---------------------------------------------------------------------------
# The run: what raises the alarm, and what does not
# ---------------------------------------------------------------------------

@pytest.fixture
def run(monkeypatch, capsys):
    def go(outflows, book, receipts=None):
        monkeypatch.setattr(wr, "chain_outflows", lambda w: [f for f in outflows if f["wallet"] == w])
        monkeypatch.setattr(wr, "usdc_balance", lambda w: 0.0)
        monkeypatch.setattr(wr, "recorded", lambda dsn: book)
        monkeypatch.setattr(wr, "_receipt", lambda tx: (receipts or {}).get(tx), raising=False)
        results = []
        for args in (["x", "--json"], ["x"]):
            monkeypatch.setattr(sys, "argv", args)
            results.append((wr.main(), capsys.readouterr().out))
        assert results[0][0] == results[1][0], "both outputs carry the same exit code"
        return results[0][0], json.loads(results[0][1]), results[1][1]
    return go


def test_a_booked_transfer_between_own_wallets_does_not_hide_an_unbooked_payment(run):
    """The finding. 11 USDC moved to the escrow wallet and booked, 0.01 paid to
    somebody and not booked. The sums said "book ahead by 10.99, fine"."""
    code, out, text = run([flow("0xint", 11.0, internal=True), flow("0xpaid", 0.01)], [booking("0xint", 11.0)])
    assert code == 1
    assert [f["tx"] for f in out["unbooked"]] == ["0xpaid"]
    assert "0xpaid" in text and "ALARM" in text


def test_a_booking_without_transfer_does_not_pay_for_a_transfer_without_booking(run):
    code, out, _ = run([flow("0xpaid", 1.0)], [booking("0xgone", 1.0)])
    assert out["difference"] == 0.0
    assert code == 1


def test_more_moved_than_booked_is_an_alarm(run):
    code, out, _ = run([flow("0x1", 5.0)], [booking("0x1", 0.5)])
    assert code == 1 and out["unrecorded"] == 4.5


def test_a_complete_book_is_silent(run):
    """Schweigeprobe: hash, nonce, relay, own transfer, ETH, and nothing left."""
    code, out, text = run(
        [flow("0x1", 5.0), flow("0x2", 0.01), flow("0xint", 3.0, internal=True),
         flow("0xd", 0.541, ESCROW_WALLET, block=1000)],
        [booking("0x1", 5.0), booking(f"nonce:{NONCE}", 0.01), booking("0xint", 3.0),
         booking("0xe", 0.541, "taskmarket"), booking("0xeth", 0.001949)],
        {"0x2": authorization_receipt(TEST_WALLET, NONCE), "0xe": relay_receipt(1001),
         "0xeth": {"from": TEST_WALLET, "blockNumber": hex(1000), "logs": []}})
    assert code == 0
    assert out["matched"] == {"hash": 2, "nonce": 1, "relay": 1}
    assert out["difference"] == 0.0 and out["unrecorded"] == 0.0
    assert "ALARM" not in text


def test_a_payment_the_index_has_not_seen_yet_does_not_fail_the_run(run):
    """Booked minutes ago, not indexed: listed by row, exit 0."""
    code, _, text = run([], [booking("0xnew", 2.0)], {"0xnew": relay_receipt(1000)})
    assert code == 0
    assert "ohne Transfer" in text


def test_an_unbooked_own_transfer_is_listed_and_does_not_fail_the_run(run):
    code, out, text = run([flow("0xint", 10.0, internal=True)], [])
    assert code == 0
    assert len(out["unbooked_internal"]) == 1 and "Umbuchung ohne Buchung" in text


def test_the_pot_shows_what_went_to_our_own_wallets(run):
    """The cap counts own transfers unless they are named as exempt; the split
    makes them readable, and a nonce booking keeps its purpose."""
    _, out, text = run([flow("0xint", 10.0, internal=True), flow("0x2", 0.05)], [booking(f"nonce:{NONCE}", 0.05)],
                       {"0x2": authorization_receipt(TEST_WALLET, NONCE)})
    pots = out["wallets"][0]["budgets"]
    assert pots["test/bounty-r1"]["spent"] == 10.05
    assert pots["test/bounty-r1"]["internal"] == 10.0
    assert pots["_unattributed"] == 0.0
    assert "davon 10.0000 an eigene Wallets umgebucht" in text


def test_an_exempt_transfer_is_shown_and_does_not_use_up_the_cap(run):
    tx = "0x8b221e00ccdfa909802d52f769df9b18b82328e034bd24074fedc6ce1bc3f2af"
    code, out, text = run([flow(tx, 11.0, internal=True)], [booking(tx, 11.0)])
    wallet = out["wallets"][0]
    pot = wallet["budgets"]["test/bounty-r1"]
    assert code == 0
    assert (pot["spent"], pot["exempt"]) == (0.0, 11.0)
    assert wallet["internal_usdc"] == 11.0, "the wallet line still shows the money that left"
    assert "dazu 11.0000 umgebucht, zaehlt nicht gegen den Deckel" in text


def test_an_unreadable_receipt_ends_as_unchecked(run, monkeypatch, capsys):
    monkeypatch.setattr(wr, "chain_outflows", lambda w: [])
    monkeypatch.setattr(wr, "recorded", lambda dsn: [booking("0xe", 1.0)])

    def broken(tx):
        raise RuntimeError("429")
    monkeypatch.setattr(wr, "_receipt", broken, raising=False)
    monkeypatch.setattr(sys, "argv", ["x"])
    assert wr.main() == 2
    assert "UNGEPRUEFT" in capsys.readouterr().err
