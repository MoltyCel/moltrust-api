# moltrust-enforce: check an agent's action before it runs

Check an AI agent's action against its mandate before you execute it, and let anyone recompute the answer later from the same two inputs.

```bash
pip install moltrust-enforce
```

```python
from moltrust_enforce import action_digest, enforce_check, recompute

action = {"verb": "pay_invoice"}
mandate = {"grants": [{
    "type_fields": ["verb"],
    "action_binding": action_digest(action),
    "constraints": [{"type": "range", "field": "amount_minor", "lo": 1, "hi": 10000}],
    "disposition": "allow",
}]}

for amount in (2500, 50000):
    transaction = {"action": action, "amount_minor": amount}
    record = enforce_check(mandate, transaction)
    print(amount, record["verdict"], record["reason"])
    print("recomputed:", recompute(mandate, transaction, record))
```

This runs locally and checks a mandate you pass in; it does not verify who signed it. `EnforceClient` (extra `[client]`) asks the MolTrust API for a verdict.

Thin and explicit: no decorator, no framework hook, no hidden middleware. Two methods, and the operator sees what happens in both. Framework-agnostic — where the call sits in your own code is the operator's decision.

The SDK **checks** mandates. It does not issue them: creating and signing mandates is not part of it.

> **0.5.0 breaks every digest — for the second time, for a different reason.** The digested core carries no free text any more: neither the verdict's `reason` nor the one on each predicate. Both stay in the **response** — the reason remains readable — only outside the value two implementations have to hit byte for byte (AAE -02 §2.5.2/§2.5.3). Affected are the `core_digest` of verdict, ratification and AER decision; `action_binding`, `mandate_digest` and `transaction_digest` stay. How to tell: `enforce_version`, `ratify_version` and `aer_version` now read `"3.0"`. A record from 0.4.0 or earlier can no longer be recomputed with this package. Details in the [CHANGELOG](CHANGELOG.md).

## Installation

```bash
pip install moltrust-enforce              # recompute and verify only
pip install "moltrust-enforce[client]"    # plus the HTTP client for POST /enforce/check
```

The base carries `jcs` and `cryptography` — exactly what the recompute path needs. The HTTP client sits in the extra `client` from 0.4.0 on; a third party who only checks a verdict installs 5 packages instead of 12. `[verify]` is an empty extra and exists so that `pip install "moltrust-enforce[verify]"` runs and the answer sits in the package itself: the verifier needs nothing beyond the base.

**Change against 0.3.0:** there `httpx` came along unconditionally. Anyone who touches `EnforceClient` after the upgrade without the extra gets no bare `ModuleNotFoundError`, but:

```
EnforceClient needs the HTTP client, which is not installed. It moved into an extra
in 0.4.0: pip install 'moltrust-enforce[client]'. Recomputing and verifying work without it.
```

Releases are published to PyPI; the latest version there is the current one. Each publish is its own human-approved step. The current release digests a core without free text — see the note above and the [CHANGELOG](CHANGELOG.md).

## Pattern 1 — believe the server

The simple way. One call, one verdict.

```python
from moltrust_enforce import EnforceClient

client = EnforceClient("https://api.moltrust.ch", api_key=API_KEY)

verdict = client.check(mandate, transaction)

if verdict.permitted:
    execute(transaction)
else:
    log.warning("blocked: %s (%s)", verdict.verdict, verdict.reason)
```

`verdict.permitted` is true for `PERMIT` only. `PENDING` is not permission, `DENY` even less so.

## Pattern 2 — recompute it yourself

The actual point. The verdict hangs on mandate and transaction alone — no server state, no clock, no database. Whoever holds both inputs recomputes it locally and does not have to believe the server.

```python
verdict = client.check(mandate, transaction)
result = client.verify(verdict, mandate, transaction)

if not result.ok:
    # The server said something other than the inputs give.
    alert("enforce server disagrees with local recompute", result.mismatches)
    return                       # do not execute

if verdict.permitted:
    execute(transaction)
```

