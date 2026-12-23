"""MolTrust — USDC Deposit Verification on Base (L2)."""

import asyncpg
from web3 import Web3
from web3.exceptions import TransactionNotFound
import logging

log = logging.getLogger("moltrust.usdc")

# --- Config ---
from app.base_rpc import base_rpc_url
from app.internal_error import reference
from app.payment_address import payment_address

USDC_CONTRACT = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
USDC_DECIMALS = 6
CREDITS_PER_USDC = 100
MIN_CONFIRMATIONS = 5

# ERC-20 Transfer event topic
TRANSFER_TOPIC = Web3.keccak(text="Transfer(address,address,uint256)").hex()

_w3_cache = None

_HEX = frozenset("0123456789abcdef")


def canonical_tx_hash(value) -> str:
    """The one spelling of a transaction hash: 0x and 64 lower-case hex digits.

    A Base node resolves a hash as 32 bytes, so 0xabc.., 0xABC.., abc.. and
    ABC.. are one transaction. usdc_deposits.tx_hash is UNIQUE, and that
    constraint is the only thing that stops a second claim of the same
    transfer; it compares strings. Until 19.12.2026 /credits/deposit stored the
    caller's spelling, so one transfer could be claimed once per spelling
    (ops DEFEKT-DEPOSIT-1219). The poller writes the same form
    (monitor/hexutil.hex0x).

    Accepts an optional lower-case 0x prefix and either case of hex digits.
    Anything else raises ValueError; there is no repair of a malformed hash.
    """
    if not isinstance(value, str):
        raise ValueError("tx_hash must be a string")
    body = value[2:] if value.startswith("0x") else value
    body = body.lower()
    if len(body) != 64 or not set(body) <= _HEX:
        raise ValueError("tx_hash must be 32 bytes as 64 hex digits, optionally prefixed with 0x")
    return "0x" + body


def w3_client():
    """Der Client, beim ersten Gebrauch gebaut.

    Beim Import wuerde `base_rpc_url()` abbrechen, wenn BASE_RPC fehlt — und
    dieses Modul zu importieren ist keine Benutzung der Kette.
    """
    global _w3_cache
    if _w3_cache is None:
        _w3_cache = Web3(Web3.HTTPProvider(base_rpc_url()))
    return _w3_cache


async def verify_usdc_transfer(tx_hash: str) -> dict:
    """Verify a USDC transfer to MolTrust wallet on Base.
    
    Returns dict with: valid, tx_hash (canonical), from_address, usdc_amount,
    credits, block_number, error
    """
    result = {
        "valid": False, "tx_hash": None, "from_address": None, "usdc_amount": 0.0,
        "credits": 0, "block_number": None, "error": None,
    }

    try:
        tx_hash = canonical_tx_hash(tx_hash)
    except ValueError as e:
        result["error"] = str(e)
        return result
    result["tx_hash"] = tx_hash

    try:

        # Get transaction receipt
        import asyncio
        receipt = await asyncio.to_thread(w3_client().eth.get_transaction_receipt, tx_hash)
        if receipt is None:
            result["error"] = "Transaction not found. Is it confirmed?"
            return result

        # Check if tx was successful
        if receipt["status"] != 1:
            result["error"] = "Transaction failed (reverted)"
            return result

        # Check confirmations
        current_block = await asyncio.to_thread(lambda: w3_client().eth.block_number)
        confirmations = current_block - receipt["blockNumber"]
        if confirmations < MIN_CONFIRMATIONS:
            result["error"] = f"Need {MIN_CONFIRMATIONS} confirmations, have {confirmations}. Try again shortly."
            return result

        # Find USDC Transfer event to MolTrust wallet
        moltrust_addr = payment_address().lower()
        usdc_addr = USDC_CONTRACT.lower()

        for log_entry in receipt["logs"]:
            # Must be from USDC contract
            if log_entry["address"].lower() != usdc_addr:
                continue

            # Must be Transfer event
            if len(log_entry["topics"]) < 3:
                continue
            if log_entry["topics"][0].hex() != TRANSFER_TOPIC:
                continue

            # Decode from and to addresses from topics
            from_addr = "0x" + log_entry["topics"][1].hex()[-40:]
            to_addr = "0x" + log_entry["topics"][2].hex()[-40:]

            # Must be sent TO MolTrust wallet
            if to_addr.lower() != moltrust_addr:
                continue

            # Decode amount from data (uint256)
            raw_amount = int(log_entry["data"].hex(), 16)
            usdc_amount = raw_amount / (10 ** USDC_DECIMALS)
            credits = int(usdc_amount * CREDITS_PER_USDC)

            if credits < 1:
                result["error"] = f"Amount too small: {usdc_amount} USDC = {credits} credits"
                return result

            result["valid"] = True
            result["from_address"] = Web3.to_checksum_address(from_addr)
            result["usdc_amount"] = usdc_amount
            result["credits"] = credits
            result["block_number"] = receipt["blockNumber"]
            return result

        result["error"] = "No USDC transfer to MolTrust wallet found in this transaction"
        return result

    except TransactionNotFound:
        result["error"] = "Transaction not found. Is it confirmed?"
        return result
    except Exception as e:
        result["error"] = f"The transaction could not be read from Base. {reference('usdc deposit', e)}"
        return result


