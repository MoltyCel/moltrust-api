# @moltrust/openclaw-plugin: trust checks for the agents your OpenClaw talks to

Set a minimum trust score and OpenClaw blocks payment tool calls and incoming messages that involve an AI agent below it or without a score.

```bash
openclaw plugins install npm:@moltrust/openclaw-plugin@alpha
```

Keep both the `npm:` prefix and `@alpha`. Gating is off until you set `minTrustScore` above 0 and restart the gateway. This is a preview release; the cases that are not gated are listed below.

v2 adds four lifecycle hooks — `before_install`, `before_tool_call`,
`before_dispatch`, `gateway_start` — on top of the v1 agent tools / slash
commands / gateway RPC / CLI surface.

> **Upgrade to 2.0.0-alpha.5.** 2.0.0-alpha.4 does not check every sender DID,
> and earlier versions block nothing on a current OpenClaw host. See
> [CHANGELOG.md](CHANGELOG.md).

> **Preview release.** v2.0.0-alpha.x is a public preview, not a Production
> Trust-Gating release. See *Security Posture & Roadmap* below for the
> v2.1 hardening list.

## Install

```bash
openclaw plugins install @moltrust/openclaw-plugin
```

This installs the plugin from ClawHub. In a script, add
`--force --accept-capabilities`.

To install the same package from npm, use
`openclaw plugins install npm:@moltrust/openclaw-plugin@alpha`. Keep `@alpha`:
the current version is a prerelease, and OpenClaw refuses it without the tag.

Requires OpenClaw 2026.11.34 or later; an older host refuses the install.

Set `minTrustScore` (see *Configuration*), restart your gateway and check that
it loaded the plugin. Its log names the hooks:

```
[plugins] [moltrust] v2 plugin registered — hooks: before_install, before_tool_call, before_dispatch, gateway_start
```

If that line is missing, no call and no message is gated.

## What's new in v2

| Hook | What it gates |
|---|---|
| `before_install` | Plugin and skill installs that go through the gateway, against `installAllowlist` / `installBlocklist` (package name, plugin id or skill name). With either list set, an install that carries no name is blocked |
| `before_tool_call` | Sensitive tool calls (default: `pay_*`, `transfer_*`, `x402_*`, `agent_call_*`) — blocks if own agent or any DID in params is below `minTrustScore`. Tools of an MCP server count by their own name: `wallet__pay_send` matches `pay_` |
| `before_dispatch` | Inbound messages whose sender id starts with `did:` — below `minTrustScore` the message does not reach the model and the sender gets a warning |
| `gateway_start` | Connectivity probe + optional self-verify |

All hooks are **opt-in by default** (`minTrustScore: 0` = no-op). Set a
non-zero threshold (e.g. `50`) to activate gating.

Three cases are not gated:

- **Messages from senders without a DID.** The host hands over the channel's
  sender id. A phone number or a chat handle has no trust score, so the message
  passes. Use the channel's own allowlist for those.
- **Payments without a DID in the parameters.** With only a wallet address in
  the call there is no counterparty to look up. `agentDid`, if set, is still
  checked.
- **Installs from the command line.** `openclaw plugins install` does not load
  plugins first, so `before_install` never runs. OpenClaw's
  `security.installPolicy` covers both paths.

New tool: `moltrust_endorse` — issue a SkillEndorsementCredential (W3C VC,
90-day) for another agent, posting to `POST /skill/endorse`.

## Configuration

```json
{
  "plugins": {
    "entries": {
      "moltrust": {
        "enabled": true,
        "config": {
          "apiKey": "mt_live_...",
          "minTrustScore": 50,
          "agentDid": "did:moltrust:your-agent",
          "verifyOnStart": true,
          "sensitivePrefixes": ["pay_", "transfer_", "x402_", "agent_call_"],
          "gateAllTools": false,
          "installAllowlist": [],
          "installBlocklist": [],
          "cacheTtlMs": 10000,
          "failOpen": false,
          "registerMoltrustTools": true
        }
      }
    }
  }
}
```