`verify()` checks three things: whether the response carries itself (`core_digest` matches the `core` shipped with it), whether the local evaluation yields the same digest, and whether the server names the same verdict as the local evaluation. Every deviation lands in `result.mismatches`.

It also works without a server at all — the kernel is public:

```python
from moltrust_enforce import enforce_check
local = enforce_check(mandate, transaction)
```

## A signed mandate

`check()` sends the mandate as plain JSON. The server decides over it and does not verify where it comes from; `verdict.authenticity["status"]` is then `not_checked`. If the owner signed the mandate as an AAE envelope, send the envelope:

```python
verdict = client.check_envelope(aae_jws, transaction,
                                ancestor_jws=[parent_jws],       # only for a delegated mandate
                                expected_issuer="did:moltrust:<owner>")

if verdict.permitted:                # implies verdict.mandate_verified
    execute(transaction)
```

The server verifies the signature against the key in force of the issuer's `did:moltrust`, the delegation chain, the validity window and the revocation endpoint the envelope names. Anything that does not hold, or cannot be determined, is a DENY; the code is in `verdict.authenticity["code"]`:

| Code | Meaning |
|---|---|
| `mandate_signature_invalid` | changed after signing, or signed by another key |
| `signing_key_not_in_force` | DID unknown or revoked, key retired, or not a `did:moltrust` |
| `envelope_invalid` | malformed, or the signer is not the issuer |
| `delegation_chain_invalid` | a parent is missing, or the child is broader than its parent |
| `outside_validity_window` | not yet valid, or expired |
| `mandate_revoked` / `revocation_unknown` | revoked, or no clear answer from the revocation endpoint |
| `envelope_condition_not_evaluated` | single-use, or a required CONSTRAINTS entry; `/enforce/check` keeps no state and evaluates grants only |
| `mandate_differs_from_envelope` | a `mandate` sent along is not the signed one |
| `issuer_not_expected` | the root of the chain is not `expected_issuer` |

Set `expected_issuer`. Without it a valid signature by any registered DID counts as verified. The check does not establish that the presenting agent is the subject of the envelope; `authenticity["not_checked"]` lists what was left out.

## Fail-closed

A PERMIT arises exclusively from a 200 response that was read and says PERMIT. Everything else is DENY:

| Situation | Result |
|---|---|
| Server unreachable, timeout, DNS failure | `DENY`, `from_server=False` |
| HTTP 4xx/5xx | `DENY`, `from_server=False` |
| Response is not JSON / has the wrong shape | `DENY`, `from_server=False` |
| `verdict` value unknown | `DENY`, `from_server=False` |
| No valid mandate in the request | `DENY` (the server answers 200 with a DENY record) |

For anyone who prefers to handle the failure as an exception:

```python
client = EnforceClient(..., on_transport_error="raise")   # raises EnforceTransportError
```

Both settings are fail-closed. A third, permitting behaviour does not exist — no switch that turns an unreachable check into permission.

## PENDING

`check()` returns `PENDING` unchanged. The SDK does not resolve it, and `permitted` stays False — a PENDING action never passes through here quietly.

The optional hook reports, it does not decide: its return value is ignored, the verdict stays `PENDING`.

```python
def queue_for_approval(verdict):
    approvals.put(verdict.core_digest)          # report

client = EnforceClient(..., on_pending=queue_for_approval)

verdict = client.check(mandate, transaction)
if verdict.pending:
    return                                       # the operator has to act
```

Without the hook the same happens, only without the report: `PENDING` comes back, `permitted` is False, nothing is executed.

## Mandate and transaction

A mandate carries grants. A grant binds to an action (`action_binding`), declares its fields (`type_fields`), holds constraints and a `disposition`:

```python
from moltrust_enforce import action_digest

action = {"verb": "transfer", "asset": "USDC", "chain": "base"}

mandate = {
    "grants": [{
        "action_binding": action_digest(action),
        "type_fields": ["verb", "asset", "chain"],    # what the action consists of
        "disposition": "allow",                       # allow | hold | forbid
        "constraints": [
            {"type": "exact", "field": "to", "value": "0xABC…"},
            {"type": "enum",  "field": "region", "values": ["CH", "DE"]},
            {"type": "range", "field": "amount", "lo": 0, "hi": 1000},
        ],
    }],
}

transaction = {"action": action, "to": "0xABC…", "region": "CH", "amount": 500}
```

