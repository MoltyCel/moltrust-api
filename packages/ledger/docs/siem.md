# Ledger rows in a SIEM

Three ways in, all running on your side. MolTrust receives none of the rows.

| Your SIEM reads | Use |
|---|---|
| files with JSON lines (Splunk Universal Forwarder, Elastic Agent, Sentinel AMA, Datadog) | the NDJSON sink, no conversion |
| CEF over syslog | `syslogSink` |
| OCSF | `siemFileSink` or `syslogSink` with `format: 'ocsf'` |

```js
const { ledger } = require('@moltrust/ledger');
const { syslogSink, siemFileSink } = require('@moltrust/ledger/siem');

app.use(ledger({
  sink: [
    '/var/lib/moltrust/ledger.ndjson',
    syslogSink({ host: 'siem.internal', transport: 'tls', ca: fs.readFileSync('ca.pem') }),
    siemFileSink('/var/lib/moltrust/ocsf.ndjson', { format: 'ocsf' }),
  ],
  mode: 'log',
  site: 'shop-eu-1',
  jwks: '/etc/moltrust/jwks.json',
}));
```

The gateway service, `moltrust-ledger serve` ([gateway.md](gateway.md)), takes a
file path only. Its rows reach a SIEM through that file, the first way in the
table.

## Field mapping

The first backticked name in each cell is what the code writes; a test compares
this table with the code and with the output of a row that has every field set.

| Row field | CEF key | OCSF attribute |
|---|---|---|
| `v` | `cn1`, label `schemaVersion` | `metadata.log_version` |
| `ts` | `rt`, milliseconds since the epoch | `time`, milliseconds; the original text in `metadata.original_time` |
| `id` | `externalId` | `metadata.uid` |
| `method` | `requestMethod` | `http_request.http_method`, and `activity_id` / `type_uid` |
| `path` | `request`, cut at 1023 characters | `http_request.url.path` |
| `query_sha256` | `flexString1`, label `querySha256` | `unmapped.query_sha256` |
| `status` | `outcome` | `http_response.code`, and `status_code` / `status_id` |
| `ms` | `cfp1`, label `durationMs` | `duration`, whole milliseconds |
| `ip_net` | `src` for IPv4, `c6a2` for IPv6 | `src_endpoint.ip` |
| `ua` | `requestClientApplication` | `http_request.user_agent` |
| `id_level` | `cs2`, label `idLevel` | `unmapped.id_level` |
| `did` | `suser` | `actor.user.uid`, with `type_id` 99 and `type` "Agent" |
| `trust_score` | `cfp2`, label `trustScore` | `unmapped.trust_score` |
| `credential_types` | `cs6`, label `credentialTypes`, comma-separated | `unmapped.credential_types` |
| `signer` | `cs3`, label `signerUnverified` | `unmapped.signer` |
| `payer` | `cs4`, label `payerUnverified` | `unmapped.payer` |
| `amount` | `flexString2`, label `amountAsset`, first part, `-` if missing | `unmapped.amount` |
| `asset` | `flexString2`, label `amountAsset`, second part, `-` if missing | `unmapped.asset` |
| `claimed_did_sha256` | `cs5`, label `claimedDidSha256` | `unmapped.claimed_did_sha256` |
| `decision` | `act`, and the CEF signature ID | `action_id`, and `disposition_id` |
| `reason` | `cs1`, label `reason` | `status_detail` |
| `mode` | `cat` | `unmapped.mode` |
| `prev` | not exported | `unmapped.prev`, only in rows read back from a ledger file |
| `site` | `dvchost` | `dst_endpoint.svc_name` |

A field that is `null` in the row is left out, in both formats.

### What to know before writing a rule

- **`src` is a network, not a host.** The ledger keeps the IPv4 /24 or the IPv6
  /64, so `192.0.2.0` stands for all 256 addresses. A join against an asset list
  has to compare networks.
- **The user field is verified, everything labelled `Unverified` is not.** `suser`
  and `actor.user.uid` carry a DID only when the attestation and the proof
  verified. Signer, payer and claimed DID are what the request said about itself.
- **`trust_score` is not `risk_score`.** It counts the other way round, so the
  OCSF risk fields stay empty.

### Deletion and the hash chain

`retentionDays` and `moltrust-ledger erase` clean the NDJSON and SQLite ledgers.
Rows that went to the SIEM, or into a file of `siemFileSink`, stay there until
you delete them there, so set a retention period in the SIEM as well. To find the
rows of an erased caller, search for the DID or network you erased.

The chain in `prev` belongs to the ledger file and is checked there with
`moltrust-ledger verify-chain`. Events that come straight from the middleware
carry no `prev`. If you convert rows read back from a ledger with `toCef` or
`toOcsf`, leave out the control rows, which have a `chain` key.

## Severity and action

| Row | CEF severity | OCSF `severity_id` | syslog severity |
|---|---|---|---|
| `decision` = `deny` | 5 | 3 Medium | 4 warning |
| `decision` = `pass`, caller not verified | 3 | 2 Low | 5 notice |
| `decision` = `allow`, or `id_level` = `moltrust` with `pass` | 1 | 1 Informational | 6 informational |

