# Changelog — MolTrust API

Changes to the public HTTP contract of `api.moltrust.ch`, newest first. Each
entry names the date it went live, what a caller sees differently, and when a
deprecated field goes away.

## Live with the deploy of ops DEFEKT-TRUST-0102 — an endorser passes on the trust it received, not the points it earned itself

Live since 02.01.2027 (04:24 UTC):

- The trust score of an endorsed agent (`GET /skill/trust-score/{did}`, `GET /trust/gate/{did}`
  and every route that shows the score) no longer contains points its endorsers earned on their
  own: interaction records, predictions, wallet, credentials and agent class. An agent keeps
  those points in its own score.
- Until now agents that endorsed each other in layers could reach a score above 50 without an
  endorsement from anybody else.
- `breakdown.propagated_score` is the mean of what the endorsers pass on. It no longer depends
  on which of them were asked for within the last hour.
- No field is added or removed.

## Live with the deploy of ops DEFEKT-API-0102 — football predictions are settled by the oracle only, one per game counts

Live since 02.01.2027 (03:37 UTC):

- `PATCH /sports/predictions/settle/{hash}` answers `409` for a football event with a date
  and a supported league. The result oracle settles these events. Until now the owner could
  close them by hand, and such a prediction dropped out of the track record. Polymarket and
  other sports are settled by hand as before.
- Of several predictions of one agent for the same game, only the first committed counts
  toward the prediction bonus, the track record, the badge and the leaderboard. Until now
  each spelling of the event counted on its own.
- For a league game the oracle asks for the season by the game's date, then the year before.
  Until now it asked with the calendar year only.
- Reported externally on 02.01.2027.

## Live with the deploy of ops VERIFIKATION-NULL-1231 — checking an agent, a credential or a delegation costs no credits

Live since 31.12.2026 (16:23 UTC):

- `GET /identity/verify/{did}`, `POST /credentials/verify` and `POST /delegation/verify`
  cost 0 credits, with an API key as without one. Until now a call with a key cost 1, 2
  and 1 credits, for a registered agent once its 60 free calls of the hour were used.
  `POST /delegation/verify` still needs a key.
- The three routes no longer count against the 60 free calls an hour, which stay for the
  priced reads.
- The rate limit of the three routes stays at 30 calls a minute.
- A key of the basic version reaches `POST /delegation/verify` too. Until now the answer
  was `403`.

## Live with the deploy of ops EINSTIEG-UMSETZUNG-1225 — the root names three ways in, a hex signature is named as such

Live since 31.12.2026 (09:10 UTC):

- `GET /` answers `200` with the three offers for agents in one order: Check, Identity,
  Trial access, each with its routes, and the spelling of key and signature. Until now it
  was a `404`. `info.description` of `/openapi.json` and `register_hint.offers` of a
  `401` carry the same offers.
- `GET /identity/register-challenge` returns a new field `encoding`: `public_key` is hex,
  `signature` is base64url without padding.
- A signature in hex is refused with that reason on `POST /identity/register-pop`,
  `POST /auth/signup-did`, `POST /identity/first-key` and `POST /identity/rotate-key`. It was
  refused before as well, without that reason. The status codes of
  register-pop (`401`) and signup-did (`400`) do not change.

## Live with the deploy of ops DEFEKT-ENDORSEMENT-AUSSTELLER-1224 — the issuer of an endorsement is the DID whose key signed

Live since 30.12.2026 (19:02 UTC):

- `issuer` of a new endorsement credential (`POST /skill/endorse`) is
  `did:web:api.moltrust.ch`. Until now it was the endorsing agent, although the registry
  signed it, and a W3C verifier library refused the credential.
- The endorsing agent is `credentialSubject.endorser`, covered by the signature. A
  caller who read it from `issuer` has to read it there.
- The second `@context` entry is `https://api.moltrust.ch/contexts/trust/v2`
  (`trust/v1` with `proof_format=hybrid`), as in our other credentials, instead of
  `https://moltrust.ch/credentials/v1`.
- `POST /credentials/verify` accepts endorsement credentials, new ones and those issued
  before. Until now it refused every one of them.
- Endorsement credentials issued before this date do not change and still name the
  endorsing agent as `issuer`. `GET /skill/endorsements/*` and the score do not change.

## Live with the deploy of ops FIX-EVALUATE-MANDAT-1230 — evaluate asks the mandate for the action, the grants and the subject

Live since 30.12.2026 (02:06 UTC):

- `POST /vc/aae/evaluate`: `action_context.action` is required, a non-empty string.
  Without it the answer is `422` and nothing is recorded.
- `ALLOW` needs the action in `mandate.actions` of the stored AAE, compared exactly
  (draft-kroehl-agentic-trust-aae-03 §5 step 6). Any other action gets `DENY` with
  `code: action_not_in_mandate` in the evaluation of type `action`. Until now the
  action was not compared with the mandate.
- An AAE whose mandate carries `grants` gets `DENY` with
  `code: mandate_grants_not_evaluated`, also when it carries `actions` (§2.2.1).
  Send it as `aae_jws` to `POST /enforce/check`, which evaluates grants.
- An AAE whose mandate carries neither `actions` nor `grants` gets `DENY` with
  `code: mandate_without_actions`.
- `agent_did` has to equal `credentialSubject.id` of the AAE (§5 step 4). Another agent
  gets `DENY` with `code: agent_not_subject` in the evaluation of type `subject`.
- These denials move no trust score and use up neither `single_use` nor `rate_limit`.

## Live with the deploy of ops DEFEKT-FIREWALL-CAEP-1229 — CAEP events reach the agent-firewall client

Live since 30.12.2026 (01:10 UTC):

- `GET /caep/pending/{did}`: every event carries `subject_did` and `emitted_at`,
  the two fields `@moltrust/agent-firewall` requires. `emitted_at` equals
  `created_at`. No field is removed.
- A revocation is now `event_type: did_revoked`, until now `agent_revoked`. A
  caller that compares against `agent_revoked` has to use the new name. Its
  `payload` carries `revoked_at`.

## Live with the deploy of ops FIX-KETTE-NUR-GRANTS-1229 and FIX-CONSTRAINTS-OBJEKT-1229 — chains of grants only, and `constraints` as an object

Live since 29.12.2026 (17:44 UTC for the chains, 18:24 UTC for `constraints`), on
`POST /vc/aae/submit`, `POST /enforce/check` and `POST /enforce/check-with-evidence`:

- A delegation chain whose mandates carry only `grants` is accepted, as in
  draft-kroehl-agentic-trust-aae-03 §2.2. Until now the chain check asked for `actions`
  on both sides. A child with `actions` under a parent without them is refused.
- `constraints` may be an array or an object with the type as the key, as in §2.3. Both
  get the same answer. Until now the object was refused.
- A constraint of the parent counts as optional only with `required: false`. With a value
  that is no boolean a child could leave it out until now; such a chain is refused.
- `moltrust-verify` and moltrust-enforce read both forms from 0.12.1.

## Live with the deploy of ops FIX-WIDERRUF-ANZEIGE-1223 — a revocation is stated, a revoked DID gets no new binding

Live since 29.12.2026 (20:38 UTC):

- `GET /reputation/query/{did}` and `POST /reputation/batch-sync`: every rating
  carries `revoked`, `null` or `{at, reason}`. For a revoked DID `score` is `0.0`
  and `grade` is `REVOKED`.
- `GET /compliance/report/{did}` states the revocation and shows no score for a
  revoked DID.
