# The ledger behind an API gateway

`moltrust-ledger serve` is the ledger as a small HTTP service. The gateway asks
it about each inbound call before it passes the call on; the service writes the
row. Nothing changes in the API behind the gateway.

```
caller ──▶ gateway ──▶ your API
              │ method, path, headers, caller's address
              ▼
        moltrust-ledger serve ──▶ ledger.ndjson or ledger.db
```

```
moltrust-ledger serve --site shop-eu-1 --jwks /etc/moltrust/jwks.json \
  --ledger /var/lib/moltrust/ledger.ndjson
```

| Option | Default | |
|---|---|---|
| `--site` | required | your name for this installation, in every row |
| `--jwks` | required | the MolTrust key set as a local file |
| `--ledger` | `$MOLTRUST_LEDGER` | sink path, as in the README |
| `--host`, `--port` | `127.0.0.1`, `8790` | where to listen |
| `--mode` | `log` | `log` or `enforce` |
| `--timeout-ms` | `50` | limit for one check |
| `--retention-days` | 90 | rows older than this are removed once a day, 7 to 730 |
| `--min-score`, `--credential-type` | none | policy for `enforce`, as in `requireMolTrust` |

The key set is read at start. Refresh the file once a day and restart the
service; the gateway lets calls through while it is away, and those calls have
no row.

Only the gateway should be able to reach the port. Whoever else can reach it
can write rows, and can claim any caller address in them.

## Examples

Each directory under `examples/gateway/` runs with docker compose 2.20 or newer:

```
cd packages/ledger/examples/gateway
curl -fsS https://api.moltrust.ch/.well-known/jwks.json -o jwks.json
cd nginx                      # or envoy, kong
docker compose up --build --wait
curl http://127.0.0.1:8080/api/orders
docker compose exec ledger cat /data/ledger.ndjson
```

| Gateway | File | How it asks |
|---|---|---|
| Envoy 1.39 | `envoy/envoy.yaml` | `ext_authz` with `http_service` and `path_prefix: /ext-authz` |
| nginx 1.31 | `nginx/ledger.conf` | `auth_request` to `/auth-request` |
| Kong 3.9 | `kong/kong.yml` | the bundled `pre-function` plugin, to `/auth-request` |

Kong bundles no `forward-auth` plugin, so the example makes the same call from
`pre-function`. It needs `untrusted_lua_sandbox_requires = resty.http` in Kong's
configuration.

`lab/run.sh nginx` (or `envoy`, `kong`) starts an example, makes three calls,
checks the three rows and then freezes and stops the ledger behind the running
gateway. CI runs it for all three.

### Another gateway

A gateway that can ask an HTTP service fits one of two forms.

- `/ext-authz<path>`: the request has the caller's method, and the caller's path
  and query after the prefix.
- `/auth-request`: `X-Original-Method` and `X-Original-URI` (path and query)
  carry them.

In both, the gateway sets `X-Real-IP` to the caller's address and passes the
caller's headers on. Have the gateway overwrite these three headers, since a
caller can send them too. Without `X-Real-IP` the row has no `ip_net`.

The headers the ledger reads are `User-Agent`, `Authorization` (only for
`Bearer did:…`), `X-MolTrust-*`, `X-Agent-DID`, `Signature`, `Signature-Input`,
`Signature-Agent`, `PAYMENT-SIGNATURE` and `X-Payment`.

## Time limit

In `log` mode the service answers 200 at once and checks behind the answer, so a
call costs one round trip to the service. A check that takes longer than
`--timeout-ms` is counted in `timeouts`; its row is written when it is done. The
service answers 200 to everything in this mode, including requests it cannot
read, because nginx and Envoy turn most other codes into an error for the caller.

The examples give the gateway a limit of 50 ms of its own for the case that the
service is frozen or gone. The call then goes through, as a rule without a row: a
service that was only frozen can still write one when it comes back. Each gateway
records these calls:

| Gateway | Where |
|---|---|
| Envoy | counter `ext_authz.failure_mode_allowed`, and `"ledger_id":null` in the status log |
| nginx | `"ledger_id":""` in the status log |
| Kong | no `ledger_id` in the status log, and a warning in the error log |

nginx and Kong apply the 50 ms to connecting, sending and reading separately.

In `enforce` mode the answer is the decision, 200 or 403. A check over the limit,
a service that is restarting and an unreadable request are 403. The example
configurations let calls through when the service does not answer. For `enforce`,
change that as well: `failure_mode_allow: false` in Envoy, no `error_page` line in
nginx, `kong.response.exit(503)` in Kong. Set `--timeout-ms` below the gateway's
own limit, so that the caller gets the reason.

## Counters

`GET /stats` on the service's port:

| Field | Meaning |
|---|---|
| `passed`, `denied` | answers 200 and 403 |
| `timeouts` | checks over the limit |
| `lost` | calls answered without a row: the checking thread was down, or more than 10000 checks were waiting |
| `unrecognised` | requests that name no call; the gateway configuration is wrong |
| `unparsed` | requests Node's HTTP parser refused |
| `workerRestarts` | restarts of the checking thread |
| `inFlight` | checks waiting |
| `ledger` | the counters of the README, `sinkErrors` and `dropped` among them; `null` if the checking thread does not answer |

`GET /healthz` is 200 while the checking thread is up, otherwise 503.

## `status` and `ms`

The gateway asks before it calls your API, so the service never sees the
response. Rows from `serve` have `status: null` and `ms: null`, and `ts` is the
time of the check. The gateway knows both values and writes them to its log.

The two are joined on the row's id. The service returns it as `X-Ledger-Id`, and
each example writes one line per call with that id:

| Gateway | How the id gets into the log | File in the example |
|---|---|---|
| nginx | `auth_request_set $ledger_id $upstream_http_x_ledger_id;` and a `log_format` with `$ledger_id`, `$status`, `$request_time` | `/var/log/nginx/ledger-status.log` |
| Envoy | `dynamic_metadata_from_headers`, then `%DYNAMIC_METADATA(envoy.filters.http.ext_authz:x-ledger-id)%`, `%RESPONSE_CODE%`, `%DURATION%` in the access log | `/tmp/ledger-status.log` |
| Kong | `kong.log.set_serialize_value("ledger_id", …)`, then the bundled `file-log` plugin | `/tmp/ledger-status.log` |

```
{"ledger_id":"01KD…","status":"404","seconds":"0.004"}
```

`fill-status.sh` reads both files and writes a third:

```
docker compose exec -T ledger cat /data/ledger.ndjson > ledger.ndjson
docker compose exec -T gateway cat /var/log/nginx/ledger-status.log > ledger-status.log
sh ../fill-status.sh ledger.ndjson ledger-status.log > filled.ndjson
```

It prints how many rows found their line, and how many calls went through the
gateway without an answer from the ledger. The original file stays as it is.
Keep it: it is the record, the filled file is derived from it, and
`verify-chain` holds only for the original.

- `ms` is then the gateway's duration for the whole call, the check included.
- A row without a line in the log keeps `null`. Envoy writes its log out every ten
  seconds, so the newest rows can be ahead of it.
- nginx logs 499 when the caller hung up before the response. The Express
  middleware has `null` there.
- For a SQLite ledger the same join is an `UPDATE … SET status, ms WHERE id = …`
  on a copy; the script handles NDJSON only.
- The ledger starts a new file each UTC day (README, "Rotation"). Rotate the
  status log at the same time and join day by day.
