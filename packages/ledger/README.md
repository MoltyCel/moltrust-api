# @moltrust/ledger

An inbound ledger for agent traffic. Put it in front of an Express app and it
writes one row per incoming call: who called as far as the request shows it,
what, when, and with which result. It works whether or not the caller has a
MolTrust identity, and it runs entirely on your side. Rows stay in your files;
MolTrust never sees them.

Version 0.1.0: `npm install @moltrust/ledger express`.
[docs/quickstart.md](docs/quickstart.md) leads to the first rows,
[docs/profiles.md](docs/profiles.md) says how long they are kept.

```js
const express = require('express');
const { ledger } = require('@moltrust/ledger');

const app = express();
const book = ledger({
  sink: '/var/lib/moltrust/ledger.ndjson',   // or 'ledger.db' for SQLite
  mode: 'log',                               // default; 'enforce' to block
  site: 'shop-eu-1',                         // your name for this installation
  jwks: '/etc/moltrust/jwks.json',           // https://api.moltrust.ch/.well-known/jwks.json
});
app.use(book);                               // first middleware
```

Refresh `jwks.json` once a day (cron). The ledger reads it at start; it never
fetches it.

## Behind an API gateway

`moltrust-ledger serve` writes the same rows for calls that pass an API gateway:
Envoy (ext_authz), nginx (auth_request) and Kong. [docs/gateway.md](docs/gateway.md)
has the options, the time limit and how to fill `status` from the gateway's log;
`examples/gateway/` has a docker compose setup for each.

## Modes

| `mode` | What happens to the request | Row `decision` |
|---|---|---|
| `log` (default) | always goes through to your app | `pass` |
| `enforce` | answered exactly as `requireMolTrust` from `@moltrust/x402` answers it: an allowed caller goes through with `req.moltrust` set, anyone else gets its 403 (or your `onDeny`) | `allow` / `deny` |

In `log` mode the ledger never blocks. A sink that cannot write, a malformed
header or an error in the ledger's own code is counted and never reaches the
request. The invariant `docs/invariants/c-ledger-log-never-blocks.yaml` checks
this daily, for the middleware and for `serve`.

The policy options of `requireMolTrust` are passed through: `minScore`,
`credentialType`, `requiredCredentials`, `maxAgeSeconds`, `allowWithheld`,
`allowTrackRecord`, `seen`, and `onDeny` in `enforce` mode.

## No calls to MolTrust

`autoRegister` is off and cannot be turned on (`autoRegister: true` throws).
Without that, `@moltrust/x402` would register an operator DID at
api.moltrust.ch on the first request. The ledger also sends no registration
invite in its 403. The identity check is offline against the JWKS you hold.

## Sinks

`sink` takes a path, `{ type: 'ndjson' | 'sqlite', path, maxPending }`, an object
with `write(row)`, or an array of these. NDJSON also takes `rotate`, see below.

- **NDJSON file**: one JSON object per line, appended. Splunk Universal
  Forwarder, Elastic Agent, Microsoft Sentinel AMA and Datadog read it without a
  connector.
- **SQLite** (path ending in `.db`, `.sqlite`, `.sqlite3`): table `ledger`, one
  column per field, `credential_types` as JSON text. Uses `node:sqlite`, so
  Node 22.13 or newer.
- **CEF over syslog, OCSF**: `syslogSink` and `siemFileSink` from
  `@moltrust/ledger/siem`, see [docs/siem.md](docs/siem.md).

Writes are queued and happen after the response; nothing on the request path
waits for a disk. A failed write loses those rows and counts them. The queue is
capped (`maxPending`, default 10000); rows beyond it are dropped and counted.
Neither sink stays broken: the next batch tries again.

```js
book.stats();   // { rows, sinkErrors, dropped, pending, rotateErrors, rowErrors, gateErrors,
                //   purged, retentionErrors }
await book.flush();
await book.close();
```

Watch `sinkErrors` and `dropped`. They are the only place a lost row shows up.

### Rotation of the NDJSON file

The file being written always keeps the name you gave it. It is renamed, and a
new one started, when the first row of a new UTC day arrives or when the next
row would take it over 100 MiB:

```
ledger.ndjson                    being written
ledger.2026-12-21.0001.ndjson    day of its first row, running number
ledger.2026-12-21.0002.ndjson
```

