# PQC rollout audit (ops PQC-LIVE, phase 1)

Inventory only. Nothing in this PR changes behaviour.

- Job: `ops/moltrust-ops.md` in MoltyCel/moltrust-security, block "PQC-LIVE" (2026-12-05).
- Base: moltrust-api `origin/main` at `4c7861afd8fa7362462a44671d1fafd84f057c41`.
- Date of measurement: 2026-12-05.
- Classification per line: **(a)** run against a hybrid test credential or fetched live,
  **(b)** taken from an earlier record, unverified here, **(c)** derived from reading code.

## Result in one paragraph

Phase 2 does not start. Six consumers fail on a dual-signed credential, and the
reference verifier fails whenever the verifying process lacks the ML-DSA *private* key.
None of the gate paths (MoltGuard, `@moltrust/x402`, `moltrust_enforce`, parity
vectors, AAE vectors) are affected: they consume the EdDSA gate attestation JWS, whose
format does not change when the ML-DSA leg is on.

## K1 — Shape, size, signing time (a)

Test system: macOS arm64, Python 3.12.12, liboqs 0.16.0 (Homebrew), liboqs-python
0.16.0.2 installed with `--require-hashes`, pynacl, `jcs==0.2.1`. Throwaway keys
generated in-process, never written. This is not the production host; timings show
the ratio, not production latency.

| | Ed25519 only | Hybrid (Ed25519 + ML-DSA-65) |
|---|---|---|
| `proof` | object | **list of two objects** |
| proof types | `Ed25519Signature2020` | `Ed25519Signature2020`, `DilithiumSignature2026` |
| credential size (compact JSON) | 740 bytes | 7 571 bytes |
| ML-DSA `proofValue` | – | 6 618 hex chars (3 309 bytes) |
| `dual_sign` p50 / p95 (n=500) | 0.163 / 0.304 ms | 0.249 / 0.344 ms |
| `hybrid.verify_proof` (verifier with both keys) | valid | valid, `pqc_policy: satisfied` |

Both legs sign the credential body plus a skeleton of *all* proofs
(`app/crypto/hybrid.py:145-163, 220-228`). An Ed25519 signature from a hybrid credential
therefore verifies only against the two-proof skeleton.

## K2 — Consumers against the hybrid test credential

### Own reference verifier, `app/crypto/hybrid.py` (a)

