"""The guard over the list of our own wallets (ops FIX-EIGENE-WALLET-1223)."""
from __future__ import annotations

import pathlib

import pytest
import yaml

from scripts import check_own_wallet_funders as c

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEST_WALLET, ESCROW = c.wr.GOVERNED
LARS_WALLET = "0x825c87f39ec42cfd717a1ed47764ad2a2c7d56a6"
MARKET = "0xddc6cc3e4d11c1f3527b867c7dad4ed9869c33f7"
STRANGER = "0x" + "a1" * 20
FAKE_USDC = "0x" + "11" * 20


def t(sender, to, usdc, contract=c.wr.USDC):
    return {"fromAddress": sender, "toAddress": to.lower(), "contractAddress": contract,
            "valueRawInteger": str(round(usdc * 10 ** 6))}


# The senders both wallets had by 2026-12-23, with their amounts.
AS_MEASURED = {
    TEST_WALLET: [t(LARS_WALLET, TEST_WALLET, 77), t(TEST_WALLET, ESCROW, 48.1),
                  t("0x4d248f51741b13460ba19e6091326fd50ad4a432", TEST_WALLET, 0.0002)],
    ESCROW: [t(LARS_WALLET, ESCROW, 3), t(TEST_WALLET, ESCROW, 48.1), t(MARKET, ESCROW, 5.41)],
}


@pytest.fixture
def chain(monkeypatch):
    def install(histories):
        monkeypatch.setattr(c, "history", lambda wallet: histories[wallet])
    return install


def test_silent_on_the_funders_of_2026(chain, capsys):
    chain(AS_MEASURED)
    assert c.main() == 0
    assert capsys.readouterr().out.split() == ["0"]


def test_red_when_the_list_lacks_a_wallet_that_tops_us_up(chain, monkeypatch, capsys):
    """The state before the fix."""
    monkeypatch.setattr(c, "OWN_ADDRESSES", c.OWN_ADDRESSES - {LARS_WALLET})
    chain(AS_MEASURED)
    assert c.main() == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == "2"
    assert LARS_WALLET in lines[0] and "77.000000" in lines[0] and "test-wallet" in lines[0]


def test_small_top_ups_of_one_sender_add_up():
    assert c.findings(TEST_WALLET, [t(STRANGER, TEST_WALLET, 0.06)]) == []
    assert len(c.findings(TEST_WALLET, [t(STRANGER, TEST_WALLET, 0.06)] * 2)) == 1


def test_only_real_usdc_that_came_in_counts():
    assert c.findings(TEST_WALLET, [t(STRANGER, TEST_WALLET, 50, contract=FAKE_USDC),
                                    t(TEST_WALLET, STRANGER, 50)]) == []


def test_the_spelling_of_an_address_does_not_matter():
    assert c.findings(TEST_WALLET, [t("0x" + LARS_WALLET[2:].upper(), TEST_WALLET, 5)]) == []


def test_an_unreadable_history_is_not_green_and_names_no_url(monkeypatch, capsys):
    def fail(wallet):
        raise RuntimeError("https://rpc.example/multichain/s3cret")
    monkeypatch.setattr(c, "history", fail)
    assert c.main() == 2
    out = capsys.readouterr().out
    assert out.startswith("UNREADABLE") and "s3cret" not in out


def test_a_history_without_any_top_up_is_not_green(chain, capsys):
    chain({TEST_WALLET: [], ESCROW: []})
    assert c.main() == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_the_history_is_held_against_the_balance_first(monkeypatch):
    calls = []
    monkeypatch.setattr(c.wr, "chain_outflows", lambda w: calls.append("balance"))
    monkeypatch.setattr(c.wr, "ankr_multichain_url", lambda: "https://rpc.example")
    monkeypatch.setattr(c.wr, "_ankr_transfers", lambda w, u: calls.append("transfers") or [])
    c.history(TEST_WALLET)
    assert calls == ["balance", "transfers"]


def test_no_exempt_sender_is_also_ours():
    assert not set(c.KNOWN_FOREIGN) & c.OWN_ADDRESSES
    assert all(a == a.lower() and why for a, why in c.KNOWN_FOREIGN.items())


def test_the_invariant_runs_the_check():
    inv = yaml.safe_load((ROOT / "docs/invariants/f-funders-of-our-wallets-are-own.yaml").read_text())
    assert "scripts.check_own_wallet_funders" in inv["abfrage"]["wert"]
    assert inv["tempo"] == "daily" and inv["schweregrad"] == "fail"
