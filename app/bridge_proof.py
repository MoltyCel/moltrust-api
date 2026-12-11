"""Which rows in did_bridges carry a control proof, and what each may be used for.

A row maps an external DID to a MolTrust DID. Four paths write rows:

  POST /identity/bridge          after a signature by the wallet bound to the
                                 MolTrust DID; stores that wallet_address.
  POST /identity/bridge-simple   no proof; wallet_address ''.
  POST /identity/register-batch  admin-only, creates the MolTrust DID and
                                 imports the score itself; wallet_address ''.
  test harness /invoke           maps to a shadow DID derived from the external
                                 DID itself (shadow_did_for); wallet_address ''.

A bridge without a proof is a label the caller attached to its own DID. It may
be resolved and displayed, but nothing of value follows it:

  * POST /identity/import-score  needs has_control_proof().
  * POST /test-harness/endorse   resolves an external DID only through
                                 resolves_for_endorsement(): a proven bridge or
                                 the shadow DID nobody holds a key for.

The marker is the column the proof path writes. No schema change: did_bridges
belongs to another role, and the column already separates the two kinds.
"""
from __future__ import annotations

import hashlib
from typing import Any, Mapping, Optional

SHADOW_PREFIX = "did:moltrust:ext_"


def shadow_did_for(external_did: str) -> str:
    """The MolTrust DID the test harness creates for an external caller."""
    return SHADOW_PREFIX + hashlib.sha256(external_did.encode()).hexdigest()[:16]


def has_control_proof(row: Optional[Mapping[str, Any]]) -> bool:
    """True only for a bridge written after a wallet signature.

    A missing row, a missing column and an empty value all answer False: a
    bridge whose proof cannot be read counts as unproven.
    """
    if not row:
        return False
    try:
        wallet = row["wallet_address"]
    except (KeyError, IndexError):
        return False
    return isinstance(wallet, str) and wallet.strip() != ""


def resolves_for_endorsement(external_did: str, row: Optional[Mapping[str, Any]]) -> Optional[str]:
    """MolTrust DID an endorsement may be attributed to, or None.

    A proven bridge resolves to its MolTrust DID. A harness bridge resolves to
    the shadow DID derived from the external DID, which no API key owns, so it
    cannot credit anyone's account. Any other bridge does not resolve.
    """
    if not row:
        return None
    target = row["moltrust_did"]
    if has_control_proof(row):
        return target
    if target == shadow_did_for(external_did):
        return target
    return None