`type_fields` separates the action from its arguments. The action must be an object and carry exactly these keys — none missing, none extra. `verb` is mandatory. Recipient and amount stay siblings of the action and are checked through constraints; if the amount moves into the action, it becomes part of the digest and every payment would be a different action. Without `type_fields` the grant is invalid, and a mandate consisting of it alone carries nothing.

`exact` compares exactly — no prefix, no case folding, no normalization; a vanity address with the same beginning fails. `enum` compares every element exactly. `range` is a closed integer interval `lo ≤ arg ≤ hi`; floating-point numbers are rejected because they break recomputability.

PERMIT exists only when a grant matches via `action_binding`, all of its constraints hold and the `disposition` is `allow`. An action that no grant addresses is DENY and never PENDING. `forbid` takes precedence over a permitting grant.

## AER — verdicts over live preconditions

From 0.4.0 on the SDK also evaluates constraints whose answer does not sit in the transaction: whether an authorization has been revoked, whether a recipient is on a sanctions list, which exchange rate applied to a fiat limit. Such facts live outside the decision and change; so that a third party can still recompute the verdict, every fact value is carried along as a signed statement with a validity window — an evidence item, packaged as a DSSE envelope (Dead Simple Signing Envelope, the signature format from the supply-chain world). All items of a decision sit in a bundle, the bundle has a hash `bundle_commit`, and that sits in the verdict record.

```python
from moltrust_enforce import build_bundle, f_ext, verify_record

# Four constraint types point at the bundle instead of at the transaction.
mandate = {"grants": [{
    "action_binding": action_digest(action),
    "type_fields": ["verb", "asset", "chain"],
    "disposition": "allow",
    "constraints": [
        {"type": "exact", "field": "to", "value": "0xABC…"},
        {"type": "evidence_bool", "query": {"kind": "revocation", "subject": "aae:0f3a"},
         "expect": False},
        {"type": "evidence_enum", "query": {"kind": "jurisdiction", "subject": "0xABC…"},
         "values": ["CH", "DE"]},
        {"type": "evidence_scaled_range", "field": "amount", "rate_scale": 6,
         "query": {"kind": "fx", "pair": "USDC/EUR"}, "lo": 0, "hi": 500},
    ],
}]}

bundle = build_bundle(items, mandate, transaction, "2026-08-31T12:00:00Z")
record = f_ext(mandate, transaction, bundle)     # pure, without network and without clock
```

`evidence_bool`, `evidence_enum` and `evidence_range` compare the value from the bundle. `evidence_scaled_range` converts an amount from the transaction with a rate from the bundle and checks it against a limit: the rate sits as an integer in units of `10**rate_scale`, and `amount * rate` is compared against `limit * 10**rate_scale`. 500 USDC minor units at a rate of 0.92 give 460 EUR minor units and hold under a limit of 500. The arithmetic runs without division and without rounding, because a floating-point intermediate step can give a different verdict depending on the platform.

Every evidence constraint additionally checks the window of its item against the `decision_timestamp` of the bundle. If an item for a question is missing, if the value has the wrong type, or if the timestamp lies outside the window, the result is DENY — the same fail-closed rule as in the static case. A mandate without evidence constraints gets the same verdict from `f_ext` as from `enforce_check`; `tests/test_aer_ext_core.py` holds that over a case corpus.

### Recomputing without a server: `moltrust-verify`

The verifier receives record, bundle, mandate, transaction and a trust list — a file that says which sources the checking party believes. It opens no connection and reads no clock:

```bash
moltrust-verify --input decision.json --trust-list sources.json
```

