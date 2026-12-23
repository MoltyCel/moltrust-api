"""Escrows, top-ups and fees at taskmarket are booked by the call that pays them.

The taskmarket CLI pays from 0xa175 and writes nothing into pool_spend. Two
escrows of round 5 and five acceptance fees were never booked (ops
GELD-ABGLEICH-1216, FIX-ZAHLUNG-BUCHEN-1223). Here the command is a fake that
moves money on a fake chain; what is asserted is the book afterwards.
"""
from __future__ import annotations

import importlib
import json
import stat
import sys
import urllib.error

import pytest

from tests.payment_world import World

WORKER = "0x" + "7" * 40
MARKET_WALLET = "0x" + "3" * 40
TASK = "0x" + "ab" * 32
ESCROW = "0x" + "e5" * 32
CREATE = ["taskmarket", "task", "create", "--reward", "0.541"]


def tx(n: int) -> str:
    return "0x" + f"{n:064x}"


class Market:
    def __init__(self, monkeypatch):
        # Inside, so that a missing script fails the test and not the collection.
        self.tp = importlib.import_module("scripts.taskmarket_pay")
        self.monkeypatch = monkeypatch
        self.escrow_tx = ESCROW
        self.world = World(monkeypatch, self.answer)
        self.ran: list[list[str]] = []

    def answer(self, url, headers):
        assert url == f"https://api.taskmarket.dev/api/tasks/{TASK}"
        return 200, {"id": TASK, "escrowTxHash": self.escrow_tx}

    def pay(self, units, n, **kw):
        self.world.chain.move(self.tp.WALLET, MARKET_WALLET, units, tx(n), **kw)

    def run(self, command, *payments, code=0, out=None, purpose="bounty-r6"):
        def cli(cmd):
            self.ran.append(cmd)
            self.world.chain.passed += 3
            for i, units in enumerate(payments, 1):
                self.pay(units, i)
                self.world.chain.passed += 1
            return code, json.dumps(out if out is not None else {"ok": True, "data": {}}) + "\n"
        self.monkeypatch.setattr(self.tp, "run_cli", cli)
        return self.tp.main(["--purpose", purpose, "--", *command])

    @property
    def rows(self):
        return [(r["pool"], r["usdc"], r["tx_hash"], r["state"]) for r in self.world.book.rows]


@pytest.fixture
def market(monkeypatch):
    return Market(monkeypatch)


def test_a_new_escrow_is_booked_under_the_transaction_the_market_names(market):
    """escrow_reconcile.py finds the task through exactly this hash."""
    assert market.run(CREATE, 541_000, out={"ok": True, "data": {"taskId": TASK}}) == 0
    assert market.rows == [("taskmarket", "0.541000", ESCROW, "escrowed")]
    purpose = market.world.book.rows[0]["purpose"]
    assert purpose.startswith("bounty-r6") and TASK in purpose and tx(1) in purpose


def test_an_escrow_the_market_does_not_name_yet_keeps_its_deposit(market, capsys):
    market.escrow_tx = None
    assert market.run(CREATE, 541_000, out={"ok": True, "data": {"taskId": TASK}}) == 0
    assert market.rows == [("taskmarket", "0.541000", tx(1), "escrowed")]
    assert "nennt keine Escrow-Transaktion" in capsys.readouterr().err


@pytest.mark.parametrize("command", [
    ["taskmarket", "campaign", "top-up", TASK, "--units", "50", "--yes"],
    ["npx", "-y", "@lucid-agents/taskmarket@1.85.0", "campaign", "top-up", TASK, "--units", "50", "--yes"],
    ["taskmarket", "task", "update", TASK, "--reward", "3.0"],
])
def test_a_top_up_is_booked_as_escrow(market, command):
    """Under its own deposit: the escrow transaction the market names is the
    one of the creation, and that hash is in the book already."""
    market.world.book.rows.append({"pool": "taskmarket", "usdc": "7.5", "tx_hash": ESCROW, "purpose": "first",
                                   "state": "escrowed"})
    assert market.run(command, 2_501_000, out={"ok": True, "data": {"taskId": TASK}}) == 0
    assert market.rows[1:] == [("taskmarket", "2.501000", tx(1), "escrowed")]
    assert TASK in market.world.book.rows[1]["purpose"]


@pytest.mark.parametrize("command", [
    ["taskmarket", "task", "accept-submissions", TASK, "--winner", f"{WORKER}:10000"],
    ["taskmarket", "task", "update", TASK, "--duration", "24"],
])
def test_a_fee_is_spent_and_no_escrow(market, command):
    market.run(command, 1000)
    assert market.rows == [("taskmarket", "0.001000", tx(1), "spent")]


def test_a_command_that_pays_several_times_gets_one_row_each(market):
    market.run(["taskmarket", "task", "reject-all-submissions", TASK], 1000, 1000, 1000)
    assert [r[2] for r in market.rows] == [tx(1), tx(2), tx(3)]