| `decision` | OCSF `action_id` | OCSF `disposition_id` |
|---|---|---|
| `pass` | 1 Allowed | 17 Logged |
| `allow` | 1 Allowed | 1 Allowed |
| `deny` | 2 Denied | 2 Blocked |

## CEF

```
CEF:0|MolTrust|AgentLedger|0.1.0|pass|Agent request logged|3|rt=1797854400000 externalId=… dvchost=shop-eu cat=log act=pass requestMethod=GET request=/api/orders outcome=200 src=192.0.2.0 …
```

Backslash and pipe are escaped in the header, backslash and equals sign in the
values; line breaks in a value become `\n` and `\r`, other control characters a
space. A User-Agent cannot end the line or add a field.

## OCSF

Class HTTP Activity (4002), profiles `host` and `security_control`.

**OCSF version.** Events carry `metadata.version` 1.3.0. Amazon Security Lake
takes custom sources in "OCSF version 1.3 and earlier"
([AWS documentation](https://docs.aws.amazon.com/security-lake/latest/userguide/custom-sources.html),
read 2026-12-22). CI validates every test event against 1.3.0 and 1.10.0.

- OCSF 1.3 names eight HTTP methods. Any other method, PATCH included, is
  activity 99 with the method in `activity_name` and `unmapped.method`.
- `http_response.code` is required in 1.3. A row has no status when the client
  left before a response, or when it comes from `moltrust-ledger serve` (the
  gateway's log has it, see [gateway.md](gateway.md#status-and-ms)). The event
  then carries code 0 and `status_id` 0 (Unknown).
- Security Lake wants Parquet files in its own S3 layout. The ledger writes
  JSON lines; the conversion is a step on your side.
- `siemFileSink` does not rotate. It opens the file for each batch, so logrotate
  can move it away without a signal to the process.

## Syslog

RFC 5424 messages. `MSGID` is `CEF` or `OCSF`, there is no structured data, and
the body is UTF-8 without a byte order mark.

| `transport` | Default port | Framing |
|---|---|---|
| `udp` | 514 | one message per datagram |
| `tcp` | 514 | octet counting, or `framing: 'newline'` for a receiver that splits on line breaks |
| `tls` | 6514 | as `tcp`; TLS 1.2 or newer |

Further options: `format` (`cef`, `ocsf`), `facility` (default 16, local0),
`appName`, `hostname`, `ca`, `cert`, `key`, `servername`, `family` (4 or 6),
`timeoutMs` (default 5000), `maxPending` (default 10000).

- **TLS always verifies the collector's certificate.** Pass a private CA in
  `ca`, as contents and not as a path. `rejectUnauthorized: false` throws, and so
  does TLS material that cannot be read.
- **Syslog does not confirm anything.** `stats().written` means the operating
  system took the row. Over UDP a row can vanish on the way without a trace, and
  long rows may exceed what the network or the receiver accepts. Rows that
  arrive while the collector is unreachable are counted in `errors` and are
  gone; `stats().lastError` names the reason. Keep a file sink next to syslog.
- **UDP takes IPv4** when the collector's name has both kinds of address, because
  a sender cannot notice that nobody listens on the other one. Set `family: 6`
  for a collector on IPv6.
- After a broken connection the sink sends the current rows once more on a new
  one. A collector can see a row twice; `externalId` / `metadata.uid` is the key
  to remove duplicates.

A receiving rsyslog. The test (`test/integration/rsyslog.js`) uses the same module
and template form for UDP, TCP and TLS:

```
module(load="imtcp")
input(type="imtcp" port="514")
template(name="body" type="string" string="%msg%\n")
if $app-name == "moltrust-ledger" then action(type="omfile" file="/var/log/agent-ledger.cef" template="body")
```

rsyslog cuts messages at `maxMessageSize` (8 KiB by default).

## Splunk, by file

`props.conf` for the NDJSON file; `ts` is the event time:

```
[moltrust:ledger]
INDEXED_EXTRACTIONS = json
KV_MODE = none
TIMESTAMP_FIELDS = ts
TIME_FORMAT = %Y-%m-%dT%H:%M:%S.%3N%Z
SHOULD_LINEMERGE = false
```

`inputs.conf`:

```
[monitor:///var/lib/moltrust/ledger*.ndjson]
sourcetype = moltrust:ledger
index = main
```

The wildcard covers rotation: the ledger renames a full `ledger.ndjson` to
`ledger.<date>.<number>.ndjson`, which the pattern still matches. Give an OCSF
file a name it does not match.

Put both into an app that exports its settings (`metadata/default.meta` with
`export = system`). Otherwise `KV_MODE = none` does not apply in the Search app
and every field comes back twice. The app used in the test, with stanzas for the
CEF and OCSF files as well, is `test/integration/splunk-app`.

Then, for example:

```
index=main sourcetype="moltrust:ledger" | stats count by id_level, decision
```

CI loads the NDJSON, the CEF and the OCSF test file into a Splunk Enterprise
container and compares the search results with the files
(`.github/workflows/ledger-siem.yml`).