| Verifier configuration | Hybrid credential | Ed25519-only credential |
|---|---|---|
| A: no `DILITHIUM_*` (today's production, per job text (b)) | **fails**: "Dilithium public key not configured on this verifier" | valid |
| B: `DILITHIUM_PUBLIC_KEY_HEX` only, no private key | **fails**: same error | valid, `pqc_policy: would_reject` |
| C: Ed25519-only verifier that drops the second proof | **fails**: "Signature was forged or corrupt" (by design, strip protection) | – |

Finding B: `verify_proof` gets the public key through `dilithium.get_public_key_hex()`
(`hybrid.py:411`), which goes through `_load_keypair()` and returns `None` unless a
private key is also configured (`dilithium.py:39-95, 149-154`). A verify-only process
cannot verify a hybrid credential. The public key also comes from the process
environment, not from the issuer DID document.

### Own endpoints and scripts (moltrust-api @ 4c7861afd8fa)

| Consumer | Artifact | Result | Evidence |
|---|---|---|---|
| `POST /credentials/verify` | VC | accepts only with liboqs and both ML-DSA keys in the API process; otherwise fails (see A/B) (a, via `verify_proof`) | `app/credentials.py:113-142` |
| Credential insert paths (issue, auto-VC, referral, leak canary, archive) | VC → `proof_value` column | not affected; use `get_primary_proof_value` (Ed25519 leg) (c) | `app/main.py:2062, 2370, 5480, 5642, 5753, 5946`; `app/referral.py:321`; `app/leak_canary.py:414, 650`; `app/vc_archive.py:58` |
| Revocation lookup | `proof_value` | not affected (c) | `app/main.py:5401-5407` |
| Anchoring, registry export | Merkle leaf `id\|subject\|type\|issued_at\|proof_value` | not affected (Ed25519 value only) (c) | `app/provenance/anchor.py:284-300`; `app/registry_export.py:265` |
| `scripts/verify_anchor.py` (documented for third parties) | `doc["proof"]["created"]`, `["proofValue"]` | **fails**, TypeError on list (a) | `scripts/verify_anchor.py:44, 57` |
| `examples/gate-without-an-account/confirm-anchor.js` | same | **fails**, TypeError (a) | `confirm-anchor.js:35, 42` |
| `agent/ambassador.py` | `vc["proof"]["proofValue"]` | **fails** (a, expression isolated); runs only at first registration | `agent/ambassador.py:78` |
| `backfill_credentials.py` | same | **fails** (c); one-off script, exception caught per row | `backfill_credentials.py:44` |
| `scripts/credentials_verify.py` (invariant C1) | stored `raw_vc` | accepts only with ML-DSA key in its environment; otherwise `docs/invariants/c-credentials-verify.yaml` turns red (c) | `scripts/credentials_verify.py:77-97` |
| `agents/auditor.py` | proof type | accepts dict and list (c) | `agents/auditor.py:799-800` |
| Trust score, `/trust/gate`, gate attestation | EdDSA JWS | not affected; `dual_sign` is called only from `app/credentials.py:57` and `app/swarm/endorsement.py:158` (c) | `app/signature.py:35-47`; `app/main.py:3233` |
| Agent-card signature | `a2a-card+jws`, EdDSA | not affected by the switch (c); see K6 note below | `app/signature.py:146` |
| JWKS path (`MOLTRUST_JWKS_PATH`) | OKP/Ed25519 keys | not affected by the switch (c); see K6 note below | live `/.well-known/jwks.json` (a): 4 keys, all `OKP`/`Ed25519` |

### Packages and other repositories

| Consumer | Repo @ SHA | Artifact | Result | Evidence |
|---|---|---|---|---|
| MoltGuard, vendored gate copy | moltguard @ 063cd03ed102 | gate attestation JWS | not affected (c) | `src/middleware/moltrust-gate.ts:185, 194` |
| MoltGuard, other paths | moltguard @ 063cd03ed102 | own JWS VCs, own files | not affected (c) | `src/services/credential.ts:81`; `src/routes/credential.ts:26`; `src/routes/transparency.ts:31` |
| moltrust-mcp-server `mt_endorse_agent` | moltrust-mcp-server @ 6055583dfdc1 | SkillEndorsementCredential (dual-signed when on) | **fails**, `AttributeError: 'list' object has no attribute 'get'`, raised after the endorsement is issued (a) | `src/moltrust_mcp_server/server.py:2401, 2414` |
| moltrust-mcp-server `moltrust_credential` verify | 6055583dfdc1 | forwards to `POST /credentials/verify` | as the endpoint above (c) | `server.py:558-561` |
| moltrust-mcp-server `moltguard_credential_verify` | 6055583dfdc1 | MoltGuard JWS | not affected (c) | `server.py:1246-1270` |
| `@moltrust/x402` | moltrust-api @ 4c7861afd8fa | gate JWS | not affected (c) | `packages/x402/index.js:205, 214` |
| `moltrust-x402` (Python) | 4c7861afd8fa | re-exports `moltrust_enforce.gate` | not affected (c) | `packages/x402-py/src/moltrust_x402/__init__.py:17-25` |
| `@moltrust/mpp` | 4c7861afd8fa | wallet score JSON | not affected (c) | `packages/mpp/index.js:12-18` |
| `moltrust_enforce` | 4c7861afd8fa (`sdk/python`) | gate JWS, AER DSSE, canary token | not affected (c) | `gate.py:210, 229`; `canary.py:222-260` |
| moltrust-aae | moltrust-aae @ 3440e205ff98 | AAE schema; `'ML-DSA-65'` is an enum value only | not affected (c) | `src/types.ts:12`; `src/schema.ts:74` |
| moltrust-crewai | e9bb4a0eed3f | trust-score JSON | not affected (c) | `moltrust_crewai/client.py:60, 79-81` |
| moltrust-langchain | c56bf50fbaef | trust-score JSON | not affected (c) | `moltrust_langchain/client.py:63, 82-84` |
| moltrust-sdk (PyPI `moltrust` 0.2.0) | moltrust-sdk @ 0794a27f4ff0 | VC → `Credential` | **fails**, `Credential.is_signed` raises AttributeError (a) | `moltrust/models.py:38, 49, 66`; `client.py:63, 123` |
| moltrust-verify | moltrust-verify @ 99d6fa5896e9 | `proof.jws` (MoltGuard format) only | not affected (c) | `src/verifier.ts:45, 72, 153` |
| Parity vectors | `packages/x402/test/parity-vectors.json` @ 4c7861afd8fa | gate JWS cases | not affected, no VC proof embedded (c) | file |
| aae-conformance-vectors | c6bbf6aad7d7 | AAE envelopes (JWS EdDSA) | not affected (c) | `fixtures/aae-psea-proof-exchange-v1/aae-envelope.jws`; `examples/enforce-verify.py:361-389` |
| Partner integrations | 20 MoltyCel repositories searched locally | – | no partner code in these repositories verifies a MolTrust VC proof (c) | e.g. `aae-a2a-extension/aae_a2a/enforce.py:378-400` reads `authority_proof`, not a VC proof |

No consumer was found that ignores the second proof and still passes (a): the Ed25519
leg of a hybrid credential fails against a one-proof skeleton and against the body
without proof, under both JCS and sort-keys canonicalisation.

### K6 note (not a consumer result)

Phase 2 item 6 adds an ML-DSA key to `did.json`, JWKS and the agent card. Live today (a):
`did.json` has `#key-ed25519` and `#key-1` (both `Ed25519VerificationKey2020`); JWKS has
four `OKP`/`Ed25519` keys. Every JWKS reader listed above (MoltGuard gate,
`@moltrust/x402`, `moltrust_enforce`) must be checked against a key set that contains
a non-OKP entry before item 6 ships. Not tested in this phase.

## K3 — Database and storage

| Location | Type / limit | Effect of the second proof | Class |
|---|---|---|---|
| `credentials.proof_value` | `TEXT` | holds the Ed25519 value only (`get_primary_proof_value`) | (c) `init_db.sql:38` |
| `credentials.raw_vc` | `TEXT` | full credential, ~7.6 kB | (c) `init_db.sql:39` |
| `vc_archive.raw_vc` | `jsonb NOT NULL` | full credential | (c) `migrations/2026-10-20_vc_archive.sql:20` |
| `vc_archive.vc_hash` | `char(64)`, SHA-256 over JCS of the credential as signed | covers both proofs for new credentials; existing rows unchanged | (c) `app/vc_archive.py:31` |
| `leak_canaries.proof_value` | `text UNIQUE` | Ed25519 value only | (c) `migrations/2026-10-20_leak_canary.sql:17` |
| Anchor Merkle leaf / registry export | `id\|subject\|type\|issued_at\|proof_value` | Ed25519 value only; the ML-DSA signature is not covered by the on-chain anchor. Already anchored hashes do not change: issued credentials are not re-signed. | (c) `app/provenance/anchor.py:291` |
| `verify_proof` input cap | `_MAX_PROOFVALUE_HEX_LEN = 20000` | 6 618 fits | (c) `hybrid.py:90` |
| Request body limits | none found in app code for `/credentials/verify` | proxy limits are server config, not in this repo, not checked | (c) |

The live database schema was not compared with `init_db.sql` (no database access in
this phase).

## K4 — Dependency

| Item | Value | Class |
|---|---|---|
| Current PyPI release | `liboqs-python 0.16.0.2`, uploaded 2026-10-28 | (a) |
| Wheel | `liboqs_python-0.16.0.2-py3-none-any.whl`, sha256 `8e80da56cd409600a8366c5cf5099acd08eea4c031e4af225b63ba0c53433d76` | (a) |
| sdist | `liboqs_python-0.16.0.2.tar.gz`, sha256 `7ab4dee5f84536417a8d0ff0c37238ef440ce22cd8f62d3236370320894c92e7` | (a) |
| Releases on PyPI | only `0.16.0`, `0.16.0.1`, `0.16.0.2`; earlier ones withdrawn (matches `requirements.txt:34-58`) | (a) |
| `requires_python` | `>=3.10` | (a) |
| Native library | the wheel is pure Python; it loads a system liboqs or, if none is found, downloads and builds liboqs at first import | (a) PyPI description |
| License | MIT | (a) |
| FIPS status | not FIPS 140 validated. The ML-DSA algorithm is standardised (FIPS 204); liboqs lists ML-DSA as Tier 2 (Supported). The upstream README states: "WE DO NOT CURRENTLY RECOMMEND RELYING ON THIS LIBRARY IN A PRODUCTION ENVIRONMENT OR TO PROTECT ANY SENSITIVE DATA." | (a) open-quantum-safe/liboqs README |
| Install in a hash-checked venv | done on the test system above (Python 3.12, `--require-hashes`), import OK, `ML-DSA-65` enabled | (a) |
| Install on the production host (2026-12-06) | Run in a separate venv built from the deploy interpreter (`/usr/bin/python3.12`, 3.12.3, Ubuntu 24.04.5, x86_64). The live venv was not touched and still has no `oqs` module. `pip install --require-hashes` of the wheel: **OK**, downloaded wheel sha256 matches the hash above. `import oqs`: **fails**. No liboqs is installed, and the automatic build stops at `FileNotFoundError: 'cmake'`. | (a) |
| Prerequisite for a working install | A native liboqs. Ubuntu 24.04 ships no liboqs package (`apt-cache policy liboqs-dev`: none); `cmake` 3.28.3 is available from apt. Both installing cmake and installing a system liboqs need root, so they are a privileged-deploy handoff. The automatic path also fetches liboqs source from GitHub at first import, with no hash pin, and compiles it on the API host (2 cores, 3.8 GB RAM). | (a) apt/host facts; (c) build behaviour from the PyPI description |

## Overlaps

- moltrust-api #691 (eddsa-jcs-2022, open, needs `lars-go`) changes `app/crypto/hybrid.py`
  and `app/crypto/proof_utils.py`. Any phase-2 work on those files has to be sequenced
  against it.

## Phase 2 gate

Condition from the job: phase 2 only if no consumer shows "fails". Six consumers and the
reference verifier in configurations A and B fail. Phase 2 does not start.

The job asks for the choice between (1) fixing consumers first and (2) a hybrid proof
only on explicit request, with Ed25519 as default, to be recorded here. Recorded for the
decision, not taken:

- The consumer fixes listed in K2 (`mt_endorse_agent`, moltrust-sdk, `verify_anchor.py`,
  `confirm-anchor.js`, `agent/ambassador.py`, the verify-only key path in `hybrid.py`)
  are needed under both options, because under (2) any caller that requests the hybrid
  proof hits the same code.
- moltrust-sdk and moltrust-mcp-server are published packages; their fixes need a release,
  and a release tag needs Lars' go.
- Decision: **Weg 2 (option 2), Lars 06.12.2026, 16:52Z.** Ed25519 stays the default
  proof. The hybrid proof (Ed25519 + ML-DSA-65) is issued only when the caller asks for
  it explicitly. Hybrid as the default and ML-KEM are out of scope. The consumer fixes
  above and the verify-only key path are done before anyone can request a hybrid proof
  in production. Follow-up job: PQC-LIVE-W2 (MoltyCel/moltrust-security issue #14).
  Order against #691: this audit first, then the PQC-LIVE-W2 code PR; #691 stays at
  `lars-go` and is rebased onto both when Lars releases it.
