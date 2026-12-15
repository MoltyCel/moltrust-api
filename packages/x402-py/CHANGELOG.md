# Changelog

## 2.2.0 — 2026-12-14

### Added

- The payment hook from `moltrust_enforce.x402_gate`, re-exported from the
  package root: `require_moltrust_verdict`, `check_payment`, `trust_mandates`,
  `mandate_digest`, `x402_transaction`, `build_receipt`, `build_x402_headers`,
  `decode_payment_header`, `PaymentDecision`, `PAYMENT_HEADER` and the
  remaining names of that module. A seller registers the hook with
  `x402ResourceServer.on_before_verify` and `on_before_settle`; it aborts
  every payment that does not carry a MolTrust PERMIT bound to that payment.
- `examples/fastapi_verify_payer.py`: a FastAPI app with the x402 payment
  middleware and the hook, run offline against a stand-in facilitator. It
  sends four requests and exits 0 only if each answer is the expected one.
- Optional extras `fastapi` and `test`, both pulling `x402[fastapi,evm]>=2.31,<3`.
- `.github/workflows/x402-py.yml` runs the package suite and the example.

### Changed

- Requires `moltrust-enforce>=0.9`, the first release with `x402_gate`.
  The re-exported receipt-v2 names (`LEGACY_RECEIPT_VERSION`,
  `OUTCOME_ALLOW`, `OUTCOME_DENY`, `OUTCOME_STEP_UP`) are not in 0.9.0 on
  PyPI: release the next `moltrust-enforce` first and raise the floor to it.
- The example's payment carries `resource` from the 402 answer, as a real
  x402 V2 client does; receipt version `moltrust-x402/v2` binds `resource.url`
  and the validity window.
- Package description and keywords name payer verification.

### Unchanged

- The caller gate (`require_moltrust`) and the invitation. Every re-exported
  name is still the same object as in `moltrust_enforce`; the facade test
  asserts identity for both modules.

## 2.1.0 — 2026-10-16

### Added

- `moltrust_x402.invite`: `gate_block`, `invite_for` and `parse_operator_did`,
  re-exported from the package root. `gate_block(decision, operator_did)`
  builds the `moltrustGate` block of your 403 — `reason`, `detail`, and
  `invite` where one applies.
- Pass your own `did:moltrust:` identifier and a caller denied with
  `attestation_missing` is invited to register free of charge, with you as the
  referrer. An agent that registers that way is recorded as having come from
  you, and MolTrust issues you a `ReferralCredential` for it.
- `REGISTER_URL`, `CHALLENGE_URL`, `INVITE_SOURCE` and `INVITE_TEXT`.
- `tests/invite-vectors.json`, 19 vectors, byte-identical to the copy the
  TypeScript package runs. Both produce the same JSON for every one of them.

### Changed

- The invitation is this package's own code rather than a re-export. The
  verification core stays what it was: who gets credited for a registration is
  a packaging question, and `moltrust_enforce` has no opinion about it. A test
  asserts those names have not leaked into `moltrust_enforce.gate`.
- `moltrust_enforce.gate.__all__` was missing `check_track_record`, which this
  package has always re-exported. Added, so `from moltrust_enforce.gate import
  *` now reaches it. No behaviour change.

### Unchanged

- Nothing about verification.
- The invite never appears on any denial other than `attestation_missing`, and
  never without a well-formed operator DID. There is no fallback referrer.
