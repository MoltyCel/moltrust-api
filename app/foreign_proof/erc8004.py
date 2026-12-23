"""ERC-8004 (Trustless Agents) registration records, checked offline.

Source: ethereum/ERCs ERCS/erc-8004.md (status Draft; last change 503591a6,
2026-01-25) and erc-8004/erc-8004-contracts at b9e466c2 (contracts 2.0.0).
ERC-8004 is an identity and reputation registry. It names an agent
(`agentRegistry` = eip155:<chainId>:<registry>, `agentId` = ERC-721 token id),
points at a registration file (`agentURI`), and binds a payment address
(`agentWallet`) with the one EIP-712 signature the standard defines:
AgentWalletSet(uint256 agentId,address newWallet,address owner,uint256 deadline),
domain ERC8004IdentityRegistry / 1. The earlier `feedbackAuth` was removed in
January 2026 and is not accepted here.

Input (`proof`):
  {
    "agentRegistry": "eip155:<chainId>:<0x registry>",
    "agentId": <int>,
    "registration": <registration file JSON>,
    "agent_wallet_set": {"newWallet", "owner", "deadline", "signature"}   -- optional
  }

`context.chain` (optional): chain state the verifier read itself,
  {"owner": <ownerOf(agentId)>, "agent_uri": <tokenURI(agentId)>}
Without it the on-chain binding stays unverified: the file alone cannot show
that the registry points at it.
"""
from __future__ import annotations

import base64
import binascii
import datetime as _dt
import json
import re
from typing import Any

from app.foreign_proof.common import ProofError, Report, canonical_json

SPEC = {
    "name": "ERC-8004 Trustless Agents (Draft)",
    "source": "https://github.com/ethereum/ERCs/blob/"
              "0c9948a5f4c847666e10cf720bdee9cf3eec807a/ERCS/erc-8004.md",
}
LIMITS = [
    "no chain read: ownerOf and tokenURI come from context.chain or stay unverified",
    "agentURI over ipfs:// or https:// is not fetched; only data: URIs are compared",
    "ERC-1271 contract wallets cannot be checked offline",
    "reputation and validation records are out of scope of this check",
]
REG_TYPE = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"
_REGISTRY = re.compile(r"^eip155:([1-9][0-9]{0,18}):(0x[0-9a-fA-F]{40})\Z")
_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}\Z")
WALLET_DEADLINE_MAX = 300  # IdentityRegistry: deadline <= block.timestamp + 300 s

EIP712_TYPES = {
    "EIP712Domain": [
        {"name": "name", "type": "string"}, {"name": "version", "type": "string"},
        {"name": "chainId", "type": "uint256"}, {"name": "verifyingContract", "type": "address"},
    ],
    "AgentWalletSet": [
        {"name": "agentId", "type": "uint256"}, {"name": "newWallet", "type": "address"},
        {"name": "owner", "type": "address"}, {"name": "deadline", "type": "uint256"},
    ],
}


def wallet_set_typed_data(chain_id: int, registry: str, agent_id: int, new_wallet: str,
                          owner: str, deadline: int) -> dict:
    return {
        "types": EIP712_TYPES,
        "primaryType": "AgentWalletSet",
        "domain": {"name": "ERC8004IdentityRegistry", "version": "1",
                   "chainId": chain_id, "verifyingContract": registry},
        "message": {"agentId": agent_id, "newWallet": new_wallet, "owner": owner,
                    "deadline": deadline},
    }


def _recover(typed: dict, signature: str) -> str:
    from eth_account import Account
    from eth_account.messages import encode_typed_data
    try:
        sig = bytes.fromhex(signature[2:] if signature.startswith("0x") else signature)
    except ValueError:
        raise ProofError("signature is not hex")
    if len(sig) != 65:
        raise ProofError("signature must be 65 bytes (r, s, v)")
    try:
        return Account.recover_message(encode_typed_data(full_message=typed), signature=sig)
    except (ValueError, TypeError) as e:
        raise ProofError(f"signature does not recover: {type(e).__name__}")


