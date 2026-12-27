#!/usr/bin/env python3
"""Run a taskmarket command that costs money, and book what it moved.

    python3 scripts/taskmarket_pay.py --purpose "bounty-r6 Gruppe 1" -- \\
        taskmarket task create --reward 0.541 --duration 72 --description "…"
    python3 scripts/taskmarket_pay.py --purpose "bounty-r6 Annahme" -- \\
        taskmarket task accept-submissions 0x… --winner 0x…:10000

The command after `--` runs unchanged, `npx -y @lucid-agents/taskmarket@<version>`
included. The taskmarket CLI pays from 0xa175 and writes nothing into
pool_spend. Two escrows of round 5 (1.082 USDC) and five acceptance fees were
therefore never booked, and nobody noticed for ten weeks (ops
GELD-ABGLEICH-1216, FIX-ZAHLUNG-BUCHEN-1223).

What is booked comes from the chain and not from the CLI's answer: every USDC
transfer that left 0xa175 between the block before the command and the block
after it, one row each, also when the command failed. The balance has to agree
with the transfers found, otherwise the run ends with an error.

A deposit for `task create`, `task update` or `campaign top-up` is booked as
`escrowed`, a fee of 0.001 USDC as `spent`. The row of a new task carries the
escrow transaction the market names, because scripts/escrow_reconcile.py finds
the task through it. Until the market names one, it carries the deposit.

Exit: the command's own code; 2 nothing was run (book or chain not readable);
3 the command ran and the booking is incomplete, with the lines to add by hand.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from scripts import payment_booking as pb  # noqa: E402
from scripts.wallet_reconcile import GOVERNED, UA, USDC  # noqa: E402

WALLET = next(w for w, pool in GOVERNED.items() if pool == "taskmarket")
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
MARKET = "https://api.taskmarket.dev/api/tasks/"

# The market's fee per action, in base units (docs/taskmarket-escrow.md).
FEE_UNITS = 1000
# Commands whose payment is a deposit that can come back.
DEPOSITS = {("task", "create"), ("task", "update"), ("campaign", "top-up")}

POLL_SECONDS = 5
# After a command that succeeded, the transfer is on the chain already; this is
# room for a slow node. After one that failed, the signed authorization stays
# valid for a while and can still be used, so the look goes on for longer.
WAIT_OK = 60
WAIT_FAILED = 330


def is_cli(command: list[str]) -> bool:
    """The taskmarket CLI, by name or through npx. Nothing else is run here."""
    if not command:
        return False
    if os.path.basename(command[0]) == "taskmarket":
        return True
    return (os.path.basename(command[0]) == "npx" and
            any(re.fullmatch(r"@lucid-agents/taskmarket(@[\w.\-]+)?", c) for c in command[1:4]))


def is_deposit(command: list[str]) -> bool:
    return any(pair in DEPOSITS for pair in zip(command, command[1:]))


def creates(command: list[str]) -> bool:
    return ("task", "create") in zip(command, command[1:])


def _pad(address: str) -> str:
    return "0x" + address.lower().removeprefix("0x").rjust(64, "0")


def balance(block: str) -> int:
    return int(pb.rpc("eth_call", [{"to": USDC, "data": "0x70a08231" + _pad(WALLET)[2:]}, block]), 16)


def transfers(first: int, last: int) -> tuple[list[dict], int]:
    """(USDC that left the wallet, units that came in), blocks first..last."""
    span = {"address": USDC, "fromBlock": hex(first), "toBlock": hex(last)}
    out = pb.rpc("eth_getLogs", [{**span, "topics": [TRANSFER, _pad(WALLET)]}])
    into = pb.rpc("eth_getLogs", [{**span, "topics": [TRANSFER, None, _pad(WALLET)]}])
    rows = [{"tx": log["transactionHash"], "units": int(log["data"], 16)} for log in out]
    return [r for r in rows if r["units"]], sum(int(log["data"], 16) for log in into)


def moved_since(start: int, before: int, ended: int, wait: int, expect: bool) -> tuple[list[dict], str | None]:
    """(outflows after block `start`, None), or a reason in place of None when
    the balance does not prove that these are all of them.

    With `expect` it returns once something is found and the node has reached
    the second the command ended in: a command can pay several times, and a
    node that lags shows the first payment and is consistent with itself.
    Otherwise it looks until `wait` seconds have passed. What was seen is
    returned either way: a transfer that is there gets its row.
    """
    waited, seen = 0, {}
    while True:
        try:
            latest = pb.rpc("eth_getBlockByNumber", ["latest", False])
            head = int(latest["number"], 16)
            rows, came_in = transfers(start + 1, head) if head > start else ([], 0)
            seen.update({r["tx"]: r for r in rows})
            now = balance(hex(head))
            if before - sum(r["units"] for r in rows) + came_in != now:
                problem = f"Kontostand {now} passt nicht zu den gefundenen Transfers"
            elif int(latest["timestamp"], 16) < ended:
                problem = "der Knoten hinkt nach"
            else:
                problem = None
        except Exception as exc:  # noqa: BLE001 - looked at again until the time is up
            problem = f"Kette nicht lesbar ({type(exc).__name__})"
        if waited >= wait or (problem is None and seen and expect):
            return list(seen.values()), problem
        time.sleep(POLL_SECONDS)
        waited += POLL_SECONDS


def escrow_tx(task_id: str) -> str | None:
    """The escrow transaction the market names for this task."""
    req = urllib.request.Request(MARKET + task_id, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310  # nosec B310 - MARKET is a https constant
        doc = json.loads(r.read())
    doc = doc.get("data", doc)
    tx = str(doc.get("escrowTxHash") or "").lower()
    return tx if re.fullmatch(r"0x[0-9a-f]{64}", tx) else None


def task_of(command: list[str], stdout: str) -> str | None:
    """The task a command is about: created by it, or named in it."""
    if not creates(command):
        return next((w for w in command if re.fullmatch(r"0x[0-9a-fA-F]{64}", w)), None)
    try:
        task_id = str((json.loads(stdout).get("data") or {}).get("taskId") or "")
    except (ValueError, AttributeError):
        return None
    return task_id if re.fullmatch(r"0x[0-9a-fA-F]{64}", task_id) else None


def usdc(units: int) -> str:
    return f"{units // 10 ** 6}.{units % 10 ** 6:06d}"


def book_all(rows: list[dict], command: list[str], purpose: str, task_id: str | None) -> int:
    """One row per transfer. Returns how many could not be booked."""
    missing = 0
    for r in rows:
        deposit = is_deposit(command) and r["units"] > FEE_UNITS
        state = "escrowed" if deposit else "spent"
        text = f"{purpose} ({'Escrow' if deposit else 'Gebuehr' if r['units'] <= FEE_UNITS else 'Zahlung'}"
        text += f", {task_id}" if task_id else ""
        # The row may move on to the escrow transaction; the deposit stays readable.
        text += f", Einzahlung {r['tx']})" if deposit else ")"
        try:
            fresh = not pb.known(r["tx"]) and pb.book(WALLET, usdc(r["units"]), r["tx"], text, state)
        except Exception as exc:  # noqa: BLE001 - said out loud below, with everything needed
            missing += 1
            print(f"pool_spend    : NICHT GEBUCHT ({type(exc).__name__}). Von Hand nachtragen: "
                  f"{r['tx']} / {usdc(r['units'])} USDC / {state} / {text}", file=sys.stderr)
            continue
        print(f"pool_spend    : {'gebucht' if fresh else 'stand schon da'}: "
              f"{usdc(r['units'])} USDC, {state}, {r['tx']}", file=sys.stderr)
        # Only the creation: the market names one escrow transaction per task,
        # and it belongs to the first deposit, not to a top-up.
        if fresh and deposit and task_id and creates(command):
            name_escrow(r["tx"], task_id)
    return missing


def name_escrow(deposit_tx: str, task_id: str) -> None:
    """Move the row from the deposit to the escrow transaction of the task."""
    for attempt in range(WAIT_OK // POLL_SECONDS):
        if attempt:
            time.sleep(POLL_SECONDS)
        try:
            tx = escrow_tx(task_id)
            if tx is None:
                continue
            if tx != deposit_tx.lower():
                pb.rename(deposit_tx, tx)
            print(f"pool_spend    : Escrow-Transaktion {tx}", file=sys.stderr)
            return
        except Exception:  # noqa: BLE001, S112  # nosec B112 - asked again; the row exists either way
            continue
    print(f"pool_spend    : der Markt nennt keine Escrow-Transaktion zu {task_id}. Die Zeile steht unter "
          f"der Einzahlung {deposit_tx}, escrow_reconcile.py findet die Aufgabe so nicht.", file=sys.stderr)


def run_cli(command: list[str]) -> tuple[int, str]:
    """(exit code, stdout). stderr and stdin stay with the terminal: the CLI
    asks there. Ctrl-C ends the CLI and not the booking."""
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as p:  # noqa: S603  # nosec B603 - is_cli()
        try:
            stdout, _ = p.communicate()
        except KeyboardInterrupt:
            stdout, _ = p.communicate()
    return p.returncode, stdout or ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run a paying taskmarket command and book its transfers.")
    ap.add_argument("--purpose", required=True, help="Written to pool_spend; the budgets read its beginning.")
    ap.add_argument("command", nargs=argparse.REMAINDER, help="-- taskmarket …")
    args = ap.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not is_cli(command):
        print("Nach -- steht der Aufruf von taskmarket oder npx @lucid-agents/taskmarket.", file=sys.stderr)
        return 2

    # Both sides have to answer before money moves.
    try:
        pb.probe()
        start = int(pb.rpc("eth_blockNumber", []), 16)
        before = balance(hex(start))
    except Exception as exc:  # noqa: BLE001
        print(f"Nicht ausgefuehrt: Buch oder Kette nicht lesbar ({type(exc).__name__}).", file=sys.stderr)
        return 2

    code, stdout = run_cli(command)
    print(stdout, end="")
    ok = code == 0

    rows, problem = moved_since(start, before, int(time.time()), WAIT_OK if ok else WAIT_FAILED, expect=ok)
    missing = book_all(rows, command, args.purpose, task_of(command, stdout))
    if problem:
        print(f"pool_spend    : UNGEPRUEFT ({problem}). Abfluesse von {WALLET} ab Block {start + 1} "
              f"mit dem Buch vergleichen, Zweck: {args.purpose}", file=sys.stderr)
    if problem or missing:
        return 3
    if not rows:
        print("pool_spend    : keine Zahlung auf der Kette, nichts zu buchen", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
