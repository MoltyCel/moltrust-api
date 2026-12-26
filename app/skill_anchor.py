"""Anchors the skill credentials MoltGuard issued (ops FIX-SKILL-ANKER-SCHLUESSEL-1225).

MoltGuard answers POST /vc/skill/issue, stores the credential in
skill_credentials and holds no wallet key. The scheduler in app/main.py calls
`run_once` every RUN_INTERVAL_MIN minutes: one transaction per credential, with
the key and the daily budget of every other anchor (anchor_calldata_for_agents).
GET /guard/skill/anchor/{hash} reads the two columns written here.

- Only a mined transaction is recorded, so a sent one is remembered until its
  receipt is there and is not sent twice. The memory is the process: a restart
  in that minute can cost a second anchor for the same hash, which is harmless.
- A failed attempt has used a slot of the day. The next one waits, twice as long
  each time up to an hour, so an RPC outage does not use up the budget.

A credential still without an anchor after an hour turns
docs/invariants/c-skill-credentials-anchored.yaml red.
"""
from __future__ import annotations

import asyncio
import logging
import time

from app.anchor_guard import TEST_PLATFORM

logger = logging.getLogger("moltrust.skill_anchor")

RUN_INTERVAL_MIN = 5
PER_RUN = 10
RETRY_MAX_S = 3600
# A transaction without a receipt after this time was dropped; send a new one.
RESEND_AFTER_S = 3600
# Short, because a restart of the API waits for it. A block takes two seconds.
RECEIPT_TIMEOUT_S = 10

# Test agents and agents of the basic version (app/basic_version.py) are left out
# here, so that they do not fill the run. The door refuses them as well. A hash of any other form is not anchored and is reported
# by the invariant.
PENDING_SQL = """
    SELECT s.skill_hash, s.agent_did FROM skill_credentials s
     WHERE s.anchor_tx IS NULL
       AND s.skill_hash ~ '^sha256:[0-9a-f]{64}$'
       AND NOT EXISTS (SELECT 1 FROM agents a
                        WHERE a.did = s.agent_did
                          AND lower(btrim(coalesce(a.platform, ''))) = $1)
       AND NOT EXISTS (SELECT 1 FROM basic_version_agents b WHERE b.did = s.agent_did)
     ORDER BY s.issued_at
     LIMIT $2"""

_sent: dict[str, tuple[str, float]] = {}  # skill hash -> transaction, time it was sent
_failures = 0
_not_before = 0.0


def calldata(skill_hash: str) -> str:
    return "MolTrust/SkillVC/1 SHA256:" + skill_hash.removeprefix("sha256:")


def mined_block(tx_hash: str) -> int | None:
    """The block of a successful transaction, None while there is none."""
    from web3 import Web3
    from web3.exceptions import TimeExhausted

    from app.base_rpc import base_rpc_url
    w3 = Web3(Web3.HTTPProvider(base_rpc_url()))
    try:
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=RECEIPT_TIMEOUT_S)
    except TimeExhausted:
        return None
    return receipt.blockNumber if receipt.status == 1 else None


async def run_once(pool) -> int:
    """Anchor what is waiting. Returns the number of anchors recorded."""
    global _failures, _not_before
    if pool is None:
        return 0
    from app import basic_version
    from app import main as m

    async with pool.acquire() as conn:
        await basic_version.ensure_table(conn)
        rows = await conn.fetch(PENDING_SQL, TEST_PLATFORM, PER_RUN)
    recorded = 0
    for row in rows:
        skill_hash = row["skill_hash"]
        if skill_hash not in _sent:
            if time.monotonic() < _not_before:
                break
            async with pool.acquire() as conn:
                tx_hash, status = await m.anchor_calldata_for_agents(
                    conn, [row["agent_did"]], calldata(skill_hash))
            if not tx_hash:
                _failures += 1
                wait = min(RUN_INTERVAL_MIN * 60 * 2 ** (_failures - 1), RETRY_MAX_S)
                _not_before = time.monotonic() + wait
                logger.warning("skill credential %s not anchored: %s, next attempt in %s min",
                               skill_hash, status, wait // 60)
                break
            _failures = 0
            _sent[skill_hash] = (tx_hash, time.monotonic())

        tx_hash, sent_at = _sent[skill_hash]
        block = await asyncio.to_thread(mined_block, tx_hash)
        if block is None:
            logger.warning("skill credential %s: %s is not mined", skill_hash, tx_hash)
            if time.monotonic() - sent_at > RESEND_AFTER_S:
                del _sent[skill_hash]
            break  # the next one would wait behind the same nonce
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE skill_credentials SET anchor_tx = $1, anchor_block = $2 "
                "WHERE skill_hash = $3 AND anchor_tx IS NULL",
                tx_hash, str(block), skill_hash)
        del _sent[skill_hash]
        recorded += 1
        logger.info("skill credential %s anchored: %s block %s", skill_hash, tx_hash, block)
    return recorded
