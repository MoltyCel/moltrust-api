#!/usr/bin/env python3
"""Whoever tops up our wallets is one of us, and app/own_addresses.py says so.

The daily stats, the Weekly Proof and the USDC poller take a payment for a
customer's unless its sender is in OWN_ADDRESSES. Lars' wallet had topped up our
test wallet since 2026-09-14 and was not in the list, so its 5 USDC of 2026-10-23
were booked as revenue and removed by hand (ops FIX-EIGENE-WALLET-1223).

A forgotten wallet cannot be found in the list itself. The chain names it: nobody
else has a reason to send USDC to the test or the escrow wallet. This reads their
transfer history, adds up what each sender put in, and reports every sender that
is neither ours nor in KNOWN_FOREIGN.

    python -m scripts.check_own_wallet_funders

The lines before the last name the findings, the last line is their number, or
UNREADABLE. Exit 0, 1, 2.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.own_addresses import OWN_ADDRESSES  # noqa: E402
from scripts import wallet_reconcile as wr  # noqa: E402

# Address poisoning sends dust: 0.0002 USDC was the most one sender had put in by
# 2026-12-23. The smallest top-up was 1 USDC. In base units, per sender, summed.
MIN_UNITS = 100_000

# Senders that are not ours and pay into these wallets for a reason we know.
KNOWN_FOREIGN = {
    "0xddc6cc3e4d11c1f3527b867c7dad4ed9869c33f7":
        "TaskMarket contract, returns the escrow of a task (docs/taskmarket-escrow.md)",
}


def history(wallet: str) -> list[dict]:
    """Every token transfer of the wallet, proven complete.

    chain_outflows() comes first because it holds the history against the balance
    and raises when the index lags. Without it, a top-up that is not indexed yet
    would read as no top-up.
    """
    wr.chain_outflows(wallet)
    return wr._ankr_transfers(wallet, wr.ankr_multichain_url())


def funders(wallet: str, transfers: list[dict]) -> dict[str, int]:
    """Base units of real USDC each sender put into this wallet."""
    total: dict[str, int] = {}
    for t in transfers:
        sender = (t.get("fromAddress") or "").lower()
        if ((t.get("contractAddress") or "").lower() != wr.USDC
                or (t.get("toAddress") or "").lower() != wallet.lower()
                or sender == wallet.lower()):
            continue
        total[sender] = total.get(sender, 0) + int(t.get("valueRawInteger") or 0)
    return total


def findings(wallet: str, transfers: list[dict]) -> list[str]:
    return [f"{sender} sent {units / 10 ** 6:.6f} USDC to our {wr.GOVERNED[wallet]} and is not in "
            f"app/own_addresses.py: ours, or a stranger for KNOWN_FOREIGN?"
            for sender, units in sorted(funders(wallet, transfers).items())
            if units >= MIN_UNITS and sender not in OWN_ADDRESSES and sender not in KNOWN_FOREIGN]


def main() -> int:
    found, topped_up = [], 0
    for wallet in wr.GOVERNED:
        try:
            transfers = history(wallet)
        except Exception as e:  # noqa: BLE001 - whatever stopped the reading, nothing was measured
            # The type only: an HTTP error may carry the address with the key in it.
            print(f"UNREADABLE {wr.GOVERNED[wallet]}: {type(e).__name__}")
            return 2
        topped_up += sum(1 for units in funders(wallet, transfers).values() if units >= MIN_UNITS)
        found += findings(wallet, transfers)
    if not topped_up:
        # Both wallets were topped up in 2026. Nobody at all means a field was renamed.
        print("UNREADABLE no top-up found in either history")
        return 2
    for line in found:
        print(line)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
