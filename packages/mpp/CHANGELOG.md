# Changelog

## 1.0.6 — 2026-12-25, tag mpp-v1.0.6

### Fixed

- Both 403 answers of `requireScore` name
  `https://api.moltrust.ch/identity/register-pop` in `register`. Up to 1.0.5
  they named `https://moltrust.ch/register`, a page that answers 404. The
  address takes a `POST`. Fetch the challenge first with
  `GET https://api.moltrust.ch/identity/register-challenge`.
- `register` no longer carries `?wallet=`.
- The README said `@moltrust/x402` has the same API as this package. Version
  3.0.1 of that package has no `requireScore`. The entry now names
  `requireMolTrust` and what it checks.

### Unchanged

- Exports, options, status codes and the field names of the answers.

## 1.0.5 — 2026-12-17, tag mpp-v1.0.5 (set at release)

### Security

- `extractWalletFromMPP` reads the payer wallet only from the credential
  `source`. The fallbacks to `payload.address` and to a top-level `from` are
  removed: mppx does not bind either field to the payment, so a credential
  could name a wallet other than the one that paid and be scored as that
  wallet. A credential without a usable `source` now names no wallet and
  `requireScore` answers 403 `no_wallet_in_mpp_credential` (or calls `next()`
  with `allowUnregistered: true`). Affected: all versions up to 1.0.4.
- The address is taken from the last segment of `source`
  (`did:pkh:eip155:<chainId>:0x…`, `<chainId>:0x…` or `0x…`).

### Fixed

- `getScore` uses `trust_score` when the API returns one and falls back to
  `shadow_score` only when `trust_score` is `null` or missing. Up to 1.0.4 a
  present `shadow_score` always won, so `trust_score` was never read; a
  `trust_score` of 0 now counts as 0.
- A wallet whose DID is revoked (`revoked` set or grade `REVOKED` in the
  `/wallet` answer) scores 0. The API answers such a wallet with
  `trust_score: null`, so the fallback would otherwise have scored it by its
  `shadow_score` (25-40).

### Unchanged

- Exports, options and response bodies.

### Tests

- `test/wallet-binding.test.js`: wallet only from `source`, score selection.
- `test/index.test.js`: tests 6 and 7 assert that `payload.address` and
  `from` name no wallet; test 9 replays an API reply instead of calling the
  live API.
- Removed `index.test.js` at the package root: a copy of `test/index.test.js`
  that required `../index` from the wrong directory and never ran.
