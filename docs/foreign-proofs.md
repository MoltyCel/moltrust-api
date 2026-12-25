# Foreign agent proofs: allow, deny, step_up

An agent calls your service and shows a proof in the format of its own ecosystem. `POST https://api.moltrust.ch/molcheck/foreign/check` checks that proof and answers `allow`, `deny` or `step_up`, with a MolCheck record you recompute yourself.

Two formats are supported:

| `format` | What the agent shows | What an `allow` tells you |
|---|---|---|
| `ap2` | an AP2 v0.2 payment mandate: the open mandate the user signed and the closed mandate the agent signed | the agent holds a user's payment mandate, and this payment is inside its limits |
| `ack-id` | an ACK-ID ControllerCredential and a signed handshake | the named controller owns the agent. ACK-ID states no scope and no limit, so this is no permission for an action |

Any other format is `deny`. x401 and ERC-8004 proofs can be checked without a decision at `POST /molcheck/foreign/verify`: an x401 proof is about a person, and an ERC-8004 record needs chain state, so neither shows offline that the calling agent is the one the proof is about.

## Request

Authentication: `X-API-Key`, a request signed by your DID (RFC 9421), or `X-MolTrust-DID`. 60 calls per minute, body up to 64 KiB.

| Member | Meaning |
|---|---|
| `format` | `ap2` or `ack-id` |
| `agent` | the agent that made the request to you. `ack-id`: its DID. `ap2`: its key as `did:key`, `did:jwk` or `urn:ietf:params:oauth:jwk-thumbprint:sha-256:<thumbprint>` (RFC 9278) |
| `proof` | what the agent sent. `ap2`: `{"mandate_chain": "<open>~~<closed>"}`. `ack-id`: `{"credential": "<VC-JWT>", "handshake": "<JWT>"}` |
| `context` | what you know yourself, see below |
| `step_up_authority` | optional `{"did", "public_key"}`: who may ratify a `step_up` |

Take `context` from your own state and never from the agent:

| `context` member | Format | Needed for `allow` |
|---|---|---|
| `nonce` | both | yes. The value you gave the agent for this request. Accept each nonce once; the service keeps no replay list |
| `audience` | both | yes. The identifier the agent had to sign for |
| `issuer_jwk`, or `issuer_jwks` with the `kid` of the token | `ap2` | yes. The key you trust for the open mandate |
| `open_checkout_hash` | `ap2` | yes. Hash of the open checkout mandate; without it the answer is `step_up` |
| `transaction_id` | `ap2` | no, but send it. If given, it has to match the closed mandate; without it an `allow` says nothing about which order is paid |
| `trusted_issuers` | `ack-id` | yes. List of issuer DIDs you accept |
| `agent_did_document` | `ack-id` | yes. The agent's DID document as you resolved it |
| `issuer_jwk` | `ack-id` | for issuers other than `did:key` and `did:jwk` |

```bash
curl -sS https://api.moltrust.ch/molcheck/foreign/check \
  -H "X-API-Key: $MOLTRUST_API_KEY" -H "Content-Type: application/json" \
  -d '{
    "format": "ap2",
    "agent": "urn:ietf:params:oauth:jwk-thumbprint:sha-256:<thumbprint of the agent key>",
    "proof": {"mandate_chain": "<open mandate>~~<closed mandate>"},
    "context": {
      "audience": "https://shop.example",
      "nonce": "<the nonce you issued>",
      "issuer_jwk": {"kty": "EC", "crv": "P-256", "x": "...", "y": "..."},
      "open_checkout_hash": "<hash of the open checkout mandate>"
    }
  }'
```

## Answer

HTTP 200 for each of the three outcomes:

| `outcome` | `verdict` | When | What to do |
|---|---|---|---|
| `allow` | `PERMIT` | signature, issuer, validity, binding and limits all hold | go on |
| `step_up` | `PENDING` | everything else holds, and one AP2 limit needs something only you have: the budget spent so far, earlier payments, the open checkout mandate | check that limit yourself, or have the record ratified |
| `deny` | `DENY` | everything else, including whatever could not be checked | stop |

`reasons` lists each open or failed check with `code`, `check` and `detail`; `reason` is the first of them as text. The codes are `unknown_format`, `format_not_supported`, `proof_malformed`, `signature_not_verified`, `issuer_not_trusted`, `validity_not_shown`, `revocation_not_checked`, `agent_binding_not_shown`, `limits_not_met` and `step_up_required`.

The other members are those of a MolCheck answer (`grant_index`, `trace`, `record`), the inputs of the record (`mandate`, `transaction`), and `checks`, `facts` and `limits` of the format. For AP2, `facts` holds payee, amount, currency and `transaction_id`: compare them with the order you are about to fulfil.

Some rules are stricter than the formats themselves. The open AP2 mandate needs an expiry, and the signature of the agent, on the closed mandate or the handshake, may be at most 300 seconds old. A limit the agent did not disclose is `deny`; a decoy digest looks the same and is `deny` too, so issue mandates without decoys. An ACK-ID credential with a status list is `deny`, because the service does not fetch the list. AP2 checkout mandates, x5c certificate chains and delegation from one agent to another are not read and end in `deny`.

HTTP 422 means that the body is not a request (no JSON, a repeated or unknown member, more than 64 KiB). Nothing is counted then.

## Recomputing the answer

The record depends on `mandate` and `transaction` alone:

```python
from moltrust_enforce import recompute
assert recompute(answer["mandate"], answer["transaction"], answer["record"])
```

`transaction` carries SHA-256 digests over the RFC 8785 form of `{"agent": ...}`, `{"proof": ...}` and `{"context": ...}`, so the record belongs to one proof and one set of inputs. To repeat the checks, send the same `proof` to `POST /molcheck/foreign/verify`, with `agent` added to `context` and `transaction.decided_at` as `at` (RFC 3339). Both ways are free.

## Ratifying a step_up

Name `step_up_authority` in the request, with the Ed25519 public key as 64 hex characters. That authority signs the record, and `POST /enforce/ratify` takes `prior_record`, `decision` and `authority_proof` as for any other `PENDING` record. The library call is `moltrust_enforce.statement_bytes(core_digest, "APPROVED", did)`.

## Cost

Each call draws one receipt from your verifier quota, whatever the outcome; there is no separate price. The same request again in the same calendar month (UTC) counts as the same operation. Quota, headers and the 402 answer: [evidence-quota.md](evidence-quota.md).