```
V1 PASS bundle commit and input binding hold
V2 PASS every item carries a signature from a trusted source
V3 PASS every item window covers the decision timestamp
V4 PASS recomputed PERMIT from the same inputs
V5 --   the receipt does not say whether the mandate signature was checked

PASS — recomputed verdict PERMIT
```

A finished decision to try out sits in [`examples/aer/`](examples/aer/) — `decision.json`, `trust.json` and the script that produces both.

V1 checks that the commit matches the bundle content and that bundle and record mean the same mandate and the same transaction. V2 checks per item an Ed25519 signature over the DSSE PAE against a key from the trust list. V3 checks per item the validity window against the decision timestamp. V4 recomputes `f_ext` and compares `core_digest` and verdict. V5 runs where the receipt carries `authenticity`: it repeats the check of the signed mandate, with the issuer's key from your trust list (source id: the DID, `keyid`: the `kid`). `NOT_CHECKED` means the service got the mandate without its signature; `--require-signed` turns that into a failure. Exit code 0 means no check fails; 1 means at least one does; 2 means the input was not readable in the first place. The same checks as a library: `verify_record(record, bundle, mandate, transaction, trust_list, authenticity=...)`.

What this establishes: the operator used exactly this evidence, it was valid at the decision timestamp, and exactly this verdict follows from it. What stays open: whether a named source told the truth. Whoever holds the key of a listed source can sign a wrong value inside the window, and a fact can change within a valid window — against that a short window helps, or a fresh fetch immediately before execution. Trust is thereby moved onto named, auditable sources and not removed.

The SDK checks evidence and does not issue any. Signing source adapters do not belong in the package; the trust list is brought by the checking party, because a verifier that first had to resolve keys online would be no offline verifier.

The check path also loads no HTTP stack: `EnforceClient` arrives on access (PEP 562), so `import moltrust_enforce.cli` pulls neither `httpx` nor `socket` or `ssl` into the process. Loaded are `jcs` and `cryptography`. `tests/test_aer_verify.py` measures that on the process and not on the source text. Without the extra `client`, httpx is not installed in the first place.

## Coupling to the server signature

