"""Book a payment before it is sent, then ask the chain what became of it.

A script that pays by EIP-3009 (x402) hands out a signed authorization. From
that moment the money can move, whatever the server answers: on 2026-12-14
GET /api/agent/score answered 402 tx_not_settled and the 0.01 USDC had left the
wallet. x402_self_payment.py and gate_proof.py booked on HTTP 200 only, so a
payment like that one never reached pool_spend (ops FIX-ZAHLUNG-BUCHEN-1223).

So the row is written first, under the nonce of the authorization, and only
then is anything sent. No row, no payment. Afterwards the status code decides
nothing about the booking. USDC itself records which nonces were used
(authorizationState), and there are three answers:

    MOVED      the nonce is used, the row stays
    NOT_MOVED  the nonce is unused and the authorization has expired, so it can
               never be used; the row is taken back
    UNKNOWN    the chain could not be read; the row stays, and the script says so

A run that is killed in between leaves a row without a transfer. The
reconciliation lists that one by row. The opposite, money out and no row, is
the case this file exists to rule out.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from scripts.wallet_reconcile import GOVERNED, UA, USDC, _base_rpc_configured  # noqa: E402

# No host and no password: the local socket, where PostgreSQL knows the account.
DSN = "postgresql://moltstack@/moltstack"

MOVED, NOT_MOVED, UNKNOWN = "moved", "not-moved", "unknown"

# authorizationState(address,bytes32) -> bool, EIP-3009.
AUTHORIZATION_STATE = "0xe94a0102"
POLL_SECONDS = 5
# Past validBefore by this much, on the chain's own clock, before an unused
# nonce is called dead.
EXPIRY_MARGIN = 30
# An offer names its own validity. Waiting ends here even if it names a day.
MAX_WAIT_SECONDS = 1200


class NotBooked(RuntimeError):
    """The row could not be written. Nothing may be sent."""


def _execute(sql: str, args: tuple) -> int:
    import psycopg2  # imported late: a dry run works without a database

    with psycopg2.connect(os.environ.get("DATABASE_URL", DSN)) as conn, conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.rowcount


def probe() -> None:
    """Raises when pool_spend cannot be reached."""
    _execute("SELECT 1 FROM pool_spend LIMIT 1", ())


def pool_of(wallet: str) -> str:
    """The pool a governed wallet spends from. Any other wallet is refused."""
    for address, pool in GOVERNED.items():
        if address.lower() == wallet.lower():
            return pool
    raise NotBooked(f"{wallet} is not a governed wallet")


def book(wallet: str, usdc: str, tx: str, purpose: str, state: str = "spent") -> bool:
    """One row for one transfer. False when that transfer already has one."""
    n = _execute(
        "INSERT INTO pool_spend (pool, usdc, tx_hash, purpose, state, spent_at, recorded_at) "
        "VALUES (%s, %s, %s, %s, %s, now(), now()) ON CONFLICT DO NOTHING",
        (pool_of(wallet), usdc, tx, purpose, state))
    return n == 1


def known(tx: str) -> bool:
    """A row carries this hash, or names it as the deposit behind its escrow."""
    return _execute("SELECT 1 FROM pool_spend WHERE lower(tx_hash) = %s OR position(%s in lower(purpose)) > 0",
                    (tx.lower(), tx.lower())) > 0


def rename(old_tx: str, new_tx: str) -> bool:
    """Give a row the hash its transfer is looked up by."""
    return _execute("UPDATE pool_spend SET tx_hash = %s WHERE tx_hash = %s", (new_tx, old_tx)) == 1


def _take_back(tx: str) -> None:
    _execute("DELETE FROM pool_spend WHERE tx_hash = %s", (tx,))


def rpc(method: str, params: list):
    """Our own node only. A missing or failing one is an error, not a no."""
    url = _base_rpc_configured()
    if not url.startswith("https://"):
        raise RuntimeError("BASE_RPC fehlt")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers={**UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310  # nosec B310 - scheme checked above
        res = json.loads(r.read())
    if res.get("result") is None:
        raise RuntimeError(f"{method}: {str(res.get('error'))[:120]}")
    return res["result"]


def authorization_state(payer: str, nonce: str) -> tuple[bool, int]:
    """(used, block time), both read at the same block."""
    head = rpc("eth_getBlockByNumber", ["latest", False])
    data = (AUTHORIZATION_STATE + payer.lower().removeprefix("0x").rjust(64, "0")
            + nonce.lower().removeprefix("0x").rjust(64, "0"))
    used = rpc("eth_call", [{"to": USDC, "data": data}, head["number"]])
    return int(used, 16) == 1, int(head["timestamp"], 16)


def what_became_of(payer: str, nonce: str, valid_before: int) -> tuple[str, str]:
    """(MOVED | NOT_MOVED | UNKNOWN, reason). Waits until one of them is certain."""
    waited, reason = 0, "keine Antwort"
    limit = min(max(valid_before - int(time.time()), 0) + 120, MAX_WAIT_SECONDS)
    while True:
        try:
            used, block_time = authorization_state(payer, nonce)
            if used:
                return MOVED, "Nonce auf der Kette verbraucht"
            if block_time > valid_before + EXPIRY_MARGIN:
                return NOT_MOVED, "Autorisierung abgelaufen und nie eingezogen"
            reason = "Autorisierung noch gueltig"
        except Exception as exc:  # noqa: BLE001 - an unreadable chain is an answer of its own
            # The type only: the text of a URL error can carry the RPC key.
            reason = f"Kette nicht lesbar ({type(exc).__name__})"
        if waited >= limit:
            return UNKNOWN, reason
        if waited == 0:
            print(f"pool_spend    : warte auf die Kette, hoechstens {limit} s ({reason})")
        time.sleep(POLL_SECONDS)
        waited += POLL_SECONDS


def pay(send, *, payer: str, nonce: str, valid_before: int, usdc: str, purpose: str):
    """Book, send, settle the booking. Returns what `send` returned.

    Raises NotBooked before anything is sent when the row cannot be written,
    and whatever `send` raised after the booking has been settled.
    """
    tx = f"nonce:{nonce}"
    try:
        fresh = book(payer, usdc, tx, purpose)
    except NotBooked:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever failed, there is no row
        raise NotBooked(f"{type(exc).__name__}: {exc}") from exc
    if not fresh:
        raise NotBooked(f"{tx} steht schon in pool_spend")
    print(f"pool_spend    : gebucht vor dem Senden ({usdc} USDC, {purpose})")
    try:
        return send()
    finally:
        _settle(payer, nonce, valid_before, tx, usdc, purpose)


def _settle(payer: str, nonce: str, valid_before: int, tx: str, usdc: str, purpose: str) -> None:
    outcome, reason = what_became_of(payer, nonce, valid_before)
    if outcome == MOVED:
        print(f"pool_spend    : Buchung bestaetigt, {reason}")
        return
    if outcome == NOT_MOVED:
        try:
            _take_back(tx)
            print(f"pool_spend    : Buchung zurueckgenommen, {reason}")
            return
        except Exception as exc:  # noqa: BLE001
            reason += f", Ruecknahme gescheitert ({type(exc).__name__})"
    print(f"pool_spend    : UNGEPRUEFT, {reason}. Die Zeile bleibt stehen: "
          f"{tx} / {usdc} USDC / {purpose}", file=sys.stderr)