def verify(proof: Any, context: dict, at: _dt.datetime, report: Report) -> None:
    if not isinstance(proof, dict):
        raise ProofError("proof must be an object")
    reg_id, agent_id = proof.get("agentRegistry"), proof.get("agentId")
    m = _REGISTRY.match(reg_id) if isinstance(reg_id, str) else None
    if m is None or not isinstance(agent_id, int) or isinstance(agent_id, bool) or agent_id < 0:
        raise ProofError("agentRegistry must be eip155:<chainId>:<address> and agentId a "
                         "non-negative integer")
    chain_id, registry = int(m.group(1)), m.group(2)
    report.facts.update({"agentRegistry": reg_id, "agentId": agent_id, "chainId": chain_id})

    reg = proof.get("registration")
    if not isinstance(reg, dict):
        raise ProofError("registration must be the registration file object")
    problems = []
    if reg.get("type") != REG_TYPE:
        problems.append("type is not the registration-v1 URI")
    if not isinstance(reg.get("name"), str) or not reg.get("name"):
        problems.append("name is missing")
    if "services" in reg and not isinstance(reg["services"], list):
        problems.append("services is not an array")
    if problems:
        report.fail("registration", "; ".join(problems))
    else:
        report.ok("registration", "registration-v1 file well-formed")
    report.facts["name"] = reg.get("name")
    report.facts["services"] = [s.get("name") for s in reg.get("services") or []
                                if isinstance(s, dict)]

    regs = reg.get("registrations")
    match = isinstance(regs, list) and any(
        isinstance(r, dict) and r.get("agentId") == agent_id
        and isinstance(r.get("agentRegistry"), str)
        and r["agentRegistry"].lower() == reg_id.lower() for r in regs)
    if match:
        report.ok("self_reference", "the file lists this agentId and agentRegistry")
    else:
        report.fail("self_reference", "the file does not list this agentId and agentRegistry")

    if reg.get("active") is False:
        report.fail("active", "registration declares active: false")
    elif reg.get("active") is True:
        report.ok("active", "active: true")
    else:
        report.skip("active", "registration does not state active")

    chain = context.get("chain")
    owner = None
    if not isinstance(chain, dict):
        report.skip("onchain_binding", "ownerOf and tokenURI not given; the registry's "
                                       "pointer to this file is not shown")
    else:
        owner = chain.get("owner")
        uri = chain.get("agent_uri")
        report.facts["chain_source"] = "context.chain (verifier-read)"
        if isinstance(uri, str) and uri.startswith("data:application/json;base64,"):
            try:
                onchain = json.loads(base64.b64decode(uri.split(",", 1)[1], validate=True))
            except (binascii.Error, ValueError):
                report.fail("onchain_binding", "agentURI data: payload does not decode")
                onchain = None
            if onchain is not None:
                if canonical_json(onchain) == canonical_json(reg):
                    report.ok("onchain_binding", "agentURI (data:) carries this file")
                else:
                    report.fail("onchain_binding", "agentURI (data:) carries a different file")
        elif isinstance(uri, str) and uri:
            report.skip("onchain_binding", f"agentURI {uri.split(':', 1)[0]}: is not "
                                           f"fetched offline")
        else:
            report.fail("onchain_binding", "context.chain.agent_uri is empty")

    ws = proof.get("agent_wallet_set")
    if ws is None:
        return
    if not isinstance(ws, dict):
        raise ProofError("agent_wallet_set must be an object")
    nw, ow, dl, sig = ws.get("newWallet"), ws.get("owner"), ws.get("deadline"), ws.get("signature")
    if not (isinstance(nw, str) and _ADDR.match(nw) and isinstance(ow, str) and _ADDR.match(ow)
            and isinstance(dl, int) and not isinstance(dl, bool) and isinstance(sig, str)):
        report.fail("agent_wallet", "newWallet, owner (addresses), deadline (int) and "
                                    "signature (hex) are required")
        return
    typed = wallet_set_typed_data(chain_id, registry, agent_id, nw, ow, dl)
    try:
        signer = _recover(typed, sig)
    except ProofError as e:
        report.fail("agent_wallet", str(e))
        return
    report.facts["agentWallet"] = nw
    if signer.lower() != nw.lower():
        report.skip("agent_wallet", "signature does not recover to newWallet; an ERC-1271 "
                                    "contract wallet would need a chain call")
        return
    report.ok("agent_wallet", "EIP-712 AgentWalletSet signed by newWallet")
    now = int(at.timestamp())
    if dl < now:
        report.fail("agent_wallet_deadline", "deadline has passed")
    elif dl > now + WALLET_DEADLINE_MAX:
        report.fail("agent_wallet_deadline", f"deadline is more than {WALLET_DEADLINE_MAX} s ahead")
    else:
        report.ok("agent_wallet_deadline", "deadline within the registry's window")
    if owner is not None:
        if not isinstance(owner, str) or owner.lower() != ow.lower():
            report.fail("agent_wallet_owner", "owner in the signature is not ownerOf(agentId)")
        else:
            report.ok("agent_wallet_owner", "owner matches ownerOf(agentId)")


def aae_mapping(facts: dict) -> dict:
    return {
        "agentRegistry + agentId": "credentialSubject.id (an ERC-8004 id is no DID; "
                                   "mapping table, Section 2.2 last paragraph)",
        "ownerOf(agentId)": "mandate.principal_did (Section 2.2)",
        "agentWallet (EIP-712)": "no member; payee/payer address in a grant constraint",
        "registration services/skills": "no member; discovery, not authority",
        "active: false / transfer": "validity.revocation_check (Section 2.4), weaker",
        "reputation feedback": "no member; AAE is pre-transaction (Section 6.2 records)",
    }