The SDK is coupled to the signature from [PR #306](https://github.com/MoltyCel/moltrust-api/pull/306):

- Request `{"mandate": …, "transaction": …, "prev_core_digest": "sha256:<64 hex>"|null}`
  plus, for a delegated mandate, an optional `"ancestors": [<parent mandate>, …]` (root first). Each hop is checked for grant attenuation and recorded as a `grant_attenuation` predicate; without `ancestors` the core is unchanged.
- Or, instead of `mandate`, the signed form: `"aae_jws"`, optional `"ancestor_jws"` and `"expected_issuer"`.
- Response `{"verdict", "reason", "grant_index", "trace", "record": {"core", "core_digest"}, "authenticity"}`. `authenticity.status` is `verified`, `refused` or `not_checked`; it stands outside the digested core.

`src/moltrust_enforce/_core.py` is an unchanged copy of `app/enforcement/enforce_check.py`. Exactly one line differs: the import of the JCS canonicalization points at `moltrust_enforce._jcs` here instead of at `app.signature`, because the SDK has to work without the server package. Both refuse an integer outside ±(2^53−1) before calling `jcs`, which would otherwise hash it as its rounded neighbour (since 0.7.1; server since moltrust-api #788/#819). `tests/test_core_parity.py` checks both — that no second line differs, and that both versions deliver the same digests over a case corpus.

If the signature changes, the SDK has to follow.

## The gate — `require_moltrust`

> **Security advisory 2026-10-25:** self-issued credential types in gate attestations, `moltrust-enforce` 0.6.0 to 0.7.1 with `required_credentials`. [Advisory](https://github.com/MoltyCel/moltrust-api/blob/main/sdk/python/SECURITY-ADVISORY-2026-10-25.md)

A different job from the rest of this package. The mandate path asks *may this
action proceed*; the gate asks *who is calling, and what does MolTrust say
about them* — at the door of your own paid endpoint, with no call to us in the
request path.

```python
from moltrust_enforce.gate import require_moltrust, load_jwks

JWKS = load_jwks("/etc/moltrust/jwks.json")
gate = require_moltrust(min_score=60, jwks=JWKS)

decision = gate(request.method, request.url.path, request.headers)
if not decision.allowed:
    return JSONResponse({"error": decision.reason, "detail": decision.detail},
                        status_code=403)
```

The caller sends three headers: `X-MolTrust-Attestation` (the
`gate_attestation` field from `GET /skill/trust-score/<did>`),
`X-MolTrust-Timestamp`, and `X-MolTrust-Proof` — an Ed25519 signature over
method, path, DID and timestamp, made with the DID's own key.

The attestation carries the DID's **public key**, which is what makes the
offline check possible at all: `did:moltrust:<hex>` is a random identifier, not
a hash of a key, so without a signed statement binding the two you could verify
that a score exists for some DID and never that the caller is that DID.

### A discount for verified agents

Two prices on one route. Nothing is refused — the gate sets the price.

```python
verified = require_moltrust(min_score=60, jwks=JWKS)

@app.get("/guard/api/agent/score/{address}")
async def agent_score(address: str, request: Request):
    d = verified("GET", request.url.path, request.headers)
    price = "0.05" if d.allowed else "0.20"
    return await charge_and_answer(address, price, caller=d.did)
```

And the other shape, where the credential is the requirement and the score is
not consulted at all:

```python
auditors = require_moltrust(credential_type="SkillAuditCredential", jwks=JWKS)
```

### Deny by default

Every path that is not an explicit allow returns a denial, including a
malformed header and an unknown key id. Each denial names a `reason`
(`attestation_missing`, `attestation_invalid`, `proof_invalid`,
`score_withheld`, `score_below_minimum`, `track_record_invalid`,
`credential_missing`, …) so a caller can fix it without asking you what
happened.

**A withheld score is a denial.** A score we have not computed is not a low
score and it is not a pass. `allow_withheld=True` lets those agents through,
which is a reasonable choice for a discount tier and a bad one for a spend
authorisation. It does not bypass `min_score`: a withheld score is `None`, so a
numeric threshold still denies.

### How an agent qualifies

A score stays withheld until three endorsers exist, and an agent that registered
this morning has none. `allow_track_record=True` is the way past that, and it is
off by default. An agent gets there by registering, binding a Base wallet
(`GET /identity/nonce`, then `POST /identity/bind`), and issuing one credential
over it with `POST /credentials/track-record` — one call. Anchoring runs in a
batch every two hours, and the anchor shows up in
`GET /skill/trust-score/<did>`; that is what to poll. Calling the issuing
endpoint again inside a week with nothing changed returns the same credential
and answers `reused: true`.

The wallet clears two published thresholds: at least one transaction it sent
itself, and at least seven days of age. They are a cost rather than a quality
bar — a wallet with its own history cannot be produced on demand. The first one
bites: agent marketplaces relay gaslessly, so a busy worker wallet can still sit
at nonce 0.

With the option on, a well-formed `track_record` in the attestation stands in
for the score, and `min_score` is not consulted for that caller. `decision.via`
says which requirement carried the allow. The substitute covers a score nobody
computed, never one that came out low, and it appears only after the anchoring
batch has run.

### Replay

The proof is fresh within `max_age_seconds` (default 300). Inside that window
the same proof can be presented twice unless you pass `seen`, a callable that
records a proof and returns `False` if it has seen it before. It is called with
the verified signature as unpadded base64url, so a proof has one key however the
header spelled it. Without it the gate is replay-resistant, not replay-proof.

### Keeping the key set current

`load_jwks` reads a file or a dict and never fetches. Refreshing is an
operational step on your schedule:

```bash
curl -fsS https://api.moltrust.ch/.well-known/jwks.json > /etc/moltrust/jwks.json.new \
  && mv /etc/moltrust/jwks.json.new /etc/moltrust/jwks.json
```

A rotated key surfaces as `attestation_invalid` with `no key for kid …`, which
is the one denial that means refresh the file rather than blame the caller.

The Node port is `@moltrust/x402`; both verify the same attestation and the
same binding string, and their test suites assert the same denials.

## Receiver-side gate for x402

`moltrust_enforce.x402_gate` is for a merchant or an x402 facilitator. It registers one hook before verify and settle and aborts every payment that does not carry a MolTrust verdict bound to that one payment: same amount, payee, asset, network and EIP-3009 nonce. The check runs locally. No call to MolTrust, no network at all in the check path.

### Try it in two minutes

```bash
git clone https://github.com/MoltyCel/moltrust-api.git
cd moltrust-api/sdk/python
python3 -m venv .venv && . .venv/bin/activate      # Python 3.10 or newer
pip install -e .
python examples/x402_receiver_gate/run_example.py
```

Expected output, ending in exit code 0:

```
agent:    verdict PERMIT, core_digest sha256:ecd96c5aae7a0232...
agent:    PAYMENT-SIGNATURE header, 3468 chars
receiver: PASS  bound allow receipt                      [ok]
receiver: ABORT no receipt                             moltrust:receipt_missing: ...  [ok]
receiver: ABORT same receipt, another payment          moltrust:receipt_not_bound: ...  [ok]
receiver: ABORT tampered core_digest                   moltrust:receipt_tampered: ...  [ok]
result:   all expectations held
```

The example plays both sides of one payment and needs no API key; read it top to bottom, it is the whole integration.

### Receiver: register the hook

```python
from x402 import x402ResourceServer                      # x402 V2 Python SDK
from moltrust_enforce.x402_gate import request_url, require_moltrust_verdict, trust_mandates

# The mandate digests you accept. You get them from your customer when you onboard
# them (moltrust_enforce.x402_gate.mandate_digest(mandate) computes one).
hook = require_moltrust_verdict(accept_mandate=trust_mandates("sha256:…"),
                                expected_resource=request_url)   # required, see below

server = x402ResourceServer(facilitator_client)
server.on_before_verify(hook)
server.on_before_settle(hook)
```

`expected_resource` is required; without it the hook is not built (`TypeError`). It names the resource this server delivers for the request, and a payment whose `resource.url` names another one aborts with `payment_unreadable` (compared as sent, no normalization). Without it, a payment made out for one route would pass on another route at the same price, because the x402 middleware matches price, payee and asset and does not compare the URL. `request_url` reads the request URL from the hook context; x402 writes that URL into `resource.url` when the route sets no `resource` of its own. For a route with its own `resource`, pass a callable `(context) -> str`; for a server that sells one resource, the URL as a string. A callable that raises or returns no string aborts with `check_failed`.

A facilitator delivers no resource. It registers the hook on `x402Facilitator.on_before_verify` / `on_before_settle` with `expected_resource=ANY_RESOURCE`, which leaves only that comparison out. The hook returns `None` to let the payment continue and `x402.schemas.AbortResult(reason="moltrust:<code>: <detail>")` to stop it; without the x402 package installed it returns `moltrust_enforce.x402_gate.Abort` with the same `reason`. To use the check without a hook: `check_payment(payment_payload, requirements, accept_mandate=..., expected_resource=url)` returns a `PaymentDecision` (`allowed`, `reason`, `detail`, `verdict`, `core_digest`, `transaction`).

`accept_mandate` is required. It is called as `accept_mandate(mandate, mandate_digest, payer)` and must return `True` (the bool, not a truthy value) for a mandate you accept for that payer address. Without it, an agent could bring a mandate it wrote itself that allows everything. `trust_mandates(*digests)` accepts a fixed set; write your own callable to look digests up per payer.

### Agent: build the request

```python
from moltrust_enforce import EnforceClient
from moltrust_enforce.x402_gate import build_x402_headers, x402_transaction

payment = await x402_client.create_payment_payload(...)  # signed x402 V2 payload
transaction = x402_transaction(payment)                  # derive, never write by hand
verdict = EnforceClient("https://api.moltrust.ch", api_key=KEY).check(mandate, transaction)
headers = build_x402_headers(mandate, payment, verdict)  # {"PAYMENT-SIGNATURE": "..."}
```

`build_x402_headers` accepts the `Verdict` from `EnforceClient.check` or the raw `/enforce/check` JSON body. It recomputes the verdict locally first and raises `ReceiptError` if the receiver would reject it (not PERMIT, or made for a different payment), so a doomed payment is never sent. Extensions already on the payload are kept.

### What travels

The receipt sits inside the x402 payment payload under `extensions["moltrust"]`, because that is the part of a payment both hooks see:

```json
{
  "version": "moltrust-x402/v2",
  "mandate": { "grants": [ ... ] },
  "record": { "core": { ... }, "core_digest": "sha256:..." },
  "ancestors": [ ... ]
}
```

`ancestors` is optional (parent mandates of a delegated mandate, root first). The receipt carries **no transaction**; any `transaction` field next to it is ignored.

### Derivation rule

The transaction the verdict is recomputed over comes from the payment itself, never from what the agent states next to it. Accepted: x402 version 2, scheme `exact`, network `eip155:*`, EIP-3009 authorization. From `payload.authorization` (what the payer signed and what settles) and `accepted`:

```
{
  "action": {"verb": "x402.pay", "scheme": accepted.scheme,
             "network": accepted.network, "asset": lower(accepted.asset)},
  "from":   lower(authorization.from),
  "to":     lower(authorization.to),
  "amount": int(authorization.value),
  "nonce":  lower(authorization.nonce)
}
```

Before deriving: `authorization.to` must equal `accepted.payTo`, `authorization.value` must equal `accepted.amount`, and when the hook context carries the server's requirements, scheme, network, asset, amount and payTo must equal those too. Amounts are decimal strings up to 2^53−1. Addresses and the nonce are lowercased, so write mandate constraints on `to` and `from` in lowercase. A grant for x402 payments binds to the action above with `type_fields: ["verb", "scheme", "network", "asset"]` and checks payee, payer and amount through constraints (see the example).

### What passes

All of these, in this order; anything else aborts, including any parse error:

| Check | Abort reason |
|---|---|
| payment readable and inside the derivation rule | `payment_unreadable` |
| receipt present | `receipt_missing` |
| receipt well-formed, known version | `receipt_invalid` |
| `accept_mandate` returns `True` | `mandate_not_accepted` |
| `core_digest` is the digest of the shipped `core` | `receipt_tampered` |
| recomputed `core_digest` over mandate + derived transaction equals it | `receipt_not_bound` |
| recomputed verdict is `PERMIT` (a `hold` grant gives PENDING, `forbid` gives DENY) | `verdict_not_permit` |
| an unexpected exception | `check_failed` |

The EIP-3009 signature, balance and validity window stay with the facilitator. Replaying a receipt is bounded by the nonce: a receipt covers one nonce, and the token contract accepts each nonce once.

### Shared test vectors

`tests/x402-vectors.json` holds every case above as full payment payloads with the expected outcome, for ports to other languages. `tests/x402_vector_source.py` regenerates it; the suite fails when the two disagree.

## Amazon Ads — `moltrust_enforce.adapters.amazon_ads`

A gate in front of an agent's own Amazon Ads MCP calls. Your code keeps the Amazon
credentials and makes the call; MolTrust only answers allow, hold or forbid. Nothing in
this package talks to Amazon.

```python
from moltrust_enforce import EnforceClient
from moltrust_enforce.adapters.amazon_ads import (
    DOCUMENTED_TOOLS, AdsProfile, AmazonAdsGuard, Forbidden, HoldRequired)

profile = AdsProfile(
    mandate_id="agency-acme-2026q4",
    principal={"did": AGENCY_DID, "public_key": AGENCY_PUBKEY_HEX},
    tools=dict(DOCUMENTED_TOOLS),          # or a narrower pick
    account_ids=("ENTITY1ABC",), brands=("Acme Outdoor",),
    daily_budget_cap=50_000, hold_threshold=20_000,     # cents: 500.00 / 200.00
    total_daily_budget_cap=200_000, period_budget_cap=1_500_000,
    max_bid=500, max_bid_change_bp=2_500,               # 5.00, +/- 25 %
    valid_from="2026-10-01T00:00:00Z", valid_until="2026-12-31T23:59:59Z")

guard = AmazonAdsGuard(EnforceClient("https://api.moltrust.ch", api_key=KEY), profile)

try:
    guard.call(tool, args, my_amazon_call, context=my_account_state)
except HoldRequired as e:   # above the hold threshold: a person approves via /enforce/ratify
    queue_for_approval(e.outcome)
except Forbidden as e:      # outside the mandate; the reason names the limit
    log(e.outcome.reason)
```

`context` is your own view of the account (current budgets, current bids, brand per
campaign); values the adapter cannot derive count as unknown and end in forbid. One
call that changes several campaigns is checked per campaign, and the strictest verdict
decides. Encoding and the Amazon facts behind it: `docs/spec-fakten/aae-ads-profile.md`
in the server repository. Eight scenarios with verifiable AER records:
`python examples/amazon_ads/demo.py --out demo-output`.

## Deposit constraints — `moltrust_enforce.deposit`

`check_transfer` checks a planned inter-bank transfer against the `ch.moltrust.deposit.*` constraint types of a Verifiable Intent open payment mandate (holding period, rate threshold, transfers per period, insured counterparties, randomised execution window) and returns `allow`, `hold` or `forbid` with the reason.

```python
from moltrust_enforce import check_transfer, verify_deposit_evidence, window_offset_seconds

decision = check_transfer(mandate, transfer, history, bundle)
disposition, reason = decision            # "forbid", "rate difference below threshold"

verify_deposit_evidence(bundle, trust_list)                          # None = signatures and windows hold
window_offset_seconds("mandate-savings-0001", "rate-change-0042", 24)   # 25937, anyone can recompute it
```

Rates and deposit insurance status come only from the AER evidence bundle, never from a live lookup. Until a verifier implements these types, VI §5.4 requires it to reject any open mandate that carries them. Mapping, decisions beyond the draft and open questions: [docs/deposit-constraints-vi-mapping.md](docs/deposit-constraints-vi-mapping.md). Conformance vectors: `tests/deposit-vectors.json`.

## Automatic DID registration

`EnforceClient` authenticates with an API key or a DID. A client constructed
with neither registers a MolTrust DID for this installation on its first
`check()` or `ratify()` and sends it as `X-MolTrust-DID`. This section says
exactly what that does.

**When it runs.** Once per installation and API URL, on the first call of a
client that has no `api_key` and no `did`. It does not run when you pass
either, when the `CI` environment variable is set, or when you opt out.

**What is created.** An Ed25519 key pair, generated on your machine. The
private key never leaves it.

**What is sent.** Two requests to the client's base URL:
`GET /identity/register-challenge` and `POST /identity/register-pop` with the
public key, a signature over the challenge, a proof-of-work nonce, the display
name `moltrust-enforce-<first 12 hex characters of the public key>`, the
platform `usage-enforce` and the source `moltrust-enforce`. Nothing from your
mandates or transactions is sent. The registration is free and creates a public
registry entry for the DID, anchored on Base like any other registration.

**What is stored.** The DID, the public key and the private key, in
`~/.moltrust/enforce-identity.json` with file mode 0600 (another path with
`MOLTRUST_IDENTITY_FILE`). Every later client on the machine reuses it. Delete
the file to forget the identity.

**If it fails.** One warning in the `moltrust_enforce.autoregister` logger, and
the call goes out without a DID; the endpoint then answers as for any
unauthenticated request, and the client stays fail-closed (DENY). Registration
never raises.

**Opt out.** `EnforceClient(base_url, auto_register=False)`, or the environment
variable `MOLTRUST_NO_AUTO_REGISTER=1`. Opted out, a client without `api_key`
or `did` raises `ValueError` at construction, as before.

## Tests

```bash
cd sdk/python && pip install -e ".[test]" && pytest
```

## License

MIT
