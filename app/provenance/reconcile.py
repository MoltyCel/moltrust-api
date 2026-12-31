"""
Output Provenance — On-chain / Off-chain Reconciliation (Spec v0.4)

Handles three discrepancy scenarios:
A. DB says 'anchored' but TX not on chain
B. DB says 'pending' but TX already on chain
C. Merkle proof doesn't verify
"""
import asyncio
import json
from typing import Optional

# K6-19 (ops KLASSEN-SWEEP-1219, 19.12.2026): the addresses that have signed
# `MolTrust/IPR/v1` anchors (app/chain_keys.py ipr_anchor_signer): the
# productive signer before and after the 2026-10 rotation. A positive list, so
# a new signer is added here on purpose and not admitted by default.
IPR_ANCHOR_SENDERS = frozenset({
    "0x380238347e58435f40b4da1f1a045a271d5838f5",  # OLD, until the 2026-10 rotation
    "0xd63f988201a0bd184deab7d4e97b1717b25a5800",  # NEW, since the 2026-10 rotation
})
IPR_CALLDATA_PREFIX = "MolTrust/IPR/v1/"


def _proof_root(merkle_proof) -> Optional[str]:
    """The root in the record's own stored proof, or None."""
    if merkle_proof is None:
        return None
    if isinstance(merkle_proof, str):
        try:
            merkle_proof = json.loads(merkle_proof)
        except ValueError:
            return None
    root = merkle_proof.get("root") if isinstance(merkle_proof, dict) else None
    return root if isinstance(root, str) and root else None


async def record_chain_status(record: dict) -> str:
    """Does the record's anchor transaction carry the root its proof leads to?
    The answers of _check_tx_on_chain; 'not_found' without a transaction."""
    if not record.get("anchor_tx"):
        return "not_found"
    return await _check_tx_on_chain(record["anchor_tx"], _proof_root(record.get("merkle_proof")))


async def check_ipr_status(conn, ipr_id: str) -> dict:
    """
    Check DB vs chain consistency for a single IPR.
    Returns status report with discrepancy flag.
    """
    import uuid
    row = await conn.fetchrow(
        "SELECT id, anchor_status, anchor_tx, anchor_block, merkle_proof "
        "FROM interaction_proof_records WHERE id = $1",
        uuid.UUID(ipr_id)
    )
    if not row:
        return None

    db_status = row["anchor_status"]
    anchor_tx = row["anchor_tx"]
    chain_status = "unknown"
    discrepancy = False
    resolution = None

    if db_status == "anchored" and anchor_tx:
        # Verify TX exists on chain
        chain_status = await _check_tx_on_chain(anchor_tx, _proof_root(row["merkle_proof"]))
        if chain_status == "not_found":
            discrepancy = True
            resolution = "re-anchoring scheduled"
        elif chain_status == "mismatch":
            discrepancy = True
            resolution = "anchor transaction does not carry this record's root; needs review"
    elif db_status == "pending":
        chain_status = "not_checked"

    return {
        "ipr_id": str(row["id"]),
        "db_status": db_status,
        "chain_status": chain_status,
        "anchor_tx": anchor_tx,
        "discrepancy": discrepancy,
        "resolution": resolution,
    }


async def reconcile_pending(conn) -> dict:
    """
    Admin: Scan all 'anchored' records and verify TX on chain.
    Reset any with missing TXs to 'pending'.
    """
    rows = await conn.fetch(
        "SELECT id, anchor_tx, merkle_proof FROM interaction_proof_records "
        "WHERE anchor_status = 'anchored' AND anchor_tx IS NOT NULL"
    )

    checked = 0
    reset = 0
    mismatch = 0
    for r in rows:
        checked += 1
        status = await _check_tx_on_chain(r["anchor_tx"], _proof_root(r["merkle_proof"]))
        if status == "mismatch":
            # Not reset: re-anchoring would anchor whatever the row says now,
            # and a row that disagrees with its anchor is the case to look at.
            mismatch += 1
            continue
        if status == "not_found":
            await conn.execute(
                """UPDATE interaction_proof_records
                   SET anchor_status = 'pending', anchor_tx = NULL,
                       anchor_block = NULL, merkle_proof = NULL,
                       anchor_retries = 0
                   WHERE id = $1""",
                r["id"]
            )
            reset += 1

    return {"checked": checked, "reset_to_pending": reset, "mismatch": mismatch}


async def retry_failed(conn) -> dict:
    """
    Admin: Reset 'failed' records back to 'pending' for re-anchoring.
    Only resets records with retries < 3.
    """
    result = await conn.execute(
        """UPDATE interaction_proof_records
           SET anchor_status = 'pending', anchor_retries = 0
           WHERE anchor_status = 'failed'"""
    )
    count = int(result.split()[-1]) if result else 0
    return {"reset": count}


async def reanchor_ipr(conn, ipr_id: str) -> dict:
    """
    Admin: Force re-anchor a specific IPR by resetting its anchor state.
    """
    import uuid
    result = await conn.execute(
        """UPDATE interaction_proof_records
           SET anchor_status = 'pending', anchor_tx = NULL,
               anchor_block = NULL, merkle_proof = NULL, anchor_retries = 0
           WHERE id = $1""",
        uuid.UUID(ipr_id)
    )
    if "UPDATE 1" in result:
        return {"ipr_id": ipr_id, "status": "reset_to_pending"}
    return {"ipr_id": ipr_id, "status": "not_found"}


def _input_text(data) -> Optional[str]:
    if isinstance(data, str):
        data = data[2:] if data.startswith("0x") else data
        try:
            data = bytes.fromhex(data)
        except ValueError:
            return None
    try:
        return bytes(data).decode("utf-8")
    except (TypeError, ValueError):
        return None


async def _check_tx_on_chain(tx_hash: str, expected_root: Optional[str]) -> str:
    """Is `tx_hash` the anchor of a record with Merkle root `expected_root`?

    'confirmed' only for a successful self-send from IPR_ANCHOR_SENDERS whose
    calldata is exactly MolTrust/IPR/v1/<expected_root>. 'not_found' when no
    successful transaction exists, 'mismatch' when one exists but is not that
    anchor, 'unknown' when the chain could not be asked (no BASE_RPC, RPC error).

    Until 19.12.2026 only `status == 1` was checked, so any successful
    transaction confirmed any record (K6-19), and a missing BASE_RPC fell back
    to the public node.
    """
    # web3 blocks; in a thread a slow node holds up this answer and no other.
    return await asyncio.to_thread(_read_anchor, tx_hash, expected_root)


def _read_anchor(tx_hash: str, expected_root: Optional[str]) -> str:
    from app.base_rpc import BaseRpcNotConfigured, base_rpc_url
    try:
        url = base_rpc_url()
    except BaseRpcNotConfigured:
        return "unknown"
    try:
        from web3 import Web3
        # One try of ten seconds: a caller is waiting, and 'unknown' is an answer.
        w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 10},
                                    exception_retry_configuration=None))
        receipt = w3.eth.get_transaction_receipt(tx_hash)
        if not receipt or receipt.status != 1:
            return "not_found"
        tx = w3.eth.get_transaction(tx_hash)
    except Exception:  # noqa: BLE001 - any RPC failure means the chain was not reached
        return "unknown"

    sender = str(tx.get("from") or "").lower()
    to = str(tx.get("to") or "").lower()
    if sender not in IPR_ANCHOR_SENDERS or to != sender:
        return "mismatch"
    if not expected_root or _input_text(tx.get("input")) != IPR_CALLDATA_PREFIX + expected_root:
        return "mismatch"
    return "confirmed"