def test_a_payment_behind_a_failed_command_is_booked(market):
    """The 402 after the payment, at the market."""
    assert market.run(CREATE, 541_000, code=1, out={"ok": False}) == 1
    assert market.rows == [("taskmarket", "0.541000", tx(1), "escrowed")]


def test_a_payment_that_settles_minutes_after_the_failure_is_booked(market):
    sleep = market.world.chain.sleep

    def late(seconds):
        sleep(seconds)
        if market.world.chain.passed > 200 and not market.world.chain.transfers:
            market.pay(541_000, 9)
    market.monkeypatch.setattr("time.sleep", late)
    assert market.run(CREATE, code=1) == 1
    assert market.rows == [("taskmarket", "0.541000", tx(9), "escrowed")]


def test_a_refused_command_books_nothing(market):
    assert market.run(CREATE, code=1) == 1
    assert market.rows == []


def test_earlier_transfers_and_incoming_money_are_not_booked(market):
    market.pay(5_000_000, 90, block=market.world.chain.head())
    market.world.chain.move(MARKET_WALLET, market.tp.WALLET, 250_000, tx(91), block=market.world.chain.head() + 2)
    market.run(["taskmarket", "task", "cancel", TASK], 1000)
    assert [r[2] for r in market.rows] == [tx(1)]


def test_a_deposit_seen_twice_has_one_row(market):
    """Two commands seconds apart, the second one asks a node that lags."""
    created = {"ok": True, "data": {"taskId": TASK}}
    market.run(CREATE, 541_000, out=created)
    rows = [{"tx": tx(1), "units": 541_000}]
    assert market.tp.book_all(rows, CREATE, "bounty-r6", TASK) == 0
    assert len(market.rows) == 1


@pytest.mark.parametrize("broken", ["book", "chain"])
def test_without_book_or_chain_the_command_does_not_run(market, broken):
    getattr(market.world, broken).down = True
    assert market.run(CREATE, 541_000) == 2
    assert market.ran == []


def test_a_booking_that_fails_afterwards_names_everything(market, capsys):
    market.monkeypatch.setattr(market.tp.pb, "book", lambda *a: (_ for _ in ()).throw(RuntimeError("gone")))
    assert market.run(CREATE, 541_000, out={"ok": True, "data": {"taskId": TASK}}) == 3
    err = capsys.readouterr().err
    assert "NICHT GEBUCHT" in err and tx(1) in err and "0.541000" in err


def test_transfers_that_do_not_explain_the_balance_are_not_a_result(market, capsys):
    real = market.world.chain.answer

    def without_logs(method, params):
        return [] if method == "eth_getLogs" else real(method, params)
    market.world.chain.answer = without_logs
    assert market.run(CREATE, 541_000) == 3
    assert market.rows == [] and "UNGEPRUEFT" in capsys.readouterr().err


def test_what_was_seen_is_booked_even_if_it_does_not_add_up(market):
    real = market.world.chain.answer

    def one_missing(method, params):
        result = real(method, params)
        return result[:1] if method == "eth_getLogs" else result
    market.world.chain.answer = one_missing
    assert market.run(["taskmarket", "task", "reject-all-submissions", TASK], 1000, 1000) == 3
    assert [r[2] for r in market.rows] == [tx(1)]


def test_a_node_that_stays_behind_is_no_all_clear(market, capsys):
    """Consistent with itself, minutes old, and it has not seen the payment."""
    market.world.chain.t0 -= 600
    assert market.run(CREATE) == 3
    assert "hinkt nach" in capsys.readouterr().err


def test_a_task_id_among_the_options_of_a_creation_is_not_the_new_task(market):
    other = "0x" + "cd" * 32
    market.run([*CREATE, "--gating-task", other], 541_000, out={"ok": True, "data": {"taskId": TASK}})
    assert market.rows == [("taskmarket", "0.541000", ESCROW, "escrowed")]
    assert other not in market.world.book.rows[0]["purpose"]


@pytest.mark.parametrize("command", [[], ["bash", "-c", "x"], ["npx", "other"], ["npx", "-y", "@evil/taskmarket"]])
def test_only_the_taskmarket_cli_is_run(market, command):
    assert market.run(command) == 2
    assert market.ran == []


def test_the_command_runs_unchanged_and_keeps_its_code(market, tmp_path):
    cli = tmp_path / "taskmarket"
    cli.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\nsys.exit(4)\n")
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    code, out = market.tp.run_cli([str(cli), "task", "create", "--description", "a b; $(c)"])
    assert code == 4 and json.loads(out) == ["task", "create", "--description", "a b; $(c)"]


def test_the_market_being_away_does_not_lose_the_row(market):
    def away(url, headers):
        raise urllib.error.URLError("away")
    market.world.web = away
    market.run(CREATE, 541_000, out={"ok": True, "data": {"taskId": TASK}})
    assert market.rows == [("taskmarket", "0.541000", tx(1), "escrowed")]
