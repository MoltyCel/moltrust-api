"""The Weekly Proof reports x402 payments of strangers only.

Ops FIX-PROOF-X402-EIGENE-1223: agents/proof_post.py summed x402_receipts
without looking at the payer, so a test payment from one of our own wallets was
reported like a customer's. The post is public. The daily stats have told the
two apart since 21.11.2026 (app/zahlungen_split.py).

The tests run measure() against Postgres. x402_receipts and payment_events are
temporary tables that shadow the real ones for one connection, so nothing in
the database is read or changed.
"""
from __future__ import annotations

import os
import uuid

import pytest

psycopg2 = pytest.importorskip("psycopg2")

from agents import proof_post as pp  # noqa: E402
from app import zahlungen_split  # noqa: E402

OWN_TEST_WALLET = "0xd8f5bB747f7459BF3e1cc1aD041E2cA57B946C38"  # as the poller may spell it
OWN_OLD_SIGNER = "0x380238347e58435f40b4da1f1a045a271d5838f5"
LARS_WALLET = "0x825c87f39ec42cfd717a1ed47764ad2a2c7d56a6"  # tops up our test wallet
STRANGER = "0x" + "a1" * 20
PAY_TO = "0xd63f988201a0bd184deab7d4e97b1717b25a5800"


class _KeepOpen:
    """The seeded connection, with close() left to the fixture."""
    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return self._conn.cursor()

    def close(self):
        pass


class _Ledger:
    def __init__(self, conn):
        self.conn = conn

    def pay(self, payer, usdc, path="/api/market/check/0", age="1 hour", event=True):
        """One settled call as moltguard books it: receipt, then payment event."""
        tx = "0x" + uuid.uuid4().hex + uuid.uuid4().hex
        with self.conn.cursor() as cur:
            cur.execute("INSERT INTO x402_receipts (tx_hash, path, amount_usdc, seen_at) "
                        "VALUES (%s, %s, %s, now() - %s::interval)", (tx, path, usdc, age))
            if event:
                cur.execute("INSERT INTO payment_events (tx_hash, from_address, to_address, "
                            "amount_usdc, token, received_at) "
                            "VALUES (%s, %s, %s, %s, 'USDC', now() - %s::interval)",
                            (tx, payer, PAY_TO, usdc, age))
        return tx


@pytest.fixture
def ledger(monkeypatch):
    try:
        conn = psycopg2.connect(host=os.environ.get("DB_HOST", "localhost"), user="moltstack",
                                dbname=os.environ.get("DB_NAME", "moltstack_sandbox"),
                                connect_timeout=5)
    except psycopg2.OperationalError:
        pytest.skip("no Postgres reachable")
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE x402_receipts (LIKE public.x402_receipts INCLUDING DEFAULTS)")
        cur.execute("CREATE TEMP TABLE payment_events (tx_hash text, from_address text, "
                    "to_address text, amount_usdc numeric(18,6), token text, received_at timestamp)")

    def no_window(days):
        raise RuntimeError("not under test")

    def no_net(*a, **k):
        raise RuntimeError("no network in tests")

    monkeypatch.setattr(pp.psycopg2, "connect", lambda *a, **k: _KeepOpen(conn))
    monkeypatch.setattr(pp.public_count, "window", no_window)
    monkeypatch.setattr(pp.httpx, "get", no_net)
    yield _Ledger(conn)
    conn.rollback()
    conn.close()


def _x402_line(m):
    lines = [z for z in pp.facts_block(m).splitlines() if "x402 receipts" in z]
    assert len(lines) == 1, lines
    return lines[0]


def test_one_own_and_one_foreign_payment_count_as_one(ledger):
    ledger.pay(OWN_TEST_WALLET, "0.05")
    ledger.pay(STRANGER, "0.01")
    m = pp.measure()
    assert (m["x402_count"], m["x402_usdc"]) == (1, 0.01)
    line = _x402_line(m)
    assert "week: 1, 0.01 USDC" in line
    assert "0.05" not in line and "0.06" not in line


def test_a_week_of_our_own_payments_is_zero(ledger):
    for usdc in ("0.05", "0.05", "0.05", "0.04"):
        ledger.pay(OWN_TEST_WALLET, usdc)
    ledger.pay(OWN_OLD_SIGNER, "0.39", path="/api/credential/issue")
    m = pp.measure()
    assert (m["x402_count"], m["x402_usdc"]) == (0, 0.0)


def test_a_payment_from_lars_wallet_is_ours(ledger):
    """23.10.2026: 5 USDC from this wallet were booked as revenue and removed by
    hand (migrations/2026-10-23_s4_remove_own_transfer.sql)."""
    ledger.pay(LARS_WALLET, "5", path="/vc/skill/issue")
    ledger.pay(STRANGER, "0.01")
    m = pp.measure()
    assert (m["x402_count"], m["x402_usdc"]) == (1, 0.01)
    assert (m["x402_own_count"], m["x402_own_usdc"]) == (1, 5.0)


def test_the_daily_stats_list_a_payment_from_lars_wallet_as_internal(ledger):
    ledger.pay(LARS_WALLET, "5", path="/vc/skill/issue")
    ledger.pay(STRANGER, "0.01")
    with ledger.conn.cursor() as cur:
        cur.execute(zahlungen_split.SQL_ZEILE, {"eigen": zahlungen_split.eigene_adressen()})
        values = [float(v) for v in cur.fetchone()]
    assert values == [1, 0.01, 0.01, 1, 5.0, 5.0], "external n/usdc/total, internal n/usdc/total"


def test_foreign_payments_all_count(ledger):
    """Silence probe: nothing of a stranger's money is lost."""
    ledger.pay(STRANGER, "0.01")
    ledger.pay(STRANGER.upper().replace("0X", "0x"), "0.02", path="pending:/api/molcheck/check")
    ledger.pay(STRANGER, "0.40", age="8 days")
    m = pp.measure()
    assert (m["x402_count"], m["x402_usdc"]) == (2, 0.03)


def test_a_receipt_without_a_known_payer_is_not_claimed(ledger):
    """migrations/2026-10-23_s4_remove_own_transfer.sql removed a payment_events
    row and kept its receipt as the replay guard. No payer, no claim."""
    ledger.pay(None, "5", path="/vc/skill/issue", event=False)
    ledger.pay(None, "0.02")
    m = pp.measure()
    assert (m["x402_count"], m["x402_usdc"]) == (0, 0.0)


def test_a_credit_deposit_is_not_an_x402_payment(ledger):
    """Since 19.12.2026 deposits claim their hash in x402_receipts too."""
    ledger.pay(STRANGER, "10", path="credits/deposit")
    m = pp.measure()
    assert (m["x402_count"], m["x402_usdc"]) == (0, 0.0)


def test_an_unread_source_gives_the_drafter_no_figure(monkeypatch):
    line = _x402_line({"errors": ["database: down"]})
    assert "None" not in line and "0" not in line.replace("x402", "")
