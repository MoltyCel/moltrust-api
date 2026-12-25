#!/usr/bin/env python3
"""The wallet history MoltGuard scores from is readable (ops DEFEKT-BLOCKSCOUT-403-1225).

Asks the internal routes of app/base_history.py on this host, GET only:

  1. an address with far more than 1000 transactions on Base yields the newest
     1000, the read MoltGuard starts every wallet with,
  2. the wallet that holds our own ERC-8004 agent yields that agent id,
  3. a request that carries a proxy header, as everything from outside does, is
     refused.

The lines name the findings, the last line is their number. A route that does
not answer is a finding. Exit 0 without findings, 1 with.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/internal/base"
ACTIVE = "0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045"
WANTED = 1000
REGISTRY = "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432"
HOLDER, AGENT_ID = "0x8e4cd1e31b4d4114c811e41bd4a01002baec5ee6", "21023"

TRANSACTIONS = f"/transactions/{ACTIVE}?order=desc&limit={WANTED}"
TOKENS = f"/tokens/{HOLDER}?contract={REGISTRY}"


def ask(path: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "MolTrust-Selftest/1.0", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # nosec B310 - fixed loopback URL
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _field(answer: tuple[int, str], name: str) -> tuple[list | None, str]:
    """The list `name` of a 200 answer, or None and what came instead."""
    status, body = answer
    try:
        data = json.loads(body)
    except ValueError:
        return None, f"HTTP {status}, no JSON"
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get(name), list):
        reason = data.get("reason") if isinstance(data, dict) else None
        return None, f"HTTP {status}, {reason or 'no list ' + name}"
    return data[name], ""


def findings(asker=ask) -> list[str]:
    found = []
    try:
        txs, why = _field(asker(TRANSACTIONS), "transactions")
        if txs is None:
            found.append(f"transactions not readable: {why}")
        elif len(txs) != WANTED:
            found.append(f"{len(txs)} transactions for an address that has more than {WANTED}")
        ids, why = _field(asker(TOKENS), "token_ids")
        if ids is None:
            found.append(f"tokens not readable: {why}")
        elif AGENT_ID not in ids:
            found.append(f"agent {AGENT_ID} is missing among the {len(ids)} tokens of its holder")
        status, _ = asker(TRANSACTIONS, {"X-Real-IP": "192.0.2.1"})
        if status != 404:
            found.append(f"a request from outside is answered with HTTP {status} instead of 404")
    except OSError as exc:
        found.append(f"API not reachable: {type(exc).__name__}")
    return found


def main(asker=ask) -> int:
    found = findings(asker)
    for line in found:
        print(line)
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
