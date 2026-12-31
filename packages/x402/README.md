# @moltrust/x402: verify the agent before its x402 payment settles

Let an x402 endpoint refuse or discount agents by who they are and what they may pay, without a call to our server while the request is being served.

```bash
npm install @moltrust/x402 express
```

```js
const express = require('express');
const { requireMolTrust } = require('@moltrust/x402');

(async () => {
  const jwks = await (await fetch('https://api.moltrust.ch/.well-known/jwks.json')).json();

  const app = express();
  app.post('/audit', requireMolTrust({ minScore: 60, jwks }), (req, res) => res.json(req.moltrust));

  const server = app.listen(0, async () => {
    const res = await fetch(`http://127.0.0.1:${server.address().port}/audit`, { method: 'POST' });
    console.log(res.status, await res.text()); // an agent without proof is turned away
    server.close();
  });
})();
```

`requireMolTrust` checks who is calling. To check whether this particular payment is covered by the agent's mandate, register `requireMoltrustVerdict` before verify and before settle (below). A gate built without `operatorDid` registers one DID for your installation in the background; `MOLTRUST_NO_AUTO_REGISTER=1` turns that off.

> **Security advisory 2026-10-25:** self-issued credential types in gate attestations, `@moltrust/x402` 2.0.0 with `credentialType` or `requiredCredentials`. [Advisory](https://github.com/MoltyCel/moltrust-api/blob/main/sdk/python/SECURITY-ADVISORY-2026-10-25.md)

## How do I verify the counterparty agent in x402?

As the seller, register the MolTrust hook twice on your x402 resource server:
before verify and before settle. A payment then reaches your facilitator only
if the paying agent proves it is allowed to make exactly this payment.

```js
const { requestUrl, requireMoltrustVerdict, trustMandates } = require('@moltrust/x402/x402-gate');

const hook = requireMoltrustVerdict({
  acceptMandate: trustMandates(MANDATE_DIGEST),
  expectedResource: requestUrl,   // the URL this request is for; required
});
resourceServer.onBeforeVerify(hook).onBeforeSettle(hook);
```

The paying agent asks MolTrust for a verdict on the payment it is about to
make (`POST https://api.moltrust.ch/enforce/check`, with its mandate and the
transaction) and sends the record inside the x402 payment, under
`extensions.moltrust`. The hook makes no network call: it derives the
transaction from the payment (payee, amount, asset, network, nonce, resource
URL and validity window), recomputes the verdict from the mandate, and aborts
unless the result is a `PERMIT` bound to this payment. You choose which
mandates count by pinning their digests.