DEPOSIT_RECEIPT_PATH = "credits/deposit"


async def claim_transfer(conn, tx_hash: str, usdc_amount: float) -> bool:
    """Claim a transfer to BASE_ADDR for a deposit. False if any rail has it.

    BASE_ADDR is also the x402 payTo, and MoltGuard claims every transfer it
    accepts in x402_receipts (PRIMARY KEY tx_hash, lower case; claimTxHash in
    moltguard src/services/x402-verify.ts). A deposit that claims the same row
    makes the two rails exclusive: one transfer pays for one thing (ops
    KLASSEN-SWEEP-1219, K6-04). Call it inside the transaction that grants the
    credits, so a refused grant also gives the claim back.
    """
    claimed = await conn.fetchval(
        """INSERT INTO x402_receipts (tx_hash, path, amount_usdc)
           VALUES ($1, $2, $3)
           ON CONFLICT (tx_hash) DO NOTHING
           RETURNING 1""",
        canonical_tx_hash(tx_hash), DEPOSIT_RECEIPT_PATH, usdc_amount,
    )
    return claimed == 1


async def record_deposit(conn, tx_hash: str, from_address: str, to_did: str,
                         usdc_amount: float, credits: int, block_number: int) -> bool:
    """Record a deposit in the database. Returns False if tx_hash already claimed.

    The hash is stored in canonical form (canonical_tx_hash), whatever the
    caller passes, so UNIQUE(tx_hash) sees every spelling of one transaction.
    Only a unique violation means "already claimed"; any other database error
    propagates. Until 19.12.2026 every exception read as "already claimed".

    A hash that an x402 rail already redeemed counts as claimed too
    (claim_transfer). The caller runs this inside its transaction and raises
    on False, which rolls back the usdc_deposits row as well.
    """
    tx_hash = canonical_tx_hash(tx_hash)
    try:
        await conn.execute(
            """INSERT INTO usdc_deposits
               (tx_hash, from_address, to_did, usdc_amount, credits_granted, block_number)
               VALUES ($1, $2, $3, $4, $5, $6)""",
            tx_hash, from_address, to_did, usdc_amount, credits, block_number,
        )
    except asyncpg.exceptions.UniqueViolationError:
        return False
    return await claim_transfer(conn, tx_hash, usdc_amount)


async def get_deposits(conn, did: str, limit: int = 50) -> list[dict]:
    """Return deposit history for a DID."""
    rows = await conn.fetch(
        """SELECT tx_hash, from_address, usdc_amount, credits_granted,
                  block_number, claimed_at
           FROM usdc_deposits WHERE to_did = $1
           ORDER BY claimed_at DESC LIMIT $2""",
        did, limit,
    )
    return [
        {
            "tx_hash": r["tx_hash"],
            "basescan_url": f"https://basescan.org/tx/{r['tx_hash']}",
            "from_address": r["from_address"],
            "usdc_amount": float(r["usdc_amount"]),
            "credits_granted": r["credits_granted"],
            "block_number": r["block_number"],
            "claimed_at": r["claimed_at"].isoformat() if r["claimed_at"] else None,
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# solvency_usdc_v0 — minimal recomputable on-chain USDC solvency.
# Spec: docs/solvency-usdc-v0.md (v0.1.0). Pure, deterministic, NO cache.
# Intentionally independent of wallet_score / shadow_score (Path C only).
# ---------------------------------------------------------------------------

SOLVENCY_USDC_V0_VERSION = "0.1.0"
# Documented saturation ceiling (USDC). Chosen high enough not to bind for
# normal accounts, so the value is effectively the rounded on-chain USDC sum.
SOLVENCY_USDC_V0_CAP = 1_000_000


def compute_solvency_usdc_v0(deposits: list[dict]) -> dict:
    """Deterministic solvency value from recorded on-chain USDC deposits.

    Formula (v0.1.0):  clamp(round(SUM(usdc_amount)), 0, CAP)

    `deposits` is the list returned by get_deposits(): each item is a
    Base-mainnet USDC transfer to the MolTrust deposit wallet that was
    verified with >= MIN_CONFIRMATIONS (5) at claim time. The value is
    recomputable by any third party — re-fetch each tx_hash from a Base RPC,
    decode the USDC Transfer event, sum the amounts, apply the formula.
    See scripts/verify-solvency.py for an independent reference implementation.
    """
    raw_sum = sum(float(d.get("usdc_amount", 0.0)) for d in deposits)
    score = max(0, min(SOLVENCY_USDC_V0_CAP, round(raw_sum)))
    return {
        "version": SOLVENCY_USDC_V0_VERSION,
        "solvency_usdc_v0": score,
        "onchain_usdc_sum": round(raw_sum, 6),
        "cap": SOLVENCY_USDC_V0_CAP,
        "deposit_count": len(deposits),
    }
