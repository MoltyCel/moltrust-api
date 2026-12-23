"""The public key of an envelope leaves /enforce/check as it is (ops DEFEKT-SCHLUESSELFILTER-1223).

Since #1294 `authenticity.envelopes[].public_key` names the key the signature was
checked with, 32 bytes in standard base64. The 40-character pattern of the response
filter (SENSITIVE_PATTERNS in app/main.py) matched about 9 % of all such keys, and the
caller got "[REDACTED]/30=" instead of a key. The four keys below are fixed and all of
them were matched, so nothing here depends on a lucky draw. Since ops
OPENAPI-FILTER-1209 the pattern itself leaves a longer base64 run alone.
"""
import base64
import hashlib
import re
import secrets

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.enforcement import receipt as R
from app.main import scrub_secrets
from tests.test_enforce_envelope_proof import (  # noqa: F401 - fixtures
    issue, receipt_key, recheck, trust,
)
from tests.test_enforce_forged_envelope import (  # noqa: F401 - fixtures
    Agent, b64u, check, client, db, envelope, sign, tx,
)

# number of the test seed -> the public key it gives
KEYS = {
    10: "FbOF1SAFwA42XmXMbpjYRjkyUvclIi1NpbfmHJOo/30=",
    13: "2wYgIi451rcfQzvSMwqzjZ5qzRJPshHwz4NHYLrk+fE=",
    16: "Nn+iyC96t/5/c42qZnlsJDuhAgEmLTcrHivIRAXDFfU=",
    19: "5h+jcSu734uMYZ+KxpymYxhDLRmq7A8T0CW7IMIRfAU=",
}


class FixedAgent(Agent):
    """An agent whose key comes from a numbered seed."""

    def __init__(self, db, number):  # noqa: F811
        super().__init__(db, register=False)
        self.key = Ed25519PrivateKey.from_private_bytes(
            hashlib.sha256(b"moltrust-api scrub test key %d" % number).digest())
        self.public = self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        db.agents[self.did] = {"public_key_hex": self.public.hex(), "revoked_at": None}


@pytest.mark.parametrize("number", KEYS)
def test_control_each_fixed_key_is_one_the_filter_matched(number):
    """All four fit the pattern as it was, and pass now under any name."""
    old = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9/+=]{40}(?![A-Za-z0-9])")
    assert old.search(KEYS[number])
    assert scrub_secrets({"unlisted": KEYS[number]}) == {"unlisted": KEYS[number]}


@pytest.mark.parametrize("number", KEYS)
def test_the_key_of_an_accepted_envelope_is_unchanged(client, db, number):  # noqa: F811
    issuer, holder = FixedAgent(db, number), Agent(db)
    out = check(client, aae_jws=sign(issuer, envelope(issuer.did, holder.did)), transaction=tx(5))
    assert out["verdict"] == "PERMIT", out["reason"]
    assert [e["public_key"] for e in out["authenticity"]["envelopes"]] == [KEYS[number]]


@pytest.mark.parametrize("number", KEYS)
def test_the_key_of_a_refused_envelope_is_unchanged(client, db, number):  # noqa: F811
    issuer, holder = FixedAgent(db, number), Agent(db)
    vc = envelope(issuer.did, holder.did)
    out = check(client, aae_jws=sign(holder, vc, kid=issuer.kid), transaction=tx(5))
    assert out["authenticity"]["code"] == "mandate_signature_invalid"
    assert [e["public_key"] for e in out["authenticity"]["envelopes"]] == [KEYS[number]]


def test_both_keys_of_a_delegated_envelope_are_unchanged(client, db):  # noqa: F811
    root_agent, middle, holder = FixedAgent(db, 10), FixedAgent(db, 16), Agent(db)
    root = envelope(root_agent.did, middle.did, mandate={"delegation_policy": {"max_depth": 2}})
    root_jws = sign(root_agent, root)
    child = envelope(middle.did, holder.did, hi=50, mandate={"delegation": {
        "delegator_did": middle.did, "delegator_aae_id": root["id"], "depth": 1, "max_depth": 2,
        "delegator_aae_hash": "sha-256:" + b64u(hashlib.sha256(root_jws.encode()).digest())}})
    out = check(client, aae_jws=sign(middle, child), ancestor_jws=[root_jws], transaction=tx(5))
    assert out["verdict"] == "PERMIT", out["reason"]
    assert {e["public_key"] for e in out["authenticity"]["envelopes"]} == {KEYS[10], KEYS[16]}


@pytest.mark.parametrize("number", KEYS)
def test_a_receipt_with_such_a_key_verifies(client, db, receipt_key, number):  # noqa: F811
    """Receipts were never hit: /enforce/check-with-evidence is in _VERBATIM_PATHS."""
    issuer, holder = FixedAgent(db, number), Agent(db)
    receipt = issue(client, aae_jws=sign(issuer, envelope(issuer.did, holder.did)),
                    transaction=tx(5))["receipt"]
    assert receipt["authenticity"]["envelopes"][0]["public_key"] == KEYS[number]
    assert R.verify_receipt_signature(receipt, R.get_signer().public_key)
    res = recheck(receipt, trust(db, client), require_signed=True)
    assert res.ok and res.mandate_signature_verified, res.failures


def test_no_random_public_key_is_redacted():
    for _ in range(5000):
        key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        assert scrub_secrets({"envelopes": [{"public_key": key}]}) == {
            "envelopes": [{"public_key": key}]}


@pytest.mark.parametrize("value", [
    "aB3d" * 10,                                # 40 characters, the shape of an AWS secret key
    "AKIA" + "Q2W3E4R5T6Y7U8I9",
    "ghp_" + "A1b2C3d4" * 5,
    "sk-ant-api03-" + "a1B2" * 8,
    KEYS[10] + "\n" + "aB3d" * 10,              # a secret behind a key
    "aB3d" * 10 + "=",
])
def test_the_name_public_key_lets_nothing_else_through(value):
    """The exemption is the name and the form of a key together, never the name alone."""
    assert "[REDACTED]" in scrub_secrets({"public_key": value})["public_key"]
