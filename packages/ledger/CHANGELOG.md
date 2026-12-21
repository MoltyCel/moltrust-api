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