- `GET /sports/signals/verify/{provider_id}` carries `verified` and `revoked`.
  For a revoked provider the accuracy, ROI, confidence and calibration values are
  `null`.
- `GET /sports/signals/leaderboard` leaves out revoked providers.
- `GET /sports/signals/badge/{provider_id}.svg` reads `REVOKED` for a revoked
  provider. Every provider badge is now revalidated on each use instead of being
  cached for 300 seconds.
- `POST /identity/bind`, `/identity/bridge`, `/identity/bridge-simple` and
  `/identity/spiffe/bind` answer `403 did_revoked` for a revoked DID.
- `POST /enforce/check-with-evidence` answers `403 did_revoked` to the API key of
  a revoked DID.
- When the revocation status cannot be read, these four binding routes and the
  receipt route answer `503`.

## Live with the deploy of ops FIX-IPR-VERIFY-ANKER-1228 — IPR verification reads the anchor from Base

Live since 29.12.2026 (15:48 UTC):

- `POST /vc/ipr/verify`: before it answers `verified: true`, it reads the anchor
  transaction from Base and compares the root it carries with the root the
  record's Merkle proof leads to. It also checks the agent's signature again over
  the record as stored.
- `checks.chain_status` is new: `confirmed`, `mismatch`, `not_found` or, when
  another check failed first, `not_checked`.
- When Base cannot be read, the answer is `503` without a verdict. Repeat the
  call later.
- `GET /vc/ipr/{ipr_id}` returns `produced_at_signed`, the timestamp in the
  spelling the agent signed, so that a third party can check `agent_signature`.
  It is `null` for records stored before.

## Live with the deploy of ops FIX-AAE-VALIDITY-END-1227 — an AAE needs a start and an end

Live since 27.12.2026 (23:55 UTC):

- `POST /vc/aae/submit`: `validity.not_before` and `validity.not_after` are
  required, as in draft-kroehl-agentic-trust-aae-03 §2.4. Without one of them, or
  with a value that is no RFC 3339 timestamp with offset, the answer is `422` and
  names the member. `null` counts as absent. Until now an AAE without a
  delegation chain was stored without them.
- `POST /vc/aae/evaluate`: an AAE stored without one of them gets `DENY` with
  `code: validity_bound_missing` in the evaluation of type `validity`. Until now
  the missing bound was skipped, and an AAE without `not_after` never ended. Have
  such an AAE issued again under a new id with both members.
- `not_after: "9999-12-31T23:59:59Z"` is accepted as an end. Until now evaluate
  denied it as unparseable.

## Live with the deploy of ops KLASSEN-SWEEP-1219 — one spelling per wallet and DID, finite numbers, and a bridge signature that names the external DID

Live since 27.12.2026:

- `POST /identity/bridge`: the wallet signs a new message that names the
  external DID. `GET /identity/nonce` returns it as `bridge_message_template`.
  A signature over the binding message, which was used until now, gets `401`. A
  `did:pkh` or `did:ethr` is bridged only by the address it names, another
  wallet gets `403`.
- `POST /identity/import-score`: `external_score` has to lie in the range of its
  system, 0 to 1100 for `meeet` and 0 to 1 for the others. The answer names the
  `weight` of the import, at most 0.3. Until now a self-reported score could
  weigh up to 1.0.
- One external DID is one bridge in every spelling: hex addresses of `did:ethr`
  and `did:pkh` and the domain of `did:web` are stored in one form. A bridge
  made before is still found under the spelling it was made with.
- `POST /identity/bind` stores an EVM address in lower case, and the same wallet
  in another spelling counts as the same wallet. `GET /wallet/{address}` and
  `GET /identity/erc8004/{address}` find it in any spelling.
- The number fields that the OpenAPI schema lists for a request body have to be
  finite: `NaN`, `Infinity` and values too large for a double get `422`.
- `PATCH /sports/fantasy/lineups/settle/{commitment_hash}`: `rank` and
  `total_entries` start at 1, `rank` is not above `total_entries`, and score,
  prize and percentile are bounded.
- `POST /delegation/configure`: `delegation_permitted` has to be `true` or
  `false` as JSON. A string such as `"false"` was read as permission until now
  and gets `400`.
- `POST /compliance/incident` converts an offset in `awareness_date` to UTC and
  refuses a date in the future with `400`.

Live since 25.12.2026:

- `POST /skill/interaction-proof` answers `base_tx_hash: null`,
  `anchored_at: null` and `anchor_status: "not_anchored"`. These proofs are not
  anchored on Base, and the hash the route returned until then belonged to no
  transaction. `evidence_hash` and its use in `/skill/endorse` are unchanged.
- `POST /reseller/agents` binds a registered agent only when the request also
  carries that agent's own key in `X-API-Key`, otherwise it answers `403`. A DID
  that is not registered yet can be assigned ahead, as before.
- `POST /identity/erc8004/register`, and `/identity/register` with
  `erc8004: true`: the ERC-8004 entry counts against the daily limit of on-chain
  writes. When the limit is used up, the DID is registered without the entry and
  `erc8004.status` names the reason.

## Live with the deploy of ops FIX-SCHLUESSEL-503-1225 — 503 instead of "Invalid API key" while the keys are not loaded

- Live since 27.12.2026. An API that started without its database has not read
  the keys yet. In that state a call with a key it cannot confirm is answered
  with `503` and `Retry-After`. The `detail` says that the keys are not loaded
  and that this says nothing about your key: keep it and try again. Until now
  the answer was `403` or `401` "Invalid API key", for a valid key too.
- With the keys loaded nothing changes: an unknown key is still refused with
  `403` or `401`, as before.
- `POST /auth/signup` answers `503` when there is no database connection. Until
  now it answered `created` with a key that nobody had stored.

## Live with the deploy of ops MCP-V2-1225 — the MCP endpoint speaks 2026-07-28, and 45 of its 62 tools answer with fields

- Live since 27.12.2026, at the hosted MCP endpoint
  `https://api.moltrust.ch/mcp`, which now runs `moltrust-mcp-server` 1.4.0. A
  request that names MCP 2026-07-28 in the `MCP-Protocol-Version` header and in
  `_meta` is answered in that version, and `server/discover` lists it. That
  version has no `initialize`: a client that still sends one gets 2025-11-25 at
  most, and a client of 2025-11-25 or 2025-06-18 keeps its version.
- An unknown method is answered with `-32601` (method not found). Until now it
  was `-32602`, which still means wrong parameters.
- 45 of the 62 tools list their fields in `outputSchema` and return them in
  `structuredContent`, 13 did before. New are the 29 reading tools of the package
  and `ads_onboard`, `ads_mandate_template` and `ads_check`. For these tools
  `structuredContent.result`, the answer as one string, is gone. The text block
  stays.
- Every tool says in `openWorldHint` whether it reaches beyond MolTrust's own
  records, for example to Base or Polymarket.
- `mt_create_interaction_proof` takes a `timestamp` and names the one it used.
  Both agents have to send the same one. Until now the tool took a new one in
  every call, so the two records never matched.
