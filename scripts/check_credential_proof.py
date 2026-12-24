#!/usr/bin/env python3
"""A stranger's W3C library accepts the credentials we issue (ops FIX-NACHWEIS-FORMAT-1223).

From 10.03. to December 2026 every credential named a proof type,
Ed25519Signature2020, that it had not been made with. POST /credentials/verify
called each of them valid, and every standard verifier refused them. Nobody
here noticed, because every check we had used our own verifier. This one does
not:

  code     what app/crypto/hybrid.py dual_sign signs now, with a throwaway key,
           carries an eddsa-jcs-2022 proof that holds
  archive  each signed credential since the first one with such a proof carries
           one too, and it holds against the key the published did.json names.
           The newest LIMIT of them. Hybrid credentials (two proofs, on request
           only) keep the older format and are left out

The signature check is signature_problem in scripts/check_status_list.py,
written out by the standard and not imported from app/crypto.

Prints one line per finding and the number of findings last. Exit 0, 1, and 2
when the DID document or the database cannot be read. Reads only.
"""
from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.check_status_list import API, fetch, signature_problem  # noqa: E402

LIMIT = 500


def code_problems(sign=None) -> list[str]:
    """`sign(document, key)` returns the signed document; dual_sign if not given."""
    from nacl.signing import SigningKey
    from app.crypto.hybrid import dual_sign
    from app.foreign_proof.common import b58encode

    key = SigningKey.generate()
    issuer = "did:web:api.moltrust.ch"
    vm = f"{issuer}#key-ed25519"
    did_document = {"assertionMethod": [vm], "verificationMethod": [
        {"id": vm, "publicKeyMultibase": "z" + b58encode(b"\xed\x01" + key.verify_key.encode())}]}
    signed = (sign or dual_sign)({
        "@context": ["https://www.w3.org/ns/credentials/v2"],
        "type": ["VerifiableCredential"], "issuer": issuer,
        "validFrom": "2026-12-24T00:00:00.000001Z",
        "credentialSubject": {"id": "did:moltrust:0000000000000000", "nonce": 1}}, key)
    problem = signature_problem(signed, did_document)
    return [f"the code signs a credential no W3C library accepts: {problem}"] if problem else []


def archive_problems(rows, did_document: dict) -> list[str]:
    """`rows`: (archive id, credential), all from the first standard proof on."""
    out = []
    for row_id, vc in rows:
        proof = vc.get("proof")
        if proof is None or isinstance(proof, list):
            continue  # unsigned (music), or hybrid
        problem = signature_problem(vc, did_document)
        if problem:
            out.append(f"vc_archive {row_id}: {problem}")
    return out


def read_archive() -> list[tuple[int, dict]]:
    import psycopg2
    from app.db_login import db_login

    login = db_login()
    conn = psycopg2.connect(host=login["host"], dbname=login["database"], user=login["user"],
                            password=login["password"] or None)
    try:
        conn.set_session(readonly=True)
        cur = conn.cursor()
        cur.execute(
            "SELECT id, raw_vc::text FROM vc_archive WHERE origin = 'issued' AND id >= "
            "(SELECT min(id) FROM vc_archive WHERE origin = 'issued' "
            " AND raw_vc->'proof'->>'cryptosuite' = 'eddsa-jcs-2022') "
            "ORDER BY id DESC LIMIT %s", (LIMIT,))
        return [(row_id, json.loads(raw)) for row_id, raw in cur.fetchall()]
    finally:
        conn.close()


def main(get=fetch, archive=read_archive) -> int:
    try:
        problems = code_problems()
        problems += archive_problems(archive(), get(f"{API}/.well-known/did.json"))
    except Exception as exc:  # noqa: BLE001 - whatever it was, nothing was compared
        print(f"UNREADABLE: {type(exc).__name__}: {str(exc)[:200]}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