Point a log forwarder at `ledger*.ndjson`. Change the limits with
`{ type: 'ndjson', path, rotate: { maxBytes: 50 * 1024 * 1024, daily: true } }`;
`rotate: false` keeps one file. Leave rotation to the ledger: files renamed by
logrotate are unknown to it, and `verify-chain` reports their rows as missing.
The directory must be writable. If a rename fails, writing goes on in the current file and
`rotateErrors` counts it. Several processes may write to the same path (Node
cluster); a file can then exceed `maxBytes` by the rows in flight. Rotated files
are deleted by retention, see below. The SQLite sink does not rotate.

## Export

```
moltrust-ledger export --from 2026-12-01 --to 2026-12-31 --format csv \
  --ledger /var/lib/moltrust/ledger.ndjson --out december.csv
```

From this repository: `node packages/ledger/cli.js export …`.

| Option | |
|---|---|
| `--from`, `--to` | required. `YYYY-MM-DD` is the whole UTC day, `--to` included. A timestamp needs `Z` or an offset; as `--to` it is excluded. |
| `--format` | `csv`, the default and so far the only one |
| `--ledger` | the sink's path, or the environment variable `MOLTRUST_LEDGER`. NDJSON is read with all its rotated files; SQLite works too. |
| `--out` | a new file; an existing one is never overwritten. Without it the CSV goes to standard output. |

The CSV follows RFC 4180: UTF-8, comma, CRLF, the field names of the schema as
header, `null` as an empty cell, `credential_types` as JSON text. NDJSON rows
come in the order they were written, SQLite rows by `ts`. In code:
`require('@moltrust/ledger/export').exportCsv({ ledger, from, to, out })`.

Exit codes: 0 done, 1 failed, 2 wrong usage, 3 done with gaps. With 3 the ledger
holds lines that are not readable rows, for example one cut off by a full disk.
The export leaves them out and prints their number and the first positions.

**Formulas.** The caller chooses the User-Agent, and a spreadsheet runs a cell
such as `=HYPERLINK(…)`. Every cell that starts with `=`, `+`, `-`, `@`, tab or
CR therefore gets a leading `'`. For the unchanged value read the ledger itself.
Open the CSV with the comma as separator. A spreadsheet whose regional setting
splits at semicolons (German Excel on a double click) cuts cells in other
places, and the guard does not cover those; use its text import instead.

One million rows (543 MB in 6 files) took 14 s on an Apple M4:
`npm run bench:export`.

## Row schema, version 1

Every key is present in every row, `null` where it does not apply, in this
order.

| Field | Type | Content |
|---|---|---|
| `v` | int | schema version, 1 |
| `ts` | string | end of the response, RFC 3339 UTC |
| `id` | string | ULID of the row |
| `method` | string | HTTP method |
| `path` | string | path without query, max. 2048 chars |
| `query_sha256` | hex | SHA-256 of the query string, never the query itself |
| `status` | int | response status; `null` if the client left before a response, and in rows from `serve` |
| `ms` | float | duration; `null` in rows from `serve` |
| `ip_net` | string | IPv4 /24 or IPv6 /64 of `req.ip` (follows your `trust proxy` setting) |
| `ua` | string | User-Agent, max. 300 chars |
| `id_level` | enum | `moltrust`, `signed`, `payment`, `claimed`, `anonymous`: the highest level the request reached |
| `did`, `trust_score`, `credential_types` | string, number, list | only for `moltrust` |
| `signer` | string | Signature-Agent value or `keyid` |
| `payer`, `amount`, `asset` | string | from the x402 payment header |
| `claimed_did_sha256` | hex | SHA-256 of a DID the caller names without proving it |
| `decision` | enum | `pass`, `allow`, `deny` |
| `reason` | string | reason from the gate (`ok`, `attestation_missing`, `proof_invalid`, `score_withheld`, …) |
| `mode` | enum | `log`, `enforce` |
| `prev` | hex | SHA-256 of the row before, see "Hash chain"; `null` in the first row and in rows handed to your own sink |
| `site` | string | your `site` option |

### Identity levels

