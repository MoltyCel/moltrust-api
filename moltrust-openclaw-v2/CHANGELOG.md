# Changelog — @moltrust/openclaw-plugin

## 2.0.0-alpha.6

- New package description, keywords and readme opening. No change in behaviour.

## 2.0.0-alpha.5 — 2026-12-30

### Fixed

- **Every identifier that starts with `did:` is checked as a whole.** Senders
  and payment counterparties are looked up under their full DID, however many
  parts it has. 2.0.0-alpha.4 did not look up every sender DID (reported by
  ClawHub's security audit).

### Changed

- An identifier that starts with `did:` and is not a complete DID is refused
  without a lookup, also with `failOpen: true`. This includes DID URLs such as
  `did:moltrust:<id>#key-1`: pass the DID without the fragment, path or query.
- A DID that the API rejects with HTTP 400 is refused, also with
  `failOpen: true`. `failOpen` covers lookups that got no answer about the DID:
  network errors, rate limits, 5xx.

## 2.0.0-alpha.4 — 2026-12-27

Tested inside a running gateway on OpenClaw 2026.11.34, 2026.12.18 and
2026.12.21.

### Fixed

- **The plugin runs on current OpenClaw hosts.** 2.0.0-alpha.2 and alpha.3
  install there with "Installed plugin: moltrust" and are never started,
  because the manifest did not set `activation.onStartup`. No call, message or
  install was gated, with any `minTrustScore`, and no score was looked up.
- **The agent tools exist.** The host dropped `moltrust_verify`,
  `moltrust_trust_score` and `moltrust_endorse`: they were missing from
  `contracts.tools` and had `handler()` where the host calls `execute()`.
- **Inbound messages are gated.** The plugin used `inbound_claim`, which a
  current host calls only for conversations bound to the plugin. It now uses
  `before_dispatch`, which runs for every inbound message before the model.
- **Payment tools of MCP servers are gated.** The host names them
  `<server>__<tool>`. `sensitivePrefixes` was compared with the whole name, so
  `wallet__pay_send` passed. A prefix now matches the tool's own name as well.
- `installAllowlist` and `installBlocklist` apply to every install the gateway
  runs. In earlier versions skills, bundles, single files and packages without
  a name passed both lists. The blocklist matches the package name, the plugin
  id or the skill name. With either list set, an install that carries no name
  is blocked.
- A lookup that gets no answer within 10 seconds counts as failed and blocks,
  unless `failOpen: true`.
- `moltrust.status` reports the package version.

### Changed

- The README's install command is
  `openclaw plugins install npm:@moltrust/openclaw-plugin@alpha`. Without
  `npm:` the host searches ClawHub, without `@alpha` it refuses the prerelease.
- OpenClaw 2026.11.34 is the oldest supported host. An older one refuses the
  install.
- `event.metadata.did` is no longer read for messages: the host does not hand
  it over. The sender id has to be the DID.
- The package contains `assets/icon.png`.

## 2.0.0-alpha.3 — 2026-12-19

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
