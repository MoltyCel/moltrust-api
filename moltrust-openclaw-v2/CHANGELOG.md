# Changelog — @moltrust/openclaw-plugin

## 2.0.0-alpha.3 — unreleased

### Fixed

- **The trust gate blocks again.** `before_tool_call` and `inbound_claim`
  compared `.score` with `minTrustScore`, a field `GET /skill/trust-score`
  never returned; it returns `trust_score`. `undefined < 50` is false and the
  lookup answered 200, so in 2.0.0-alpha.2 every DID passed the gate, with any
  threshold and with the default `failOpen: false`: unknown and withheld DIDs,
  revoked DIDs (score 0), any low score. Both hooks now read `trust_score`.
- **A withheld or missing score blocks.** `trust_score: null`, `withheld: true`,
  a missing field or a non-numeric value count as below the threshold.
  `failOpen: true` still covers lookup failures only (network, rate limit,
  5xx); a withheld score is an answer and is not let through.
- `moltrust_trust_score`, `/trustscore` and `moltrust score` printed
  `undefined/100` for DIDs and wallets. They show the real score, or
  "score withheld".

### Changed

- `TrustScoreResult` has the endpoint's shape: `trust_score: number | null`,
  `withheld`, `grade`, `flags`, `revoked`. The old `score` field is gone.
  `WalletScoreResult` is `{ wallet, score }`. New export `gateScore(result)`
  returns the comparable score or `null`.

Reported externally on 19.12.2026.

## 2.0.0-alpha.2 — 2026-05-28

First published version of the v2 plugin (lifecycle hooks, fail-closed
default on lookup errors).
