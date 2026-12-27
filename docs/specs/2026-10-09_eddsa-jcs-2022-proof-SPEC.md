# Credential proof: eddsa-jcs-2022 (2026-10-09, revised 2026-12-24)

First written for moltrust-api#691. Revised for ops FIX-NACHWEIS-FORMAT-1223,
which replaces that pull request.

## What changes

Every credential signed through `app/crypto/hybrid.dual_sign` without an
explicit request for a hybrid proof carries one W3C Data Integrity proof with
the `eddsa-jcs-2022` cryptosuite. Whether an ML-DSA key is configured makes no
difference. The published status lists are signed by the same function
(`app/crypto/data_integrity.py`).

A hybrid credential (`proof_format: hybrid`) keeps the composite scheme and the
context `contexts/trust/v1`: no W3C cryptosuite binds an ML-DSA leg to an
Ed25519 one.

| field | before | from the deploy of FIX-NACHWEIS-FORMAT-1223 |
|---|---|---|
| `proof.type` | `Ed25519Signature2020` | `DataIntegrityProof` |
| `proof.cryptosuite` | — | `eddsa-jcs-2022` |
| `proof.canonicalizationAlgorithm` | `JCS` (absent on 85 older credentials) | — |
| `proof.created` | the credential's `validFrom` | unchanged |
| `proof.verificationMethod` | `did:web:api.moltrust.ch#key-ed25519` | unchanged |
| `proof.proofPurpose` | `assertionMethod` | unchanged |
| `proof.@context` | — | the document's `@context`, as the reference implementation writes it |
| `proof.proofValue` | 128 lower-case hex characters | multibase base58btc of the 64 bytes, `z…` |
| signed bytes | JCS of the document with a proof skeleton (proofValue blank) | `sha256(JCS(proof options)) ‖ sha256(JCS(document without proof))` |
| `@context[1]` of the credential | `contexts/trust/v1` | `contexts/trust/v2` |

`created` stays the value of `validFrom`, microseconds included. The leaf of the
Base anchor is taken over it, and the published anchor check
(`scripts/verify_anchor.py`, `confirm-anchor.js`) reads it from the proof.

## Why

From 2026-03-10 the Ed25519 proof was labelled `Ed25519Signature2020`, a suite
that canonicalizes with RDF Dataset Canonicalization, while it was signed over
JCS with a hex signature. Only `verify_credential` could check it; any standard
verifier for that type fails.

`contexts/trust/v1` protects the term `nonce`, which the W3C context of a
`DataIntegrityProof` defines as well. JSON-LD refuses the combination, so new
credentials name `contexts/trust/v2` (`app/jsonld_contexts.py`).

## Interop evidence

`tests/vectors/eddsa_jcs_2022_vector.json` was produced by Digital Bazaar
`@digitalbazaar/vc` 7.3.0 + `data-integrity` 2.5.0 +
`eddsa-jcs-2022-cryptosuite` 1.0.0 with a fixed seed. Our signer reproduces its
`proofValue` byte for byte and our verifier accepts it
(`tests/test_eddsa_jcs_2022.py`). The DID document needs no change: the same
library verifies against our `Ed25519VerificationKey2020` entry as well as
against a `Multikey` one.

## Verification

`verify_proof` accepts an `eddsa-jcs-2022` proof only as the single proof, only
from an issuer Ed25519 key id, only with `proofPurpose: assertionMethod` and a
proof `@context` equal to the document's. A signature has one accepted
spelling, the one issued: revocation and the leak canary look up its text.
Under `PQC_ENFORCE` an Ed25519-only credential of an issuer with a published
ML-DSA key is rejected in either format.

Credentials issued before keep verifying through the existing paths.

## Not covered here

- An endorsement names the endorsing agent as issuer while the registry signs
  it. Standard libraries refuse that with any proof (ops
  DEFEKT-ENDORSEMENT-AUSSTELLER-1224).
- Proofs built outside `dual_sign` (violation records, music credentials).
