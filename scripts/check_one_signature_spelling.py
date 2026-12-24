#!/usr/bin/env python3
"""Do the verifiers accept a signature in the spelling we issued, and no other.

Ops DEFEKT-API-1222, 2026-12-22. A signature is bytes; a credential carries it
as base58 (since ops FIX-NACHWEIS-FORMAT-1223, before that and in a hybrid one
as hex), a delegation token as base64url. Revocation and the leak canary look
the presented text up in the database (credentials.proof_value,
leak_canaries.proof_value, leak_canaries.token_hash). A verifier that decodes
more spellings than the one stored calls a document valid that the lookups do
not find.

What this checks on the running code, without signing or writing anything:

- credential: the newest stored credential verifies as stored, and in none of
  the respellings of its proofValue (same bytes, other text).
- token: app.delegation decodes the base64url text our encoder produces, and
  none of its respellings.
- stored: no proof_value in credentials or leak_canaries is anything but
  lower-case hex or multibase base58, so the accepted spelling is the one the
  lookups compare.

Output: one line. "geschlossen 3 von 3" when all three hold, "OFFEN <cases>"
otherwise, UNREADABLE when the database or the credential cannot be read.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_B64URL = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"

#: Every form credentials were issued in, as PostgreSQL and Python read it.
STORED_FORM = "^(([0-9a-f]{2})+|z[1-9A-HJ-NP-Za-km-z]{64,88})$"


def hex_respellings(pv: str) -> dict[str, str]:
    """Other texts bytes.fromhex reads as the same bytes."""
    letter = next((i for i, c in enumerate(pv) if c in "abcdef"), None)
    out = {"space": pv[:2] + " " + pv[2:], "newline": pv + "\n", "leading-tab": "\t" + pv}
    if letter is not None:
        out["upper"] = pv.upper()
        out["mixed"] = pv[:letter] + pv[letter].upper() + pv[letter + 1:]
    return out


def base58_respellings(pv: str) -> dict[str, str]:
    """Other texts a lenient decoder reads as the same 64 bytes."""
    from app.foreign_proof.common import b58decode
    raw = b58decode(pv[1:])
    return {"space": pv + " ", "newline": pv + "\n", "leading-tab": "\t" + pv,
            "no-prefix": pv[1:], "leading-zero": "z1" + pv[1:], "hex": raw.hex(),
            "base64url": "u" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}


def credential_respellings(pv: str) -> dict[str, str]:
    return base58_respellings(pv) if pv.startswith("z") else hex_respellings(pv)


def b64url_respellings(segment: str) -> dict[str, str]:
    """Other texts the lenient base64url decoder reads as the same bytes."""
    out = {"padding": segment + "=" * (-len(segment) % 4), "foreign-character": segment + "!!!!",
           "newline": segment + "\n" * 4}
    if len(segment) % 4:  # the last character carries bits that are not data
        i = _B64URL.index(segment[-1])
        out["spare-bits"] = segment[:-1] + _B64URL[i ^ 1]
    return {k: v for k, v in out.items() if v != segment}


def respelled_credential(vc: dict, change) -> list[tuple[str, dict]]:
    """One copy of `vc` per respelling of its first proof's proofValue."""
    proof = vc["proof"]
    first = proof[0] if isinstance(proof, list) else proof
    out = []
    for name, value in change(first["proofValue"]).items():
        c = copy.deepcopy(vc)
        target = c["proof"][0] if isinstance(proof, list) else c["proof"]
        target["proofValue"] = value
        out.append((name, c))
    return out


def check_credential(vc: dict, verify) -> list[str]:
    """Respellings of `vc` that `verify` calls valid."""
    return ["credential-" + name for name, c in respelled_credential(vc, credential_respellings)
            if verify(c).get("valid")]


def check_token(decode) -> list[str]:
    """Respellings of a token's signature segment that `decode` reads.

    The bytes are fixed, not a signature: decoding comes before verification,
    and this check signs nothing.
    """
    def seg(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    head = seg(b'{"alg":"EdDSA","typ":"JWT"}') + "." + seg(b"{}") + "."
    sig = seg(bytes(range(64)))
    try:
        decode(head + sig)
    except ValueError:
        return ["token-as-issued-refused"]
    bad = []
    for name, value in b64url_respellings(sig).items():
        try:
            decode(head + value)
        except ValueError:
            continue
        bad.append("token-" + name)
    return bad


def _read() -> tuple[dict, int]:
    """(newest stored credential, stored proof values in no form we issue)"""
    import psycopg2

    conn = psycopg2.connect(host="localhost", dbname="moltstack", user="moltstack",
                            password=os.environ.get("MOLTSTACK_DB_PW"),
                            options="-c default_transaction_read_only=on")
    try:
        cur = conn.cursor()
        cur.execute("SELECT raw_vc FROM credentials WHERE raw_vc IS NOT NULL ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        cur.execute(
            "SELECT (SELECT count(*) FROM credentials WHERE proof_value !~ %(form)s)"
            " + (SELECT count(*) FROM leak_canaries WHERE proof_value !~ %(form)s)",
            {"form": STORED_FORM})
        stored = cur.fetchone()[0]
    finally:
        conn.close()
    if row is None:
        raise LookupError("no stored credential")
    return (row[0] if isinstance(row[0], dict) else json.loads(row[0])), stored


def main() -> int:
    try:
        vc, stored = _read()
    except Exception as exc:
        print(f"UNREADABLE database: {type(exc).__name__}")
        return 0
    from app.credentials import verify_credential
    from app.delegation import _decode_token

    if not verify_credential(vc).get("valid"):
        print("UNREADABLE newest stored credential does not verify as stored")
        return 0
    bad = check_credential(vc, verify_credential) + check_token(_decode_token)
    if stored:
        bad.append(f"stored-{stored}-in-no-issued-form")
    print("OFFEN " + ",".join(bad) if bad else "geschlossen 3 von 3")
    return 0


if __name__ == "__main__":
    sys.exit(main())
