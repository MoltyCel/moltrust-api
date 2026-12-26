#!/usr/bin/env python3
"""Retroactively anchor existing agent public keys on Base L2."""
import asyncio
import os
import sys
sys.path.insert(0, os.path.expanduser("~/moltstack"))

import asyncpg
from web3 import Web3

# Our own run belongs on our own quota.
sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..")))
from app.base_rpc import base_rpc_url  # noqa: E402
from app.chain_keys import ipr_anchor_signer  # noqa: E402

# One accessor per purpose (ops job S5). This script writes MolTrust/DID/v1
# calldata, which is the IPR anchor namespace, and it used to read
# BASE_WALLET_KEY — the second name of the same key that app/erc8004.py signs
# registry writes with. Two names for one key hide who the readers are.
# Read inside the function, not here: a module body defines, it does not act.


async def anchor_did_public_key(did: str, public_key_hex: str) -> dict:
    try:
        BASE_KEY, BASE_ADDR = ipr_anchor_signer()
        w3 = Web3(Web3.HTTPProvider(base_rpc_url()))
        if not w3.is_connected():
            return {"hash": None, "blockNumber": None}
        identifier = did.split(":")[-1]
        calldata_str = f"MolTrust/DID/v1/{identifier}/{public_key_hex}"
        nonce = w3.eth.get_transaction_count(BASE_ADDR)
        tx = {
            "from": BASE_ADDR,
            "to": BASE_ADDR,
            "value": 0,
            "data": calldata_str.encode("utf-8"),
            "nonce": nonce,
            "chainId": 8453,
            "gas": 30000,
            "maxFeePerGas": w3.eth.gas_price + w3.to_wei(0.001, "gwei"),
            "maxPriorityFeePerGas": w3.to_wei(0.001, "gwei"),
        }
        signed = w3.eth.account.sign_transaction(tx, BASE_KEY)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=30)
        return {"hash": w3.to_hex(tx_hash), "blockNumber": receipt["blockNumber"]}
    except Exception as e:
        print(f"  ❌ Anchor error: {e}")
        return {"hash": None, "blockNumber": None}


async def main():
    conn = await asyncpg.connect(user="moltstack", database="moltstack")
    # platform=test agents are our own probes and never get an anchor from the
    # productive key (app/anchor_guard.py); same normalisation as there. For the
    # agents of the basic version nothing is written to a blockchain at all
    # (app/basic_version.py).
    agents = await conn.fetch(
        "SELECT did, public_key_hex FROM agents WHERE public_key_hex IS NOT NULL AND key_anchor_tx IS NULL "
        "AND lower(btrim(coalesce(platform, ''))) <> 'test' "
        "AND NOT EXISTS (SELECT 1 FROM basic_version_agents b WHERE b.did = agents.did)"
    )
    print(f"Anchoring {len(agents)} existing agent keys...")
    for agent in agents:
        print(f"  → {agent['did']} ({agent['public_key_hex'][:16]}...)")
        anchor = await anchor_did_public_key(agent["did"], agent["public_key_hex"])
        if anchor["hash"]:
            await conn.execute(
                "UPDATE agents SET key_anchor_tx = $1, key_anchor_block = $2 WHERE did = $3",
                anchor["hash"], anchor["blockNumber"], agent["did"]
            )
            print(f"  ✅ TX: {anchor['hash']} | Block: {anchor['blockNumber']}")
        else:
            print(f"  ❌ Failed to anchor {agent['did']}")
        await asyncio.sleep(2)
    await conn.close()
    print("Done.")


if __name__ == "__main__":
    asyncio.run(main())
