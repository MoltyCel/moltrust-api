# Changelog

## 0.1.0

First version on npm. Depends on `@moltrust/x402` 3.0.1 or a later 3.x.

- `ledger({ sink, mode, site, jwks })` Express middleware, one row per call,
  schema version 1.
- Modes `log` (default, never blocks) and `enforce` (answers like
  `requireMolTrust`).
- Sinks: NDJSON file and SQLite (`node:sqlite`), queued, failures counted.
- Five identity levels: `moltrust` verified offline; `signed` and `payment`
  read, not verified; `claimed`; `anonymous`.
- `autoRegister` fixed off; no network call on the request path.
- `moltrust-ledger export --from --to --format csv`: RFC 4180 CSV from an NDJSON
  ledger with its rotated files or from SQLite. Cells that a spreadsheet would
  run as a formula get a leading `'`.
- NDJSON rotation by UTC day and by size (100 MiB), on by default;
  `rotate: false` switches it off. `stats().rotateErrors` counts failures.
- `moltrust-ledger serve`: check service for Envoy ext_authz, nginx auth_request
  and Kong, with a docker compose example for each.
- Every row carries in `prev` the SHA-256 of the row before it, in both sinks.
  `moltrust-ledger verify-chain` checks it. The file sinks keep a small lock file
  (`<ledger>.lock`) so several processes can write one chain.
- Retention: rows older than `retentionDays` (default 90, 7 to 730) are removed
  at the start and once a day, or with `moltrust-ledger purge`.
  `stats().purged` and `stats().retentionErrors` count.
- Retention profile `regulated` (`profile: 'regulated'`, `--profile regulated`):
  rows are kept 184 days, at least six months, and a shorter `retentionDays` is
  refused. The default profile `standard` keeps them 90 days.
- `moltrust-ledger erase --did | --ip-net | --payer` removes the rows of one
  caller. Removals are recorded in control rows, so the chain still verifies.
- `@moltrust/ledger/siem`: a row as CEF or as OCSF 1.3.0 HTTP Activity,
  `syslogSink` (RFC 5424 over UDP, TCP and TLS) and `siemFileSink`. The mapping,
  field by field, is `MAPPING` in `siem.js`. Retention and `erase` do not reach
  what these two have written.
