"""The one stored spelling of a bound wallet address.

An EVM address is 20 bytes. 0xabc.., 0xAbC.. (EIP-55) and any other mix of
case name the same account, and the signature check in /identity/bind compares
the recovered signer case-insensitively, so every spelling verifies. Stored as
sent, the uniqueness rule "one wallet, one DID" compared strings and held per
spelling, and lookups by address missed a wallet bound in another case
(ops KLASSEN-SWEEP-1219, K5). The canonical form is lower case, the form the
payment poller (monitor/poll_payments.py) and moltguard already write.

A Solana address is base58 and case-sensitive: two spellings are two keys.
It is returned unchanged.
"""
import re

_EVM_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")


def is_evm_address(value) -> bool:
    return isinstance(value, str) and _EVM_ADDRESS.fullmatch(value) is not None


def canonical_wallet_address(value: str) -> str:
    """Lower case for an EVM address, unchanged for anything else."""
    if is_evm_address(value):
        return value.lower()
    return value