| `id_level` | Recognised by | Checked in 0.1.0 |
|---|---|---|
| `moltrust` | `X-MolTrust-Attestation` and proof, verified by `gateFor`. Also when your policy then denies (score below minimum, withheld score, missing credential): the caller is still identified. Not when the proof fails or is replayed. | yes, offline |
| `signed` | `Signature` and `Signature-Input` (RFC 9421, Web Bot Auth) | **no**: read, not verified. Verification is a later version. |
| `payment` | `PAYMENT-SIGNATURE` (x402 v2) or `X-Payment` (v1) with a payer address | **no**: read. `requireMoltrustVerdict` from `@moltrust/x402` is the check. |
| `claimed` | `X-Agent-DID`, `X-MolTrust-DID`, `Authorization: Bearer did:…` | no, and it cannot be: a header is not a proof |
| `anonymous` | none of the above | — |

The fields of every level the request shows are filled, so a verified MolTrust
caller who also pays has `payer` and `amount` in the same row.

### Test vectors

`test/id-level-vectors.json`, made by `node test/make-vectors.js` from constant
key seeds and a pinned clock. Expected values are written out by hand in the
generator, not computed by the ledger. A port of the ledger replays the same
file and must produce the same fields (except `ts`, `id`, `ms`).

## Data protection

IP only as network, query and claimed DIDs only as hashes, User-Agent clipped,
no other headers, no body. You are the controller of the rows; MolTrust
receives none. The path is stored as it is: an API that puts personal data into
paths has it in the ledger too.

### Retention

Rows older than `retentionDays` are removed from the file sinks when the ledger
starts and once a day after that, also under `moltrust-ledger serve`
(`--retention-days`). The default is 90, the range 7 to 730. With
`profile: 'regulated'` (`--profile regulated`) the default is 184 days, and a
shorter `retentionDays` is refused.

```js
ledger({ sink, site, jwks, retentionDays: 30 });
```

By hand: `moltrust-ledger purge --retention-days 30 --ledger <path>`. A row can
be up to a day older than the limit, and longer if the process does not run.
`stats().purged` counts the rows removed, `stats().retentionErrors` the runs that
failed. Your own sink has to do this itself, and the files of `siemFileSink`
are not covered.

### Erasure

```
moltrust-ledger erase --did did:web:agent.example --ledger <path>
moltrust-ledger erase --ip-net 203.0.113.0/24 --ledger <path>
moltrust-ledger erase --payer 0x... --ledger <path>
```

`--did` covers rows verified as that DID, rows that only claimed it, and rows
that name one of its keys as signer. `--ip-net` erases everyone in that network: the
ledger does not know the single address. If the DID or address also stands in
the path of other callers' rows, the command says how many; `--include-path`
erases those too.

The rows are replaced in the files, and SQLite overwrites their content. CSV
exports, backups, files of `siemFileSink` and rows already sent to a SIEM are
yours to clean. An NDJSON file that was changed is a new file to a log
forwarder, which may read it again.

Both commands work while the ledger is running.

### Hash chain

`prev` holds the SHA-256 of the row before, so a changed or missing row shows:

```
$ moltrust-ledger verify-chain --ledger <path>
OK: 1204 rows, 3 erased, 2 erasure and retention rows
head 5cf9c38f8b2d5bd18b0b04a14d944c020e79f699f505a4f987c4c02bc7d4f14e
```

Exit code 0 means the chain holds, 1 that it does not, with the places. For
NDJSON the hash is that of the line without its line feed, and `sha256sum` gives
the same.

Retention and erasure do not break the chain. They leave control rows, which
have `reason` set to `erased`, `erasure` or `retention`, a further key `chain`,
and `null` in the fields about the call. They appear in exports. An erasure row
says how the rows were selected (`did`, `ip_net`, `payer`) and never for whom.

The chain contains no secret. Someone who can write to the ledger can cut off its
end, or write it anew from some row on, and it will verify. Store the printed
head somewhere they cannot write, once a day for example, and check against it:
`verify-chain --expect <head>`. A head older than the retention limit is no
longer found.

An NDJSON ledger has a lock file next to it, `<ledger>.lock`. It lets several
processes write one chain. Leave it there.

## Not in 0.1.0

The local view, signed chain heads, Hono and Python ports.

## Tests

```
npm ci --ignore-scripts
npm test
```
