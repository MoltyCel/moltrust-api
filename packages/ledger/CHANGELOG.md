# Changelog

## 0.1.0 (unreleased, not published)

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
