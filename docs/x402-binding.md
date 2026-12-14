# x402: which payment fields a MolTrust verdict is bound to

`POST /enforce/check` takes any transaction and decides over the fields the
mandate constrains. The binding to one x402 payment happens at the receiver,
in the x402 gate: `moltrust_enforce.x402_gate` (Python) and
`@moltrust/x402/x402-gate` (JavaScript). The gate derives the transaction from
the signed payment, recomputes the verdict offline and lets the payment pass
only on a `PERMIT` with the `core_digest` the agent's receipt claims. Both
implementations replay `sdk/python/tests/x402-vectors.json` and reach a
byte-identical `core_digest`.

## Fields (receipt version `moltrust-x402/v2`)

Field names are those of the x402 v2 specification
(`coinbase/x402`, `specs/x402-specification-v2.md`: PaymentRequirements,
ResourceInfo, PaymentPayload, the EIP-3009 authorization of scheme `exact`).

| x402 field | in the derived transaction | bound | vector that moves only this field |
|---|---|---|---|
| `payload.authorization.from` (payer wallet) | `from` | yes; `acceptMandate` receives it | `b-other-payer` |
| `accepted.payTo` = `authorization.to` | `to` | yes, `to == payTo` enforced | `b-other-payee` |
| `accepted.amount` = `authorization.value` | `amount` | yes, `value == amount` enforced | `b-other-amount` |
| `accepted.asset` | `action.asset` | yes | `b-other-asset` |
| `accepted.network` | `action.network` | yes, `eip155:*` only | `b-other-network` |
| `accepted.scheme` | `action.scheme` | yes, `exact` only | (scheme other than `exact` is refused, `f-scheme`) |
| `payload.authorization.nonce` | `nonce` | yes | `b-other-nonce` |
| `resource.url` | `resource` | yes, since v2 | `b-other-resource` |
| `payload.authorization.validAfter` | `valid_after` | yes, since v2 | `b-other-valid-after` |
| `payload.authorization.validBefore` | `valid_before` | yes, since v2 | `b-other-valid-before` |
| `accepted.maxTimeoutSeconds` | — | no: a server parameter the payer does not sign | — |

"Bound" means the field enters `transaction_digest` and therefore
`core_digest`: a receipt made for one value does not pass on a payment with
another (`receipt_not_bound`). A mandate can also limit the field with a
constraint; vectors `c-validity-past-mandate` and `c-resource-not-in-mandate`
show a bound receipt that still gets `DENY` because the mandate excludes the
value.

v1 (`moltrust-x402/v1`) derived the first seven rows only. The gate refuses v1
receipts with `receipt_invalid` unless the receiver passes
`accept_legacy_v1=True` / `acceptLegacyV1: true`.

## Answer: allow, deny, step-up

The kernel answers `PERMIT`, `DENY` or `PENDING`. The gate maps them to the
three answers a receiver acts on, in `PaymentDecision.outcome`:

| kernel verdict | `outcome` | reason | what the receiver does |
|---|---|---|---|
| `PERMIT`, bound to this payment | `allow` | `ok` | lets verify and settle continue |
| `PENDING`, bound to this payment (grant with `disposition: "hold"`) | `step_up` | `step_up_required` | aborts; the agent gets the record ratified at `POST /enforce/ratify` and pays again |
| `DENY`, or any receipt or payment that cannot be checked | `deny` | the specific reason | aborts |

`PENDING` comes only from an explicit `hold` grant. An action no grant
addresses is `DENY`, never `step_up`.