- What else changed in the tools of the package is in its
  [changelog](https://github.com/MoltyCel/moltrust-mcp-server/blob/main/CHANGELOG.md).

## Live with the deploy of ops FIX-NACHWEIS-FORMAT-1223 — the proof on a new credential follows the W3C cryptosuite eddsa-jcs-2022

- Live since 27.12.2026. A new credential carries one `DataIntegrityProof` with
  the cryptosuite `eddsa-jcs-2022`. `proofValue` is base58btc with the multibase
  prefix `z`, and the `proof` object repeats the `@context` of the credential.
- Before, the proof was named `Ed25519Signature2020`, was made over JCS and
  written as hex, so a library that follows the name refused it.
- New credentials name the context
  `https://api.moltrust.ch/contexts/trust/v2`.
- Credentials issued before do not change. `POST /credentials/verify` takes both
  formats.
- Code that expects the type `Ed25519Signature2020` or a hex `proofValue` has to
  accept the new form.
- Hybrid credentials (`proof_format: "hybrid"`) do not change.
- `proof.created` stays equal to `validFrom`, so the leaf of an anchor is built
  as before.
- For a foreign verifier, ask `POST /credentials/issue` with
  `Accept: application/vc`. The default answer carries `renew_at` and, where
  pinned, `ipfs_cid` and `ipfs_url` beside the signed content, and they break
  the signature.
- Checked live with `@digitalbazaar/vc`: it accepts a new
  `AgentTrustCredential` and refuses it once the subject's DID is revoked. It
  reports the set bit under `statusResult` next to `verified: true`, so a
  caller has to read both.

## Live with the deploy of ops CHINA-BASIC-1226 — registration without a blockchain, and a plan covers the agent whose key bought it

- Live since 26.12.2026. `POST /identity/register-pop` takes the field `anchor`.
  `base` is the default and changes nothing. `none` selects the basic version:
  the same DID and the same signed credential, and MolTrust never writes
  anything about this agent to a blockchain. The choice is made once per key.
- `GET /identity/register-challenge?anchor=none` names the next steps for it.
- `GET /identity/verify/{did}`, `/identity/key/{did}`, `/skill/trust-score/{did}`,
  `/trust/gate/{did}`, `/a2a/agent-card/{did}` and `POST /credentials/verify`
  carry `basic_version` for such an agent, `/identity/resolve/{did}` carries
  `metadata.basicVersion`. The answers for all other agents are unchanged.
- The anchor of its credentials has the status `not_anchored`, with
  `reason: basic_version`, and its interaction records show `not_anchored` as
  well. `pending` still means that an anchor follows.
- Such an agent has no hourly free calls, no monthly credits and no free further
  credential. `403 not_in_basic_version` answers a call that needs an agent plan,
  and a call that needs a blockchain, which no plan adds.
- An agent registered with `POST /identity/register-pop` or
  `/identity/register-usage` that bought Base or Scale with its own key was not
  covered by that plan, and its calls went on costing credits. The plan covers
  it now.

## Live with the deploy of ops FIX-API-WIEDERHOLUNG-1225 — a paid call sent again with the same Idempotency-Key is charged and run once

- Live since 25.12.2026. The 21 routes that cost credits take the header
  `Idempotency-Key`, 1 to 255 letters, digits and `. _ : -`. The OpenAPI
  document lists it on each of them. A key that does not fit is refused with
  `400 invalid_idempotency_key`.
- The same key with the same request gets the first answer, with
  `Idempotency-Replayed: true` and `Age`: no second charge, no second run. The
  answer is kept for 24 hours per caller and route.
- `409 idempotency_key_reused`: the method, path, query or body differs.
  Nothing is run or charged.
- A second request that comes while the first one still runs waits up to 20
  seconds for its answer, then reads `409 idempotency_in_progress`.
- A call answered with an error is not kept, the same key runs it again.
- `409 idempotency_outcome_unknown`: the first call was interrupted while it was
  writing, and it is not run again. If our process stopped, the credits are
  given back. If the caller closed the connection, the charge stays.
- `409 idempotency_no_replay`: the first call succeeded and its answer could not
  be kept, for example because it was larger than 2 MiB.
- A charge whose call never ran is given back, with or without the header.
- A call whose handler failed on a plan or on the free tier was run a second
  time, against credits. It now runs once.
- Without the header, a request sent again is a new call and is charged again,
  as before.

## Live with the deploy of ops FIX-REGISTER-RENNEN-1225 — registrations sent at once keep the limits, and the welcome mail needs a confirmed address

- Live since 25.12.2026. Calls sent at the same moment can no longer register one
  name twice on `POST /identity/register`, `/identity/erc8004/register` and
  `/identity/register-pop`, or pass the limit per network or per mail domain on
  the first two. The number of agents each limit allows is unchanged.
- The limit per mail domain counts a key only when its address is confirmed for
  the account. An address that was only typed at signup no longer counts, so it
  cannot use up the limit of a domain.
- `POST /identity/register` sends the welcome mail only to an address confirmed
  for the account of the API key. A call with `email` gets `welcome_email` in the
  answer: `{"status": "queued"}`, or `{"status": "not_sent", "reason":
  "address_not_confirmed"}` with a `message`. A call without `email` gets the
  same answer as before.

## Live with the deploy of ops FIX-STRAFE-RUECKFALL-1223 — a confirmed violation cannot drop out of the score

- Live since 25.12.2026. If the violations of an agent, or of one of its
  endorsers, cannot be read, `GET /skill/trust-score/{did}` answers
  `trust_score: null`, `withheld: true`, `endorser_count: null` and
  `breakdown.violation_penalty: null`. `GET /trust/gate/{did}` answers `DENY`
  with `score_withheld`, also with `allow_cold_start=true`. Until now the penalty
  counted as 0, so the score went up.
- A confirmed and not reversed violation now lowers the score of a seed agent
  too, both its own score and what it passes on as an endorser. Until now a seed
  without endorsers kept its base score.
- `identity-spoofing`, `sybil` and `clone-impersonation` now cost 100 points, so
  the score is 0. New endorsers do not reduce this. It holds until the record is
  reversed. The DID is not revoked. Until now these records did not change the
  score.
- A score cached before the deploy was served for at most one more hour.

## Live with the deploy of ops FIX-AAE-VALIDFROM-1225 — an AAE is refused before its validFrom

- Live since 25.12.2026. `POST /vc/aae/submit` refuses an AAE whose `validFrom`
  is ahead with `422` and `code` `valid_from_in_future`. If it is the
  `validFrom` of an ancestor, the code is `ancestor_valid_from_in_future` and
  `ancestor` holds the id of that AAE. Nothing is stored. The subject challenge
  is used up by then; request a new one.
- A `validFrom` that is not an RFC 3339 timestamp with an offset is a `422` too.
  `null` counts as absent.
- `POST /vc/aae/evaluate` answers `DENY` with the same codes, in an evaluation
  of type `validity` for the presented AAE and `ancestor_validity` for an
  ancestor. The clock skew is the 30 seconds of `not_before`. Until now both
  routes read only `validity.not_before`.
- AAEs stored before this deploy: the `validFrom` of the AAE itself is read from
  its signed bytes. That of an ancestor was not recorded, so evaluate denies
  such a delegated AAE with `ancestor_valid_from_not_recorded`. Have it issued
  again under a new id and submit it with `ancestor_jws`.
- `POST /vc/aae/submit` answers `422` with the reason when `mandate`,
  `constraints`, `validity` or `mandate.delegation` has the wrong JSON type, or
  when an ancestor has no usable `delegation.depth`. Until then some of these
  ended in a server error, and a `delegation` that was not an object was stored
  as not delegated.

## Live with the deploy of ops FIX-MAILLINK-KLICK-1225 — opening a confirmation link no longer confirms the address

- Live since 25.12.2026. `GET /billing/confirm-email?token=…` changes nothing.
  A browser gets a page with one button; other callers get JSON with `confirmed`
  and `next`.
- `POST` to the same address confirms. The button of the page sends it. An agent
  without a browser sends it itself, `curl -X POST "<link>"`, with no body and no
  API key.
- A caller that confirmed by opening the link now reads `confirmed: false` and
  has to send the `POST`.
- Links mailed before the deploy stay valid for their 48 hours.
- Both confirmation mails and the `202` answer of `POST /billing/checkout` name
  the step.

## Live with the deploy of ops FIX-ERC8004-BESCHREIBUNG-1224 — erc8004/register stores the description

- Live since 25.12.2026. `POST /identity/erc8004/register` stores `description`
  as the agent's own unverified statement, as `POST /identity/register` does.
  Until then the route accepted the field, dropped it and did not say so.
  Descriptions sent before this deploy were not kept.
- The limit stays at 1024 characters. A description with a NUL character is
  refused with `422`.
- The OpenAPI document now says what becomes of `description`, and that
  `wallet_address` is not stored on this route. A wallet is bound with
  `POST /identity/bind`, as before.

## Live with the deploy of ops DEFEKT-API-1224 — a delegated AAE is refused when the issuer of an ancestor is revoked

- Live since 25.12.2026. `POST /vc/aae/evaluate` asks the registry about the
  issuer of every ancestor of a delegated AAE. If one of these DIDs is revoked,
  the answer is `DENY` with an evaluation of type `ancestor_revocation`, `code`
  `ancestor_issuer_revoked` and the id of that AAE in `ancestor`.
- Until now only the issuer of the presented AAE was asked about. That case still
  answers `403 did_revoked`.
- `POST /vc/aae/submit` is unchanged: it already refused a chain with a revoked
  issuer.
- Reported externally on 24.12.2026.

## Live with the deploy of ops FIX-PREDICTION-ALTBINDUNG-1225 — the integrity document names a DID only with a proven binding

- Live since 25.12.2026. `GET /prediction/integrity/{market_id}` shows `did`
  only when wallet and DID both signed the binding. Until 16.12.2026 a binding
  was stored without a proof. One made before 17.12.2026 now shows as `null`,
  and `verifiedWallets` does not count it.
- The wallet, its score and its position stay in the document. The document of a
  market with such a wallet changes, and its SHA-256 with it.
- To get the DID back, bind the wallet again with
  `POST /guard/prediction/wallet-link` and both proofs.

## Live with the deploy of ops FIX-ANKER-ROTATION-1225 — a rotated key is not anchored by an older transaction

- Live since 25.12.2026. After a key rotation, `GET /identity/key/{did}` no
  longer names the transaction that anchored the registration. A key without an
  anchor of its own answers `anchor_verified: false`, with `key_anchor_tx`,
  `key_anchor_block`, `anchor_source` and `explorer` set to `null`.
- `POST /identity/rotate-key` clears the anchor of the retired key. Neither
  `/identity/key/{did}` nor `keyAnchor` in the DID document shows it for the new
  key.
- Keys that were never rotated answer as before.

## Live with the deploy of ops DEFEKT-API-1219-2 — ERC-8004 dual registration has the limits of /identity/register

- Live since 25.12.2026. `POST /identity/erc8004/register` now answers `429` in
  the same three cases as `POST /identity/register`, with the same messages:
  - a third call with one API key within an hour, whether or not the first two
    succeeded, and from then on with the escalating backoff;
  - two new agents already registered from the same anonymized network (IPv4
    /24, IPv6 /64) in the last 24 hours;
  - two new agents already registered under the key's non-public email domain
    in the last 24 hours.
- Both routes count against one shared limit per network and per domain.
- A request refused this way creates no agent, grants no credits and sends
  nothing on-chain. Accepted requests answer as before.
- Reported externally on 19.12.2026.

## Live with the deploy of ops FIX-AAE-ELTERNWIDERRUF-1224 — a delegated AAE is refused when an ancestor is revoked

- Live since 25.12.2026. `POST /vc/aae/submit` asks the `revocation_check` of
  every ancestor on the delegation path that carries one. It answers `422` with
  `code` `ancestor_revoked` or `ancestor_revocation_unknown` and the id of that
  AAE in `ancestor`, and stores nothing.
- `POST /vc/aae/evaluate` asks again on every call. The answer is `DENY` with an
  evaluation of type `ancestor_revocation` and one of the same codes.
- A delegated AAE stored before this change has no record of its ancestors and
  is denied with `ancestors_not_recorded`. Have it issued again under a new id
  and submit it with `ancestor_jws`.
- A refusal at submit spends the challenge nonce. Fetch a new one from
  `POST /vc/aae/challenge` before the next attempt.

## Live with the deploy of ops MCP-SPEC-1224 — MolCheck and canary tools answer with fields

- Live since 25.12.2026, at the hosted MCP endpoint
  `https://api.moltrust.ch/mcp`. Thirteen tools now list their fields in
  `outputSchema` and return them in `structuredContent`: `molcheck_verdict`,
  `molcheck_mandate`, `molcheck_evidence`, `molcheck_registry`,
  `molcheck_verify`, the same five as `moltproof_*`, `canary_issue`,
  `canary_list` and `canary_events`.
- For these tools `structuredContent.result`, the answer as one string, is gone.
  A client that read it reads the fields, or the text block, which carries the
  same JSON as before.
- A field the service leaves out and the schema marks as optional is `null` in
  `structuredContent`. Fields the service adds later pass through.
- An answer that lacks a required field comes back with `isError: true`.
- The other tools of the endpoint are unchanged.

## Live with the deploy of ops DEFEKT-API-1223 — a delegation is recorded only with the parent's proof

- Live since 25.12.2026.
- `POST /credentials/issue` with a `delegation_chain` that names a parent (two
  or more DIDs) now needs `delegation_proof`: a token the parent mints with its
  own key through `POST /delegation/create`, with `audience_did` = the subject
  and the capability `{"moltrust:delegation": {"delegation/record": [{}]}}`.
  Without a valid proof the answer is `403 delegation_not_proven` and nothing
  is signed, stored or charged. Until now the subject's own key was enough, and
  where the parent permits delegation, `POST /credentials/verify-chain` then
  answered `"valid": true` for the link.
- A chain that does not end at `subject_did`, or a proof without a chain, is
  `400`. A revoked parent is `403 did_revoked`.
- If the delegation cannot be written the answer is `503
  delegation_not_recorded` and no credential is stored; until now the error was
  not reported.
- `hop_depth` in `GET /identity/delegations/{did}` counts the proofs, not the
  length of the chain in the request.
- Calls without `delegation_chain`, or with the subject alone, keep their
  answers.
- Reported externally on 23.12.2026.

## Live with the deploy of ops FIX-MCP-ISERROR-1223 — a refused MCP call is marked as an error

- Live since 25.12.2026, at the hosted MCP endpoint
  `https://api.moltrust.ch/mcp`. A refused call of `canary_*`, `ads_*`,
  `molcheck_*`, `moltproof_*` or `moltguard_credential_verify` now answers with
  `isError: true`. Until now the refusal came back as an ordinary result.
- Refused means: no API key or one the API does not accept, an argument the tool
  cannot use, a secret or credential in the arguments, or an error status from
  the service behind the tool. The text names the next step.
- The text starts with `Error executing tool <name>:`, then the JSON of the
  refusal. A client that read the text as JSON reads `isError` first.
- `ads_check` without a verdict, for example with a key the API does not accept,
  is such an error. The text still says `"disposition": "forbid"`.
- An answer stays a result, an invalid credential included.
- The other tools of the endpoint come from the `moltrust-mcp-server` package and
  change with a later release of it.

## Live with the deploy of ops FIX-SIGNUP-MAIL-1224 — `/auth/signup` issues a key on every call

- Live since 25.12.2026. `POST /auth/signup` no longer looks up the mail address.
  Every call answers `status: created` with a new key and an account of its own.
  Until now a second signup with the same address, also written as
  `name+tag@`, answered `status: exists` without a key.
- Existing keys keep working.
- The notice at 80 % of the monthly receipt quota goes only to an address
  confirmed for that account. An unconfirmed address gets a confirmation link in
  its place; once the address is confirmed, the next counted receipt sends the
  notice.
- `POST /billing/checkout` answers `429` when one network has already had five
  confirmation links sent to the same mail address within 24 hours.

## Live with the deploy of ops ERSTSCHLUESSEL-1224 — a DID registered without a key enters one, once

- Live since 25.12.2026. New: `POST /identity/first-key` enters the first
  Ed25519 key of a DID that was registered without one. It needs the API key of
  that DID and a signature by the new key: body `did`, `public_key` (64 hex),
  `challenge` from `GET /identity/register-challenge` and `signature`
  (base64url) over `moltrust-first-key/v1`, the DID, the public key in lowercase
  hex and the challenge, joined by newlines.
- It works once. A later call answers `409`; from then on the key is replaced
  only with `POST /identity/rotate-key`. Another DID's API key gets `403`, a
  wrong signature `401`, a challenge that does not verify `400`, and a revoked
  DID or a key that is or was in use `409`.
- `POST /identity/rotate-key` on a DID without a key still answers `409`; the
  message now names the new route, and so does `upgrade` in the answer of
  `POST /identity/register-usage`.
- `GET /identity/key/{did}` does not report the anchor of the registration for a
  key entered this way, because that anchor is older than the key.

## Live with the deploy of ops FIX-FELDER-ERC8004-1224 — `erc8004/register` names the fields it ignored

- Live since 25.12.2026. `POST /identity/erc8004/register` answers with
  `ignored_fields`, the names of the body fields the route does not know, as
  the three other register routes do. Until now they were dropped without a
  word.
- Unknown fields are still accepted. The key is there only when something was
  ignored, so a call with known fields gets the same answer as before.
- At most 32 names are listed, each cut after 64 characters;
  `ignored_fields_total` gives the count when there were more. Values are never
  repeated.

## Live with the deploy of ops ARCADE-KATALOG-1223 — test accounts for catalog reviewers

- Live since 24.12.2026. `POST /auth/reviewer-access` with an address at the mail
  domain of a listed MCP catalog sends a one-time code to that mailbox (202).
  `POST /auth/reviewer-access/claim` with the code returns a DID, an API key for
  30 days and 2,000 credits. Domains that are not listed get 403
  `domain_not_listed`. Limits: `docs/reviewer-access.md`.
- `POST /credits/transfer` refuses a transfer out of such an account with 402.

## Live with the deploy of ops VORSCHLAG-7990734355 — `register_url` names a route that exists

- Live since 24.12.2026. `GET /trust/gate/{did}` (every denial except
  `revoked`) and `GET /wallet/{address}` (a wallet with payments on record and no
  DID) answer with
  `register_url: https://api.moltrust.ch/identity/register-pop`. Until now it was
  `https://moltrust.ch/register`, a page that answers 404.
- The address takes a `POST`. Fetch the challenge first with
  `GET /identity/register-challenge`.
- `/wallet/{address}` no longer appends `?wallet=` to it.

## Live with the deploy of ops FIX-FELDER-STILL-1223 — register routes name the fields they ignored

- Live since 24.12.2026. `POST /identity/register`, `/identity/register-pop` and
  `/identity/register-usage` answer with `ignored_fields`, the names of the body
  fields the route does not know. Until now they were dropped without a word.
  The `409` of a repeat call on `register-usage` names them too.
- Unknown fields are still accepted. The key is there only when something was
  ignored, so a call with known fields gets the same answer as before.
- At most 32 names are listed, each cut after 64 characters;
  `ignored_fields_total` gives the count when there were more. Values are never
  repeated.

## Live with the deploy of ops DEFEKT-SCORE-NULL-1223 — a withheld score is no longer 0.0

- Live since 23.12.2026. `GET /x402/verify` and `GET /a2a/agent-card/{did}`
  answer a withheld score with `null` (`trust_score`, on the card `trust.score`)
  and `"withheld": true`. Until now they answered `0.0`. The field `withheld` is
  new on both, on the card inside `trust`.
- A score of 0 is still `0.0`, with `"withheld": false`.
- `GET /x402/verify` answers 503 when the score cannot be read from the
  database. Until now it answered 200 with `trust_score: 0.0`.
- For a revoked DID only the new field is added, with `"withheld": false`.

## Live with the deploy of ops FIX-IMPORT-REHAB-1223 — a confirmed violation lowers the score

- Live since 23.12.2026. For an agent scored from endorsements, a confirmed and
  not reversed violation now lowers the trust score: by 15 points for
  `authorization-abuse` and by 25 for `behavioral-fraud`. Each new endorser
  after the confirmation takes away a fifth of that. Until now the penalty was
  not applied, and for such an agent the penalty for breached constraints was
  dropped with it.
- The principal of the violation and an imported score do not count as a new
  endorser.
- `breakdown.violation_penalty` and `breakdown.violation_breakdown` report the
  amounts. A score cached before the deploy was served for at most one more
  hour.

## Live with the deploy of ops STATUSLISTE-1223 — credentials carry their revocation status

- Live since 23.12.2026. Every newly signed credential has a `credentialStatus`
  after [W3C Bitstring Status List v1.0](https://www.w3.org/TR/vc-bitstring-status-list/),
  with two entries: `revocation` (this credential was revoked) and `suspension`
  (the subject's DID is revoked; `POST /identity/unrevoke/{did}` clears it). A
  credential with either bit set should be refused.
- `GET /status-lists/{purpose}/{list_no}` is new and needs no API key. It returns
  the signed list as `application/vc` with an `eddsa-jcs-2022` proof; the key is
  in `/.well-known/did.json`. A revocation is in the next fetch. A kept copy is
  valid for at most 24 hours (`validUntil`).
- Credentials issued before this date do not change and name no status list. For
  them, `POST /credentials/verify` remains the way to learn of a revocation.
  `POST /credentials/renew` (from 30 days before expiry) and
  `POST /credentials/issue` return credentials with the field.
- Issuing routes answer 503 `credential_status_unavailable` if no list position
  can be reserved. Nothing is signed, stored or charged then. On the
  registration routes the DID already exists at that point.
- The proof on the credential itself keeps its current format.
- In an endorsement credential issued before 30.12.2026 (19:02 UTC) the issuer is
  the endorsing agent, while the status list is issued by MolTrust. A verifier
  library that requires both issuers to match has to allow this for these
  credentials.
- Credentials issued under `/guard` do not carry the field yet.

## Live with the deploy of ops DEFEKT-SPIFFE-SCORE-1223 — a withheld score is stated as withheld

- Live since 23.12.2026. `GET /identity/spiffe/{spiffe_uri}` and
  `GET /attestations/{attestation_id}` answer a withheld score with `null`
  (`trust_score` and `value`), grade `N/A` and `"withheld": true`. Until now they
  answered `-1.0` and grade `F`. The field `withheld` is new on both.
- Both routes compute an expired score again before they hand it out. For a bound
  DID that had not been scored yet, the SPIFFE route now computes the score;
  until now `trust_score` and `grade` were `null`.
- `GET /attestations/{attestation_id}`: `issued_at` and `expires_at` are the
  validity period of the score, as in `/skill/trust-score/{did}`. Until now
  `expires_at` was one hour after the call.
- For a revoked DID only the new field is added, with `"withheld": false`.

## Live with the deploy of ops FIX-IMPORT-ENDORSER-1223 — a score import counts as no endorser

- Live since 23.12.2026. The trust score no longer reads an imported score
  (`POST /identity/import-score`, `POST /identity/register-batch`) as an
  endorser: it counts neither toward the minimum of three endorsers nor in the
  score. Until now two endorsers and an import met the minimum.
- `endorser_count` no longer includes the import. An agent with an import and no
  endorsements has `endorser_count: 0` and is treated like any agent without
  endorsements, including the opt-in cold-start answer.
- A low imported value no longer lowers a score either.
- The import routes answer as before, and `GET /skill/endorsements/{did}` still
  lists the row.

## Live with the server change of ops FIX-ASVS-10 — plain HTTP is refused

- `http://api.moltrust.ch` answers an API path with 403 and
  `{"error": "https_required", "detail": …}`. Until now it redirected to HTTPS
  with a 301, and a client set to `http://` sent its API key in clear text on
  every call before the redirect. Set the base URL to
  `https://api.moltrust.ch`. If a client has used `http://` with a key, replace
  the key.
- `/docs` and `/redoc` still redirect to HTTPS.
- The SVG badges (`/badge/{did}`, `/identity/badge/{did}.svg`,
  `/sports/signals/badge/{provider_id}.svg`) are sent as
  `image/svg+xml; charset=utf-8`. The `charset` is new; the images are the same.

## Live with the deploy of ops FIX-ASVS-8 — a SPIFFE ID is bound only with an SVID from its trust domain

- `POST /identity/spiffe/bind` accepts an SVID only if it chains to the CA
  certificates configured for its trust domain. Until now a certificate the
  caller had signed itself was enough. New answers: 422 `trust_bundle_missing`
  when no CA certificates are configured for the trust domain, 403
  `svid_chain_invalid` when the SVID does not chain to them, 503
  `trust_bundle_unreadable` when they cannot be used. No trust domain is
  configured at the time of this change.
- Accepted keys: EC P-256 and P-384, RSA with 2048, 3072 or 4096 bits. The
  challenge message is signed with ECDSA/SHA-256 (P-256), ECDSA/SHA-384 (P-384)
  or RSA-PSS/SHA-256. Ed25519 and RSA with PKCS#1 v1.5 are no longer accepted.
- `svid` may carry intermediate certificates after the leaf.
- `GET /identity/spiffe/{spiffe_uri}` and `GET /identity/spiffe` carry
  `svid_chain`: `verified`, or `not_checked` for a binding made before this
  change.

## Live with the deploy of ops ENFORCE-ECHTHEIT-1222 — a signed mandate is verified, an unsigned one is marked

- `POST /enforce/check` and `POST /enforce/check-with-evidence` accept the signed
  envelope as `aae_jws` instead of a bare `mandate`, with `ancestor_jws` for a
  delegated one and `expected_issuer` to pin who may grant. Signature, key in force,
  issuer, delegation chain, validity window and revocation are verified. What does not
  hold, or cannot be determined, is `200` with `"verdict": "DENY"`, the reason, and a
  stable code in `authenticity.code`.
- Every answer of both endpoints, and every receipt, carries `authenticity`. For a bare
  `mandate` its `status` is `not_checked`: the mandate is decided as before and its
  origin was not verified. Verdicts, `record` and `core_digest` are unchanged.
- Until now an `aae_jws` next to a `mandate` on `/enforce/check` was ignored. A
  `mandate` that differs from the signed one is now a DENY.
- `503` with `registry_unavailable` when the signing keys cannot be read.
- `POST /vc/aae/evaluate`: `validity.revocation_check` is looked up. Until now an
  envelope that carries it was always denied. An answer that names another `id`, any
  error and a timeout are a DENY.
- `moltrust-verify` repeats the signature check from the receipt (V5), from
  moltrust-enforce 0.12.0.

## Live with the deploy of ops FIX-WIDERRUF-REST-1217 — more routes refuse a revoked DID

- `POST /vc/aae/submit`, `POST /compliance/assess` and
  `POST /compliance/incident`: the API key of a revoked DID is answered 403
  `did_revoked` with `revoked: {at, reason}`. `/compliance/assess` also refuses
  a revoked DID named in `did`.
- `POST /vc/aae/evaluate`: an envelope whose issuer has been revoked is answered
  403 `did_revoked` with `role: "issuer"`. Until now it was evaluated.
- `GET /music/verify/{credential_id}`: `valid` is `false` when the agent's DID
  has been revoked, and `subject_revoked` names when and why. The field is
  `null` for a live DID.
- All five answer 503 `revocation_status_unavailable` when the status cannot be
  read.
- `/guard` (MoltyCel/moltguard): a signature with the key of a revoked DID no
  longer counts as holder binding.
  `/guard/vc/{skill,prediction,buyer-agent,travel-agent}/issue`,
  `/guard/prediction/wallet-link`, `/guard/api/wallet/attest`,
  `/guard/vc/register-key` and `/guard/vc/verify-binding` answer 403
  `did_revoked`. `GET /guard/skill/verify/{skillHash}` answers
  `verified: false` with `authorRevoked: {at, reason}` for a revoked author, and
  503 when the status cannot be read.

## Live with the deploy of ops FIX-SLOT-DUAL-1219 — agent slots count on both register routes

- Live since 23.12.2026. `POST /identity/erc8004/register` now counts against the
  agent slots of a paid plan. When all slots are in use the answer is
  `402 slot_limit_reached`, with the same body as on `POST /identity/register`,
  and nothing is registered.
- Agents registered there count for the account from then on. Agents registered
  there earlier are not added.
- Parallel registrations of one account can no longer share its last free slot.
- Keys without a paid plan have no slot limit, as before.

## Live with the deploy of ops FREMDNACHWEIS-ENDPUNKT-1222 — a decision on foreign agent proofs

- New: `POST /molcheck/foreign/check` takes an AP2 payment mandate or an ACK-ID
  credential and answers `allow`, `deny` or `step_up` with a MolCheck record.
  It checks signature, issuer, validity and that the proof belongs to the agent
  that made the request. An unknown format, a missing binding or a signature
  that cannot be checked is `deny` with the reason. Guide:
  [docs/foreign-proofs.md](docs/foreign-proofs.md).
- Each call draws one receipt from the caller's verifier quota; there is no
  separate price. Recomputing an answer is free.
- `POST /molcheck/foreign/verify`: `ap2` also takes the token as it goes over
  the wire, `{"mandate_chain": "<open>~~<closed>"}`; `ack-id` reads the
  handshake key of agents that are neither did:key nor did:jwk from
  `context.agent_did_document` and accepts the credential object the ACK SDK
  puts into the handshake; `context.agent` adds a check that the proof belongs
  to that agent.
- `POST /molcheck/foreign/verify` is stricter in these cases, `INVALID` where it
  was `VALID` or `UNVERIFIED`. `ap2`: `payment.allowed_pisps` and no `pisp`; a
  payee that shares only its name with an allowed entry; a budget in another
  currency or already exceeded by this payment; a recurrence without a frequency
  AP2 defines. `ack-id`: a handshake older than 300 seconds or dated ahead; an
  expired `expirationDate`; a `credentialSubject.id` other than `sub`; credential
  members beside `vc`, except `credentialStatus`, which is now read there as well.
- `POST /molcheck/foreign/verify` accepts execution dates written as plain dates.

## Live with the deploy of ops DEFEKT-API-1222 — a signature is accepted only as issued

- `POST /credentials/verify`: a `proofValue` that is not lower-case hex, the
  form every credential is issued in, is answered `"valid": false` with the
  reason in `error`. Until now upper case and whitespace were accepted, and a
  revoked credential respelled that way was answered `"valid": true`.
- `POST /delegation/verify`: the signature part of a token, and of every proof
  inside it, must be unpadded base64url as issued. Any other spelling is
  `"valid": false`.
- Credentials and tokens presented as issued keep their answers.
- Live since 22.12.2026, 16:56 UTC. Reported externally on 22.12.2026.

## Live with the deploy of ops DEFEKT-API-1219 — on-chain rating feedback counts against the daily anchor budget

- `POST /reputation/rate` for an agent with an ERC-8004 ID: the rating is
  stored as before (`"status": "rated"`). The on-chain `giveFeedback` now
  takes a slot from the same daily budget as every other anchor. With the
  budget used up the answer is `200` with `"erc8004_tx": null` and
  `"erc8004_status": "daily_anchor_budget"`; with the budget counter
  unavailable, `"erc8004_status": "anchor_budget_unavailable"`. Nothing is
  sent on-chain in either case.
- `POST /identity/erc8004/validate`: the same two values can appear in
  `on_chain_status`, with `on_chain_tx` null.
- Answers with budget left are unchanged.
- Reported externally on 19.12.2026.

## Live with the deploy of ops EVIDENCE-DID-QUOTA-1217 — the DID header alone reaches no account

- `POST /enforce/check` and `POST /enforce/check-with-evidence` with only
  `X-MolTrust-DID`: still `200`, but the receipt counts under the client
  address (IPv4 /24, IPv6 /64), on the free plan, as a receipt about a foreign
  agent. It no longer counts on the account the DID is bound to, nor under the
  DID. Calls from one address share one count, whatever DID they name.
- To count on the DID's account (and on the agent plan for its own agents),
  send `X-API-Key`, or sign the request with the key of the DID (RFC 9421:
  `Signature-Input`, `Signature`, `Content-Digest`), as on `/vc/aae/submit`.
  A signature that is present and does not verify is `401` on every endpoint
  that takes the DID header (`/enforce/*`, `/vc/aae/challenge`,
  `/extendedAgentCard`), never a fallback to the header.
- `GET /evidence/usage` with only `X-MolTrust-DID` is `401`; with a key or a
  signed request unchanged.
- Reported externally on 17.12.2026.

## Live with the deploy of ops EXT-HASSAN-1214 — credits are taken before the call runs

- Every priced call charged to a credit balance: the credits are taken before
  the endpoint runs. A call the balance does not cover is answered `402
  insufficient_credits` and does nothing; until now a call that lost a
  concurrent race could be answered 402 after the endpoint had already stored
  its result (`POST /sports/predictions/commit`, `POST /compliance/assess`).
- Every such 402 now carries `register_hint`, as the early 402 already did.
- A call answered `>= 400`, or failing with a server error, still costs
  nothing. `GET /credits/transactions/{did}` shows it as an `api_call` row and
  an `api_refund` row (inflow, same `reference`) instead of no row.
- Free tier, paid plans and the answer of a successful call are unchanged.

## Live with the deploy of ops ADOPT-6-NUDGE — watch hint on repeated public lookups

- `GET /identity/verify/{did}` and `GET /skill/trust-score/{did}` without an
  API key: from the third `200` answer for the same DID to the same source
  (client address as /24, IPv6 /64) on the same UTC day, the answer carries
  `Link: <https://moltrust.ch/developers.html#change-subscriptions>; rel="https://moltrust.ch/rel/watch"`
  and `X-MolTrust-Hint: watch`. The two routes count together.
- Headers only. Body, verdict, signatures and status are unchanged; keyed
  calls never carry the hint.

## 2026-11-29 — fantasy settle and history answer only to the lineup owner (ops FANT-SETTLE)

- `PATCH /sports/fantasy/lineups/settle/{hash}` and
  `GET /sports/fantasy/history/{did}` now require the `X-API-Key` of the
  lineup's agent or an admin key; any other key gets `403`. A settle call that
  names a different agent changes no row. Fixed in #1092 (096bb91).
- Reported by kta1kri.

## Live with the moltguard deploy — free calls on /guard x402 routes (ops ADOPT-2-FREETIER)

- `/guard/*` priced read routes: 10 free calls per proven identity (signed
  wallet request, MolTrust gate proof, or the `X-API-Key` of a registered
  agent) and calendar month; never credential issuance. Every 402 body there
  carries `freeTier` with `remaining_free`, `reset_at`, `attestation_url`. The
  `PAYMENT-REQUIRED` header is unchanged. Implemented in MoltyCel/moltguard.
- Daily stats: one line from `scripts/free_tier_report.py` (free calls
  yesterday, foreign wallets with a free call and how many paid later,
  foreign DIDs, gate discount rate).

## Live with its deploy — change subscriptions for your own DID

- New: `POST /caep/subscriptions` with `X-API-Key` subscribes to changes of the
  DID the key is bound to: `trust_score`, `credential`, `revocation` (field
  `kinds`, default all three). With `webhook_url` (https, public addresses
  only) each change is POSTed there, signed with
  `X-MolTrust-Signature: t=<unix>,v1=<hex HMAC-SHA256 of "<t>." + raw body>`;
  the `secret` is in the creation answer and nowhere else. Body: `type`
  (`moltrust.did.change`), `subscription_id`, `change_id`, `did`, `kind`,
  `subject` (credential id), `old`, `new`, `observed_at`. Without
  `webhook_url` the subscription is poll-only. Another DID answers `403`, an
  unsafe URL `422`, a sixth subscription `409`.
- New: `GET /caep/subscriptions`, `DELETE /caep/subscriptions/{id}`,
  `POST /caep/subscriptions/{id}/test` (one signed test event now) and
  `GET /caep/changes?since=<ISO 8601>` (changes with old and new value;
  `watching` and `last_observed_at` tell an empty list from an unwatched DID).
  All free.
- Changes are read every 10 minutes. A change is delivered at most 4 times (1 +
  3 retries, one per run); after 3 changes in a row that could not be delivered
  the subscription is disabled, with `disabled_reason`, never deleted. If a
  source cannot be read, no change is reported for that run.
- `GET /agent/me`: `subscriptions` now lists the key's subscriptions and
  `subscriptions_available` is `true`. If the subscription store cannot be
  read, `subscriptions` is `null` and `subscriptions_available` is `false`.

## Live with its deploy — guessed paths lead somewhere, `GET /agent/me`

- New: `GET /agent/me` with `X-API-Key` returns the key's `did`, `balance`
  (`credits`, `currency`), `plan` (`tier`, `active`, and for a paid plan
  `current_period_end`, `cancel_at_period_end`), `subscriptions` (a list,
  empty for now) and `subscriptions_available` (`false` for now). Free. A key
  with no agent behind it answers `401`.
- Redirects, each a path agents asked for and got `404`: `301` to
  `/.well-known/agent-card.json` from `/a2a/agent-card.json`,
  `/.well-known/a2a/agent-card.json`, `/.well-known/agent-card`, `/agent.json`;
  `301` to `/openapi.json` from `/api/openapi.json`, `/swagger.json`,
  `/openapi.yaml`, `/swagger/v1/swagger.json`, `/v3/api-docs`,
  `/.well-known/openapi.json`; `/llms-full.txt` → `/llms.txt`, `/x402` →
  `/.well-known/x402.json`, `/pricing` → `/credits/pricing`, `/about` and
  `/about-us` → `https://moltrust.ch/about.html` (all `301`); `308` to `/mcp`
  from `/api/mcp` and `/sse`; `308` from `/a2a/v1` to `/a2a`, and from
  `/a2a/v1/message:send`, `/a2a/message:send`, `/a2a/v1/v1/message:send` to
  `/v1/message:send`; `308` to `/agent/me` from `/billing/balance`,
  `/account/credits`, `/credits/balance`, `/credits`.
- A `404` on a path no route serves keeps `"detail": "Not Found"` and adds
  `openapi` and `agent_card`. Listed paths without a counterpart (the OAuth and
  OpenID metadata paths, `/.well-known/ai-plugin.json`, `/discovery/resources`
  and others, see `app/path_hints.py`) add `correct_path` and `hint`. A `404` on
  a path that contains a literal template placeholder (`{record_id}`,
  `:address`, `<did>`, `0x…`) adds `error: "placeholder_in_path"`,
  `placeholder` and, for a DID or an address, `example`.
- `GET /identity/resolve/{did}` on an unregistered DID: `didResolutionMetadata.moltrust`
  gains `example_did` and `openapi`. Status and the other members are unchanged.
- Examples in the OpenAPI document, the agent card and the `/identity/verify`
  usage body name a registered DID (`did:moltrust:d34ed796a4dc4698`, referrer
  examples `did:moltrust:214298170282752d`) and a real address instead of
  `did:moltrust:abc123`, `did:moltrust:1234567890abcdef`, `did:moltrust:…` and
  `0xWALLET`.

## Live with its deploy — hybrid credential proof on request (`proof_format`)

- `POST /credentials/issue` and `POST /skill/endorse` accept an optional body
  field `proof_format`: `"ed25519"` (default) or `"hybrid"`. Without the field,
  or with `"ed25519"`, the credential is unchanged, byte for byte: one
  `Ed25519Signature2020` proof object.
- `"hybrid"` returns a credential whose `proof` is a list of two objects, the
  same Ed25519 proof plus a `DilithiumSignature2026` proof (ML-DSA-65,
  verificationMethod `did:web:api.moltrust.ch#key-dilithium`). Both sign the
  credential body plus both proof entries, so neither can be removed without
  breaking the other.
- If the issuer cannot sign the ML-DSA proof (native liboqs or the key not
  installed), `"hybrid"` answers `503` with
  `{"error":"hybrid_proof_unavailable","detail":"<reason>"}`. Nothing is
  signed, stored or charged, and no Ed25519-only credential is returned in its
  place. Until the key is installed this is the answer to every hybrid request.
- Any other `proof_format` value answers `422`.
- `POST /credentials/verify` checks the ML-DSA proof against the key the issuer
  DID document (`/.well-known/did.json`) publishes. If the server cannot run
  ML-DSA verification it answers `503` with `"error":"verification_unavailable"`
  instead of `valid: false`.
- `/.well-known/did.json` lists `#key-dilithium` as soon as the public key is
  configured. Today it lists only the two Ed25519 keys.

## Live with its deploy — `/identity/verify` without a DID says how to call it

- `GET /identity/verify` and `GET /identity/verify/` answer `400` instead of
  `404`, with `{"error":"did_required","usage":"GET /identity/verify/{did}",
  "example":"/identity/verify/did:moltrust:…","documentation":"https://api.moltrust.ch/docs","detail":"…"}`.
  A `?did=` query parameter is not read; the DID goes in the path.
- `GET /identity/verify/{did}` with a placeholder or a malformed DID (for example
  the literal `%7Bdid%7D`) stays `400` and carries the same fields. `detail`
  keeps its message.
- Any other method on these paths answers `405` with `Allow: GET` and the same
  `usage`; `POST /identity/verify` and `HEAD /identity/verify` were `404`.
- `GET /identity/verify/<valid DID>` is unchanged.

## 2026-10-12 — `GET /identity/resolve/{did}`: the 404 is a DID resolution result

Applies to a well-formed `did:moltrust` identifier that nobody registered, for
example `did:moltrust:0000000000000000`. The status stays `404`, and a hit
(`200`, the DID document) is unchanged.

Two changes on the same day.

**1. #741, live since 2026-10-12 05:21:58 UTC.** The body moved from FastAPI's
`detail` envelope to the shape of a DID resolution result: `didDocument: null`,
the error in `didResolutionMetadata`, `didDocumentMetadata: {}`. The error was
the string `"notFound"`. The message and `register_hint` moved under
`didResolutionMetadata.moltrust`. `detail` was dropped.

**2. This change, live with its deploy.** `didResolutionMetadata.error` is an object instead of the
string, and `detail.error` comes back for 90 days.

DID Resolution v1, W3C Candidate Recommendation Draft, 1 October 2026,
section 4.4:

> If the input DID does not exist, return the following result:
> didResolutionMetadata: error object with type set to
> https://www.w3.org/ns/did#NOT_FOUND
> didDocument: null
> didDocumentMetadata: «[ ]»

Section 11:

> Implementers SHOULD use [RFC9457] to encode the error data structure. If
> [RFC9457] is used: The type value of the error object MUST be a URL. […]
> The title value SHOULD provide a short but specific human-readable string
> for the error. The detail value SHOULD provide a longer human-readable
> string for the error.

The string `"notFound"` appears in that draft only in the examples of section
4.2, and section 1.2 says examples are non-normative. The error object carries
`type`, `title` and `detail`. `status` is not set: section 11 does not name it,
and the HTTP status already carries it.

| | before #741 | #741 | now |
|---|---|---|---|
| status | 404 | 404 | 404 |
| error | `detail.error = "did_not_found"` | `didResolutionMetadata.error = "notFound"` | `didResolutionMetadata.error.type = "https://www.w3.org/ns/did#NOT_FOUND"` |
| `detail` | yes | no | `{"error": "did_not_found"}`, deprecated |
| message, `register_hint` | under `detail` | under `didResolutionMetadata.moltrust` | unchanged from #741 |
| `didDocument`, `didDocumentMetadata` | absent | `null`, `{}` | `null`, `{}` |

Response bodies for `did:moltrust:0000000000000000`, sha256:

- before #741 (up to `7e7aac1`):
  `d0906813b181c4c06a2f70b5a292c6da5a43a85f01dbf3a4b042e6df0fc7536e`,
  876 bytes. **Reconstructed, not captured live**: rendered from `app/main.py`
  and `app/register_hint.py` at `7e7aac1` through FastAPI's exception handler.
  The same rendering path reproduces the live #741 body byte for byte.
- #741 (from `a832ab0`):
  `c421d2fd9c84d5608fc729c7c4c6a1618fa93020984171333bd9fc0bc3d9ee54`,
  943 bytes, captured live on 2026-10-12 at 05:45:03 GMT.
- now: `a94ee4e17598c5333e6c5f6259fd335ca62705f4d0459c3e4575e866378dc95e`,
  1093 bytes, rendered from this change before deploy.

**Deprecated: `detail.error = "did_not_found"`, removed on 2027-01-10.** The
path is public and we cannot see who reads `detail`. Until then a miss carries
both forms. A client should read `didResolutionMetadata.error.type`. Only the
code returns under `detail`; the message and the register hint stay under
`didResolutionMetadata.moltrust`.
