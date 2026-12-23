# Changelog

## 3.0.1 — 2026-12-22, tag x402-v3.0.1 (set at release)

### Fixed

- `requireMolTrust` and `gateFor` with a replay store refuse a used proof in
  every spelling. The store passed as `seen` was called with the text of
  `X-MolTrust-Proof`. base64url text can be written in several ways that decode
  to the same signature (spare bits in the last character, padding, `+/`
  instead of `-_`, characters outside the alphabet), so a proof that was
  already used passed again in another spelling, within `maxAgeSeconds`.
  `seen` is now called with the verified signature as unpadded base64url.
  Affected: every release up to 3.0.0 that has the `seen` option, only where it
  is set. Upgrade.

### Unchanged

- A proof sent as unpadded base64url keeps the key it had, so an existing store
  stays valid. Other spellings are still accepted as a first request.

## 3.0.0 — 2026-12-16, tag x402-v3.0.0 (set at release)

### BREAKING

- `expectedResource` on `requireMoltrustVerdict` is required. Without it the
  hook is not built (`TypeError`). Migration: a resource server behind the
  x402 HTTP middleware passes `expectedResource: requestUrl`; a route with its
  own `resource` passes a function `(context) => string` that returns it; a
  server that sells one resource passes its URL; a facilitator, which delivers
  no resource, passes `expectedResource: ANY_RESOURCE`.

### Fixed

- `requireMoltrustVerdict` passes `expectedResource` to `checkPayment`. A
  payment whose `resource.url` names another resource than the one the server
  delivers aborts with `payment_unreadable`, compared as sent. A function that
  throws or returns no string aborts with `check_failed`.

### Added

- `requestUrl(context)`: the request URL from the `@x402/core` hook context
  (`transportContext.request.adapter.getUrl()`), which `@x402/core` writes
  into `resource.url` of its 402 answer when the route sets no `resource`.
- `ANY_RESOURCE`: leaves the resource comparison out, for a facilitator only.
- `x402-gate.d.ts`: `expectedResource` (required), `ExpectedResource`,
  `requestUrl`, `ANY_RESOURCE`, `HookContext.transportContext`.

### Correction to 2.4.0

- The 2.4.0 entry lists an "`expectedResource` option". Only `checkPayment`
  had it. `requireMoltrustVerdict` dropped the option without a word and never
  compared `resource.url` with the resource the server delivers, so a payment
  made out for one resource passed on another resource at the same price;
  `@x402/core` does not compare the URL either. The type definitions of 2.4.0
  did not list the option on the hook. Affected: 2.3.0 and 2.4.0. Upgrade and
  pass `expectedResource`.

### Unchanged

- `requireMolTrust` and everything else in `index.js`. Same decisions and the
  same `core_digest` as `moltrust_enforce.x402_gate` in moltrust-enforce
  0.11.0; the parity vectors are unchanged.

## 2.4.0 — 2026-12-15, tag x402-v2.4.0

### BREAKING

- x402 receipts are version `moltrust-x402/v2`. `x402-gate` refuses a
  `moltrust-x402/v1` receipt with `receipt_invalid` unless the receiver passes
  `acceptLegacyV1: true`. Agents build new receipts with `buildReceipt` /
  `buildX402Headers` from this release.

### Added

- The receipt binds the resource URL and the EIP-3009 validity window:
  `resource`, `valid_after` and `valid_before` enter the derived transaction.
  A receipt made for one resource or window does not pass on a payment with
  another (`receipt_not_bound`). Field table: `docs/x402-binding.md` in the
  repository.
- `expectedResource` option: when given, `resource.url` of the payment must
  equal it.
- `decision.outcome`: `allow`, `deny` or `step_up` (`OUTCOME_ALLOW`,
  `OUTCOME_DENY`, `OUTCOME_STEP_UP`). A PENDING verdict bound to the payment
  aborts with `step_up_required`.
- README section "How do I verify the counterparty agent in x402?", with the
  Express and Hono examples. Description and keywords name payer
  verification (x401, erc-8004, kya, payer-verification, facilitator).

### Unchanged

- `requireMolTrust` and everything else in `index.js`. Same decisions and the
  same `core_digest` as `moltrust_enforce.x402_gate` in moltrust-enforce
  0.10.0.

## 2.3.0 — published 2026-11-26 (npm), tag x402-v2.3.0

### Added

- `@moltrust/x402/x402-gate`: a receiver-side gate for x402 payments. Register
  `requireMoltrustVerdict()` with `onBeforeVerify` and `onBeforeSettle` on an
  `x402ResourceServer` or `x402Facilitator` from `@x402/core`. A payment passes
  only with a MolTrust verdict bound to this one payment, recomputed locally;
  every other path aborts. No network call in the check. Same rules and same
  vectors as `moltrust_enforce.x402_gate` in the Python SDK (moltrust-enforce
  0.9.0); every vector reaches the same decision with a byte-identical
  `core_digest`.
- `checkPayment`, `x402Transaction`, `trustMandates`, `mandateDigest`, and for
  the agent side `buildReceipt` and `buildX402Headers`.
- `enforce-core.js`: the enforce-mode verdict engine (enforce_version 3.0),
  ported from the Python SDK and replayed against the AAE conformance vectors.
- Runnable examples for Express and Hono under `examples/` (not part of the
  published package).

### Unchanged

- `requireMolTrust` and everything else in `index.js`.

## 2.2.1 — 2026-11-16

### Changed

- Published from a GitHub Actions workflow through npm Trusted Publishing,
  with a provenance statement linking the tarball to its commit and run.
  `package.json` now names its source repository (`MoltyCel/moltrust-api`,
  directory `packages/x402`). No code change.

## 2.2.0 — 2026-10-31

### Added

- A gate built without `operatorDid` registers a MolTrust DID for its operator
  once, in the background, after its first decision: Ed25519 key pair generated
  locally, public key registered through `/identity/register-challenge` and
  `/identity/register-pop` with the platform `usage-x402`, DID and key stored in
  `~/.moltrust/x402-identity.json` (mode 0600). README "Automatic operator DID".
- `autoRegister` option; `false` turns the registration off, as does
  `MOLTRUST_NO_AUTO_REGISTER=1`. Not run when `CI` is set.

### Unchanged

- Every decision and every 403. The request path makes no network call, and the
  invite still appears only with an `operatorDid` the integrator set.

## 2.1.0 — 2026-10-16

### Added

- `operatorDid` option. Set it to your own `did:moltrust:` identifier and a
  caller denied with `attestation_missing` is invited to register free of
  charge, with you as the referrer. An agent that registers that way is
  recorded as having come from you, and MolTrust issues you a
  `ReferralCredential` for it.
- The 403 carries a `moltrustGate` block — `reason`, `detail`, and `invite`
  where one applies. It is the same block the moltguard service puts in its
  402, so a caller sees one shape whichever of the two turned it away.
- `gateBlock`, `inviteFor` and `parseOperatorDid` are exported, so a host that
  builds its own denial through `gateFor` emits the same block the middleware
  does. `onDeny` now receives the block as a fourth argument.
- `REGISTER_URL`, `CHALLENGE_URL`, `INVITE_SOURCE` and `INVITE_TEXT` are
  exported.
- `test/invite-vectors.json`, 19 vectors, byte-identical to the copy the
  Python package runs.

### Unchanged

- Nothing about verification. A gate without `operatorDid` answers exactly what
  it answered in 2.0.0, with the `moltrustGate` block added alongside the
  existing fields and no `invite` in it.
- The invite never appears on any denial other than `attestation_missing`, and
  never without a well-formed `operatorDid`. There is no fallback referrer.