Working Express and Hono servers with the x402 middleware and the hook:
[Run the examples](#run-the-examples). Details, reasons and the derivation rule:
[Receiver-side gate for x402 payments](#receiver-side-gate-for-x402-payments).
For FastAPI, the Python package `moltrust-x402` has the same hook and an
example, `examples/fastapi_verify_payer.py`.

To check who the caller is rather than what it may pay, use `requireMolTrust`
below: the agent's MolTrust attestation and its own signature, offline.

## Why offline

Version 1 of this package asked `api.moltrust.ch` for a score on every request
and believed the answer. Two things were wrong with that.

It put a network call from your server into your request path, so an outage on
our side became latency on yours, and a timeout became a decision nobody
designed. And it verified nothing — the response was plain JSON over TLS, so
anyone able to answer that request could set any score they liked.

This version calls nobody. The caller brings a MolTrust-signed attestation and
a signature made with its own key. Both are checked against a key set you
already hold. The only thing that ever has to reach us is a periodic refresh of
that key set, on your schedule, outside the request path — and, once, the
background registration of an operator DID described in
[Automatic operator DID](#automatic-operator-did), which you can turn off.

## What the caller sends

| Header | What it is |
|---|---|
| `X-MolTrust-Attestation` | the `gate_attestation` field from `GET https://api.moltrust.ch/skill/trust-score/<did>` |
| `X-MolTrust-Timestamp` | unix seconds, the moment the proof was made |
| `X-MolTrust-Proof` | base64url Ed25519 signature over the binding string, made with the DID's own key |

The attestation is a compact JWS carrying the DID, its **public key**, the
trust score, whether the score is withheld, the credential types the DID holds,
and an expiry. The offline check depends on that public key: `did:moltrust:<hex>`
is a random identifier rather than a hash of a key, so without a signed
statement binding the two you could verify that a score exists for some DID and
never that the caller is that DID.

The proof binds one method, one path, one DID and one moment:

```
moltrust-gate/v1\nPOST\n/audit\ndid:moltrust:abc123\n1790003453
```

Signing a bare nonce would let anyone who saw the proof replay it against a
different route.

## Worked example: a discount for verified agents

Two prices on the same route. Verified agents pay 0.05 USDC, everyone else
0.20. Nothing is denied — the gate decides the price, not the access.

```js
const { gateFor, loadJwks } = require('@moltrust/x402');

const jwks = loadJwks('/etc/moltrust/jwks.json');
const verified = gateFor({ minScore: 60, jwks });

app.get('/guard/api/agent/score/:address', (req, res, next) => {
  const decision = verified(req.method, req.path, req.headers);
  req.price = decision.allowed ? '0.05' : '0.20';
  req.moltrust = decision;
  next();
}, x402Paywall(), handler);
```

And the other shape — a route that only verified agents may call at all, plus a
credential requirement:

```js
app.post('/guard/vc/skill/issue',
  requireMolTrust({
    minScore: 70,
    credentialType: 'SkillAuditCredential',
    jwks,
  }),
  handler);
```

## Deny by default

Everything that is not an explicit allow is a denial, including the cases that
look like infrastructure problems: a malformed header, an unknown key id, a key
set with nothing usable in it. Each denial names a reason, so a caller can fix
it without a support round-trip.

| `reason` | Meaning |
|---|---|
| `attestation_missing` | no `X-MolTrust-Attestation` |
| `proof_missing` | no proof or no timestamp |
| `attestation_invalid` | bad signature, unknown kid, expired, or a v1 payload |
| `proof_invalid` | wrong key, wrong route, wrong method, or stale |
| `proof_replayed` | seen before, when a replay store is configured |
| `score_withheld` | no score has been computed for this agent |
| `score_missing` | nothing to compare against `minScore` |
| `score_below_minimum` | the score is real and too low |
| `track_record_invalid` | the `track_record` is malformed or has no usable anchor |
| `credential_missing` | the DID does not hold a required credential |

**A withheld score is a denial.** A score we have not computed is not a low
score, and it is not a pass. `allowWithheld: true` lets those agents through —
a reasonable choice for a discount tier, a bad one for a spend authorisation.
It does not bypass `minScore`: a withheld score is `null`, so a numeric
threshold still denies.

## Invite the callers you turn away

A gate that only says no tells an unregistered agent nothing about how to stop
being turned away. Set `operatorDid` to your own `did:moltrust:` identifier and
every `attestation_missing` denial carries a free registration, with you as the
referrer:

```js
app.post('/audit', requireMolTrust({
  minScore: 60,
  jwks,
  operatorDid: 'did:moltrust:341e9f0e5a03b7df',
}), handler);
```

The 403 keeps every field it had and gains a `moltrustGate` block — the same
block the [moltguard](https://moltrust.ch) service puts in its 402:

```json
{
  "error": "attestation_missing",
  "detail": "send the gate_attestation from GET /skill/trust-score/<did> ...",
  "did": null,
  "docs": "https://moltrust.ch/developers.html?from=gate",
  "moltrustGate": {
    "reason": "attestation_missing",
    "detail": "send the gate_attestation from GET /skill/trust-score/<did> ...",
    "invite": {
      "register_url": "https://api.moltrust.ch/identity/register-pop",
      "challenge_url": "https://api.moltrust.ch/identity/register-challenge",
      "referrer_did": "did:moltrust:341e9f0e5a03b7df",
      "source": "x402-package-403",
      "text": "Registering this agent with MolTrust is free and needs no account: ..."
    }
  }
}
```

**What you get out of it.** An agent that registers through your invite is
recorded as having come from you, and MolTrust issues you a `ReferralCredential`
naming how many agents you brought in and how many of them went on to be active.
It is a verifiable credential like any other: anchored on Base, readable at
`GET /identity/verify/<your-did>`, and yours to show. You are not paid per
registration and nothing here costs you anything; what it buys is a public,
checkable record that agents entered the network through your gate.

**Two rules, and both are deliberate.** The invite goes out on
`attestation_missing` and nowhere else — the gate is offline and cannot tell an
unregistered agent from a registered one that forgot the header, and that reason
is the only shape in which an unregistered agent arrives. Every other denial
means the caller already has an identity and something about it failed, where an
invitation to register answers the wrong question. And with no `operatorDid`
configured there is no invite at all and no fallback referrer: crediting
registrations to a default DID would credit them to someone who never put the
gate up. A malformed DID counts as none.

## See it before you build it

`scripts/gate_probe.py` in the [moltrust-api
repository](https://github.com/MoltyCel/moltrust-api/blob/main/scripts/gate_probe.py)
asks one endpoint for its price twice — once plain, once presenting your
attestation — and prints both. It pays nothing and it signs with your key, not
ours; there is no wallet key in it and no address hardcoded.

```bash
pip install pynacl

# Read it first. --register generates a private key, and a script that
# generates a key is not one to run unread. It is 232 lines.
less scripts/gate_probe.py

# No DID yet? This mints one and prints its key. Two calls, no account.
python3 scripts/gate_probe.py --register

python3 scripts/gate_probe.py --did did:moltrust:... --key <64-hex-chars>
```

```
trust_score     None  (withheld: True)
track_record    anchored 0xf207a648cc41973000ec2594d8821623e04a813311d4577a869b3bc9a84a5adc

  without proof 50000   (0.050000 USDC)
  with proof    40000   (0.040000 USDC)

The proof is worth 20 % here. Nothing has been paid.
```

A DID minted a minute ago prints the same number twice and says why. Point
`--api` and `--guard` at your own host to probe a gate you run yourself.

## How an agent qualifies

A score is withheld until three endorsers exist, and an agent that registered
this morning has none. Left there, the gate denies every newcomer, permanently
and for a reason none of them can act on. `allowTrackRecord` is the way out.

An agent reaches it in three steps:

1. **Register.** `GET /identity/register-challenge`, solve the proof of work,
   `POST /identity/register-pop`.
2. **Bind a wallet.** `GET /identity/nonce`, then `POST /identity/bind` with the
   DID, the address, `wallet_chain: "base"` and a signature over the nonce.
3. **Issue a track record.** `POST /credentials/track-record`, once. MolTrust
   reads what that wallet has done on Base and issues a `TrackRecordCredential`
   carrying the numbers and the thresholds they were judged against. The
   credential is anchored in a batch every two hours — poll
   `GET /skill/trust-score/<did>` for the anchor rather than calling this
   endpoint again, which inside a week with nothing changed returns the same
   credential and answers `reused: true`.

The wallet has to clear two published thresholds: **at least one transaction it
sent itself**, and **at least seven days of age**. Both are a cost: a wallet
with its own history cannot be produced at the moment someone wants a discount.
The first threshold is the one that bites: most agent marketplaces relay
transactions gaslessly, so a worker wallet can be busy for weeks and still sit
at nonce 0.

```js
app.post('/paid', requireMolTrust({
  minScore: 50,
  allowTrackRecord: true,   // off by default
  jwks,
}), handler);
```

With the option on, an attestation carrying a well-formed `track_record` passes
where a withheld score alone would not, and `minScore` is not consulted for that
caller — there is no score to compare. `decision.via` says which requirement
carried it, `'score'` or `'track_record'`, so the two can be counted apart.

Three things worth knowing before you switch it on:

The substitute only covers a score **nobody computed**. A score that was
computed and came out low is still too low, and `allowTrackRecord` does not
touch it.

`track_record` appears in the attestation only once the credential is anchored,
which happens in a batch every two hours. `anchor_tx` is what a relying party
checks, and there is nothing honest to put there before the transaction exists.

The anchor is **not** verified in the request path. This module makes no network
calls. The signature over the attestation already covers those bytes, so nobody
without the registry key can invent them; if you want the chain checked as well,
read `decision.trackRecord.anchor_tx` and do it on your own schedule.

## Replay

The proof is fresh within `maxAgeSeconds` (default 300). Inside that window the
same proof can be presented more than once unless you pass `seen`, a function
that records a proof and returns `false` if it has seen it before:

```js
const used = new Map();
const seen = (proof) => {
  if (used.has(proof)) return false;
  used.set(proof, Date.now());
  return true;
};
requireMolTrust({ minScore: 60, jwks, seen });
```

`seen` is called with the verified signature as unpadded base64url, so a proof
has one key however the header spelled it.

Without it the gate is replay-resistant, not replay-proof. That is stated here
rather than left to be discovered.

## Automatic operator DID

Since 2.2.0 a gate built without `operatorDid` registers a MolTrust identity
(a `did:moltrust:` DID) for you, the operator, the first time it decides a
request. This section says exactly what that does.

**When it runs.** Once per installation, in the background, after the first
decision has been returned. No request waits for it, none can fail because of
it, and the request path makes no network call. It does not run when
`operatorDid` is set, when the `CI` environment variable is set, or when you
opt out.

**What is created.** An Ed25519 key pair, generated on your machine. The
private key never leaves it.

**What is sent.** Two requests to `api.moltrust.ch`:
`GET /identity/register-challenge` and `POST /identity/register-pop` with the
public key, a signature over the challenge, a proof-of-work nonce, the display
name `x402-gate-<first 12 hex characters of the public key>`, the platform
`usage-x402` and the source `x402-package`. Nothing about your requests, your
callers or your configuration is sent. The registration is free and creates a
public registry entry for the DID, anchored on Base like any other
registration.

**What is stored.** The DID, the public key and the private key, in
`~/.moltrust/x402-identity.json` with file mode 0600 (another path with
`MOLTRUST_IDENTITY_FILE`). Delete the file to forget the identity.

**What it changes.** Nothing in the gate's answers. The invite in a 403 still
appears only with an `operatorDid` you set yourself; to use the registered DID
as your referrer, copy it from the file into `operatorDid`.

**If it fails.** One line through `console.warn`, nothing else.

**Opt out.** `gateFor({ ..., autoRegister: false })` (also accepted by
`requireMolTrust`), or the environment variable `MOLTRUST_NO_AUTO_REGISTER=1`.

## Keeping the key set current

```bash
curl -fsS https://api.moltrust.ch/.well-known/jwks.json > /etc/moltrust/jwks.json.new \
  && mv /etc/moltrust/jwks.json.new /etc/moltrust/jwks.json
```

Run it on whatever schedule suits you and reload the process. A rotated key
shows up as `attestation_invalid` with `no key for kid …` in the detail, which
is the one denial that means *refresh the file*, not *the caller did something
wrong*.

## Receiver-side gate for x402 payments

`@moltrust/x402/x402-gate` checks a payment instead of a caller. A resource
server or a facilitator built on `@x402/core` registers one hook before verify
and before settle, and the hook aborts every payment that does not carry a
MolTrust verdict bound to that payment. The verdict is recomputed locally from
the mandate the agent sends and the transaction taken from the payment itself.
The check makes no network call.

```bash
npm install @moltrust/x402 @x402/core
```

```js
const {
  ANY_RESOURCE, requestUrl, requireMoltrustVerdict, trustMandates,
} = require('@moltrust/x402/x402-gate');

// The mandates you accept, by digest. Without this list an agent could bring a
// mandate that allows everything.
const acceptMandate = trustMandates(MANDATE_DIGEST);

// x402ResourceServer: the payment must name the URL this request is for.
const hook = requireMoltrustVerdict({ acceptMandate, expectedResource: requestUrl });
resourceServer.onBeforeVerify(hook).onBeforeSettle(hook);

// x402Facilitator: it delivers no resource, so it says so explicitly.
const fHook = requireMoltrustVerdict({ acceptMandate, expectedResource: ANY_RESOURCE });
facilitator.onBeforeVerify(fHook).onBeforeSettle(fHook);
```

`expectedResource` is required, and the hook is not built without it
(`TypeError`). It names the resource your server delivers for this request;
a payment whose `resource.url` names another one aborts with
`payment_unreadable`, compared as sent, without normalization. Without it, a
payment made out for one route would pass on another route at the same price:
`@x402/core` matches price, payee and asset and does not compare the URL.

- `requestUrl` reads the request URL from the hook context
  (`transportContext.request.adapter.getUrl()`). That is the URL `@x402/core`
  writes into `resource.url` of its 402 answer when the route sets no
  `resource` of its own.
- A route with its own `resource` in the route config: pass a function
  `(context) => string` that returns that value.
- A server that sells one resource: pass the URL as a string.
- `ANY_RESOURCE` leaves the comparison out. Use it only on a facilitator; the
  resource server in front of it registers its own hook with a URL.

A function that throws or returns no string aborts the payment with
`check_failed`.

`MANDATE_DIGEST` is `mandateDigest(mandate)` of a mandate you have agreed to,
the same value as `core.mandate_digest` in the agent's `/enforce/check` record.
`trustMandates` takes several digests, as arguments or as an array. For your
own rule, pass any `acceptMandate(mandate, mandateDigest, payer)` that returns
`true` for a mandate you accept from that payer; any other return value aborts.

The hook resolves to `undefined` when the payment may continue and to
`{ abort: true, reason }` otherwise; `@x402/core` then answers the payer with
the reason. `onDecision` receives every decision for logging.

Without `@x402/core`, call the check directly. It is synchronous and returns a
decision object:

```js
const { checkPayment, decodePaymentHeader } = require('@moltrust/x402/x402-gate');

const payload = decodePaymentHeader(req.headers['payment-signature']);
const d = checkPayment(payload, myRequirements, { acceptMandate, expectedResource: myUrl });
// d = { allowed, outcome, reason, detail, verdict, core_digest, mandate_digest, transaction }
if (!d.allowed) return res.status(402).json({ error: d.reason, detail: d.detail });
```

`allowed` is `true` only for a bound `PERMIT`. `myRequirements` are the
requirements your server issued for this route; pass `undefined` to skip that
comparison. `myUrl` is the URL of the resource you deliver for this request;
a payment whose `resource.url` names another URL aborts with
`payment_unreadable`. `checkPayment` compares it only when you pass it, so
pass it on every route that delivers something.

`outcome` is one of three answers:

| outcome | when | what happens |
|---|---|---|
| `allow` | the verdict is `PERMIT` and bound to this payment | the payment continues |
| `step_up` | the verdict is `PENDING` (a grant with `disposition: "hold"`) and bound to this payment | abort with `step_up_required`; the agent gets the record ratified at `POST /enforce/ratify` and pays again |
| `deny` | anything else | abort with the reason from the table below |

### What the agent sends

The receipt travels inside the x402 payment payload, under
`extensions.moltrust`, because that is the part of a payment both hooks see:

```json
{
  "version": "moltrust-x402/v2",
  "mandate": { "grants": [ ... ] },
  "record": { "core": { ... }, "core_digest": "sha256:..." },
  "ancestors": [ ... ]
}
```

`record` is the record from `POST /enforce/check`. `ancestors` is optional and
lists the parent mandates of a delegated mandate, root first. The receipt
carries no transaction.

On the agent side, `buildX402Headers(mandate, signedPaymentPayload,
checkResponse)` adds the receipt and returns the `PAYMENT-SIGNATURE` header.
It throws if the receipt would be rejected, so a payment attempt is never spent
on a receipt that cannot pass.

### Derivation rule

The transaction the verdict is recomputed for comes from the payment. Accepted
are x402 version 2, scheme `exact`, an `eip155:*` network and an EIP-3009
authorization. From `payload.authorization` (what the payer signed and what
settles), `accepted` (the requirements the payer chose) and `resource` (the
resource the payment is for; the x402 client copies it from the 402 answer):

```json
{
  "action": { "verb": "x402.pay", "scheme": "<accepted.scheme>",
              "network": "<accepted.network>", "asset": "<lower(accepted.asset)>" },
  "from":         "<lower(authorization.from)>",
  "to":           "<lower(authorization.to)>",
  "amount":       "<int(authorization.value)>",
  "nonce":        "<lower(authorization.nonce)>",
  "resource":     "<resource.url>",
  "valid_after":  "<int(authorization.validAfter)>",
  "valid_before": "<int(authorization.validBefore)>"
}
```

`amount` is an integer in the asset's smallest unit, `valid_after` and
`valid_before` are Unix seconds. Before deriving, `authorization.to` must equal
`accepted.payTo`, `authorization.value` must equal `accepted.amount` and
`validAfter` must lie before `validBefore`. When the hook context carries the
server's requirements, scheme, network, asset, amount and payTo must equal
those as well. Addresses and the nonce are lowercased, so constraints on `to`
or `from` in a mandate are written in lowercase. `resource.url` is taken as
sent, without normalization.

A mandate limits `resource` and the validity window like any other field, for
example `{ "type": "exact", "field": "resource", "value": "https://merchant.example/report" }`
or `{ "type": "range", "field": "valid_before", "lo": 0, "hi": 1798761600 }`
for an authorization that must lapse by the end of the mandate. The action
fields are unchanged, so a mandate written before keeps binding the same
action.

Receipt version `moltrust-x402/v2` added `resource`, `valid_after` and
`valid_before`. A `moltrust-x402/v1` receipt binds neither and aborts with
`receipt_invalid`; a receiver that still has to accept agents on the old
receipt passes `acceptLegacyV1: true` to `requireMoltrustVerdict` or
`checkPayment` and accepts that those payments are not bound to a resource or
a validity window.

### What passes

A payment passes when all four hold:

1. the receipt is present and well formed;
2. `acceptMandate` returns `true` for the mandate;
3. `core_digest` is the digest of the `core` shipped with it;
4. recomputing the verdict from the mandate and the derived transaction gives
   `PERMIT` and the same `core_digest`.

Every other path aborts, including a payload that cannot be read and any
exception inside the check. The checks run in the order of the table below and
the first one that fails gives the reason, so a payload that is not an x402
version 2 payment reports `payment_unreadable` even when it has no receipt
either. The reason is one of:

| reason | meaning |
|---|---|
| `payment_unreadable` | the payment falls outside the derivation rule |
| `receipt_missing` | no `extensions.moltrust` |
| `receipt_invalid` | wrong version (including `moltrust-x402/v1` without `acceptLegacyV1`), no mandate, no record, malformed digest |
| `mandate_not_accepted` | `acceptMandate` did not return `true` |
| `receipt_tampered` | `core_digest` is not the digest of `core` |
| `receipt_not_bound` | the record was made for another payment or mandate (amount, payee, asset, network, nonce, resource or validity window differ) |
| `step_up_required` | the verdict is `PENDING` from a grant with `disposition: "hold"`; `outcome` is `step_up` |
| `verdict_not_permit` | the verdict is `DENY` |
| `check_failed` | any other error, including an `acceptMandate` that throws |

### Run the examples

`examples/` holds an Express and a Hono server with the x402 payment
middleware and this hook. They run in one process without a network: the
facilitator is in-process with a stand-in scheme that accepts any signature,
and the MolTrust hook is the real one.

```bash
cd examples
npm install
node express.mjs
node hono.mjs
```

Each sends four requests and exits 0 when every answer is the expected one:

```
express on 127.0.0.1:<port>
1. no payment
   -> HTTP 402
2. payment, no receipt
  moltrust: abort (receipt_missing)
   -> HTTP 402
3. payment with a receipt bound to it
  moltrust: pass (ok)
  moltrust: pass (ok)
   -> HTTP 200 {"report":"paid content"}
4. the same receipt on another payment
  moltrust: abort (receipt_not_bound)
   -> HTTP 402
express: all four answers as expected
```

Request 1 carries no payment, so x402 answers 402 before the hook runs.

The pass appears twice because the hook runs before verify and again before
settle. `examples/setup.mjs` names the three stand-ins and what replaces each
in production: your facilitator's `HTTPFacilitatorClient`, `POST
/enforce/check`, and the agent's x402 client.

### Same decisions as the Python gate

The Python SDK has the same gate as `moltrust_enforce.x402_gate`
(moltrust-enforce 0.10.0). Both replay one vector file,
`sdk/python/tests/x402-vectors.json`, and reach the same decision with the
same reason; the recomputed `core_digest` is byte-identical. The verdict
engine (`enforce-core.js`) is checked against the enforce_check vectors of the
AAE conformance suite and against further cases written by
`test/make_core_vectors.py`.

## Testing

```bash
npm test
```

The suite builds its own registry key and its own agent key, so it runs with no
network at all. That is also the point: if any of this needed MolTrust to be
reachable, the tests could not run offline either.

## Upgrading from 1.x

`requireScore({ minScore })` is gone. It took a wallet address out of the
payment header and asked our API about it — no signature anywhere in the chain,
and no way for the caller to prove the wallet was theirs. There is no shim,
because a shim would have to either keep calling our API or silently start
denying every caller that has not been told about the new headers. Both are
worse than a version bump that says what changed.

MIT.