Get an API key at [api.moltrust.ch/auth/signup](https://api.moltrust.ch/auth/signup).

## Architecture

```
src/
├── openclaw-types.ts     vendored OpenClaw plugin SDK types (subset, from 2026.12.18)
├── client.ts             MolTrustClient + LRU cache (10 s TTL default)
├── utils.ts              extractDids / claimsDid / isCompleteDid
├── hooks/
│   ├── before-install.ts     makeBeforeInstallHandler({cfg, logger})
│   ├── before-tool-call.ts   makeBeforeToolCallHandler({cfg, client, logger})
│   ├── before-dispatch.ts    makeBeforeDispatchHandler({cfg, client, logger})
│   └── gateway-start.ts      makeGatewayStartHandler({cfg, client, logger})
└── index.ts              wires hooks + v1 tools/commands/RPC/CLI
```

Each hook handler uses a factory pattern (`makeXxxHandler(deps)`) so it's
unit-testable without an OpenClaw host.

## Tests

```bash
npm install
npm test       # vitest — hooks, client, host contract
npm run build  # produces dist/*.js + *.d.ts

# the gate inside a real gateway, against a local score stub
node tests/host/host-lab.mjs <openclaw package dir> . <empty state dir>
```

## Security Posture & Roadmap

### Fail-closed by default (v2.0.0-alpha.1)

When a MolTrust API lookup fails (network, rate-limit, 5xx, no answer within
10 seconds), `before_tool_call` and `before_dispatch` **block the call or
message** and name `failOpen=false` in the reason. This is the default — safe for Production
Trust-Gating.

Opt-in fail-open is available via `failOpen: true` for fleets where
availability matters more than trust-gating (e.g. internal dev environments,
non-financial tools). Set it explicitly and monitor the warn-log.

### A DID counts as a whole (v2.0.0-alpha.5)

An identifier that starts with `did:` is looked up as it stands, for a sender
and in the parameters of a payment. If it is not a complete DID, it is refused
without a lookup, also with `failOpen: true`. A DID URL is not a complete DID:
pass `did:moltrust:<id>`, without `#key-1`, a path or a query. The same goes for
a DID that the API rejects with HTTP 400 and for one longer than 256 characters.

### Withheld scores block (v2.0.0-alpha.3)

The gate compares `trust_score` from `GET /skill/trust-score/<did>`. A DID
whose score is withheld (`trust_score: null`, `withheld: true`, e.g. unknown
or too new) counts as below `minTrustScore` and is blocked, also with
`failOpen: true`: the lookup succeeded, it just returned no score.

**v2.0.0-alpha.2 is affected:** it read a field the API does not return and
let every DID through regardless of `minTrustScore`. Upgrade to
v2.0.0-alpha.5. See `CHANGELOG.md`.

### Response signature verification — planned for v2.1

This release does **not** verify the Ed25519 JWS signatures that
`api.moltrust.ch` returns on trust-score and verify responses (kid
`moltrust-registry-2026-v1`). It trusts HTTPS + JSON parsing.

In MITM-capable environments (Corporate-Proxy with custom CA, routing
manipulation, compromised edge node) an attacker could forge ALLOW/DENY
decisions. The fail-closed default mitigates the most common attack path
("API unreachable, fall through"), but does not stop active in-line
manipulation.

JWS verification is on the v2.1 roadmap as a dedicated design sprint
(JWKS bootstrap, key rotation, failure-mode spec). See [ADR
0001](../docs/decisions/0001-openclaw-jws-response-verification-deferred.md)
in the parent MolTrust API repo for the full reasoning.

### Cache TTL

Default `cacheTtlMs: 10000` (10 seconds). Tunes revocation latency vs.
API-call volume. Lower it to 0 to disable caching entirely; raise it only
if your `minTrustScore` threshold is well above the worst-case score of any
agent you'd permit (i.e. cache cannot mask a decision flip).

### OpenClaw version range

Tested inside a running gateway on OpenClaw 2026.11.34, 2026.12.18 and
2026.12.21.
`openclaw.compat.pluginApi` in `package.json` carries the lower bound, and
`openclaw plugins install` refuses the package on an older host.

OpenClaw calls its plugin API experimental, and a host release can change which
plugins it starts. The `openclaw-host` workflow in the source repository
repeats the gateway test every week on the latest OpenClaw release. After a
host upgrade, look for the log line shown under *Install*.

## Privacy & Data Handling

This plugin sends agent DIDs and (optionally) wallet addresses to
`api.moltrust.ch` for trust-score lookups. Specifically:

- **`before_tool_call`** sends your `agentDid` plus any DIDs found in the
  tool call's `params`.
- **`before_dispatch`** sends the sender id of an inbound message when it is a
  DID. Other sender ids, and the message itself, are not sent.
- **`gateway_start`** sends `agentDid` only if `verifyOnStart: true`.
- The `moltrust_verify` / `moltrust_trust_score` / `moltrust_endorse` tools
  send whichever DID/address the calling agent passes as the argument.

**Endpoint:** `https://api.moltrust.ch` (configurable via `apiUrl` —
self-hosting documented separately).

**Retention:** the MolTrust service stores trust-score lookups per the
operator's privacy policy at [moltrust.ch/privacy](https://moltrust.ch/privacy)
(MolTrust as data processor; you remain controller for your fleet's DIDs).

**Disabling automatic outbound calls:** set `minTrustScore: 0` and
`verifyOnStart: false`. The lifecycle hooks then make no outbound calls.
However, the `moltrust_verify` / `moltrust_trust_score` / `moltrust_endorse`
agent tools remain **registered with the agent runtime** — an LLM
hallucination or unintended chain-of-thought could still trigger them.

**True air-gap mode:** additionally set `registerMoltrustTools: false`.
The three `moltrust_*` agent tools are then **not exposed to the agent
runtime at all** — the LLM cannot invoke them. Slash commands
(`/trust`, `/trustscore`) and the gateway RPC methods remain available
for explicit operator/user invocations.

This is a trust-verification plugin — *intentional* use requires sending
DIDs to MolTrust. There is no way to gate agents on remote trust scores
without that round-trip. If you need air-gapped trust gating, set
`minTrustScore: 0` + `verifyOnStart: false` + `registerMoltrustTools: false`
and rely only on the (manual) slash commands for ad-hoc lookups.

## License

MIT © CryptoKRI GmbH (MolTrust), Zurich
