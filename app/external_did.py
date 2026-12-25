"""The one stored spelling of a foreign DID.

did_bridges.external_did is unique as text: one external DID, one bridge. Some
methods let the same identifier be written in several ways, and as text each
spelling got its own bridge, its own proof status and its own score import
(ops KLASSEN-SWEEP-1219, K5-06).

  did:ethr   the address or public key is hex, upper or lower case; no network,
             "mainnet" and "0x1" are one network, and so are a name and its
             chain id in hex
  did:pkh    an eip155 account address is hex, upper or lower case
  did:web    the domain is case-insensitive, and so are the two hex digits of a
             percent escape in it; the path after it is not

Every other method compares exactly, and so does anything that does not parse:
it is returned unchanged.
"""
import re

# The names did:ethr gives to chains we meet. An unknown name stays as sent.
_ETHR_NETWORKS = {"mainnet": "", "0x1": "", "0x01": "", "base": "0x2105", "sepolia": "0xaa36a7"}

_ETHR = re.compile(r"did:ethr:(?:([^:]+):)?(0x(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{66}))")
_PKH_EIP155 = re.compile(r"(did:pkh:eip155:[0-9]+:)(0x[0-9a-fA-F]{40})")
_WEB = re.compile(r"did:web:([^:]+)(.*)", re.DOTALL)


def canonical_external_did(did: str) -> str:
    m = _ETHR.fullmatch(did)
    if m:
        network = (m[1] or "").lower()
        network = _ETHR_NETWORKS.get(network, network)
        return "did:ethr:" + (network + ":" if network else "") + m[2].lower()
    m = _PKH_EIP155.fullmatch(did)
    if m:
        return m[1] + m[2].lower()
    m = _WEB.fullmatch(did)
    if m:
        host = re.sub(r"%[0-9a-f]{2}", lambda e: e[0].upper(), m[1].lower())
        return "did:web:" + host + m[2]
    return did


def stored_spellings(did: str) -> list[str]:
    """What to look up in did_bridges: the canonical form, and the DID as the
    caller wrote it for a row from before 25.12.2026."""
    canonical = canonical_external_did(did)
    return [canonical] if canonical == did else [canonical, did]
