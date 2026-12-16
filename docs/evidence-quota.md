# Evidence quota

Receipts from `POST /enforce/check` and `POST /enforce/check-with-evidence` are counted per account and calendar month (UTC). Code: `app/evidence_quota.py`, routes `app/evidence_routes.py`, tests `tests/test_evidence_quota.py`, invariants `c-evidence-quota-counts-once` and `c-evidence-quota-rules`.

## Plans

| Plan | Receipts per month | Past the limit |
|---|---|---|
| free | 10,000 | HTTP 402 with the link to Evidence 100k |
| evidence_100k | 100,000 | goes on, each receipt is an overage event (USD 1 per 10,000) |
| evidence_1m | 1,000,000 | goes on, each receipt is an overage event (USD 1 per 10,000) |

At 80 % the account's mail address gets one mail per month with the link to the next plan. If sending fails, the next counted call tries again.

## What counts

- One operation is the pair (mandate, transaction). It counts once per account and month, whatever the verdict, and whichever of the two endpoints answered it.
- If the mandate's `principal.did` is the caller's DID or an agent of the caller's account, the operation counts on the agent plan and never hits the evidence limit. Everything else counts on the evidence quota.
- `POST /enforce/ratify`, `GET /enforce/trust-list` and offline verification with `moltrust-verify` never count.
- Mandates with `"profile": "ads"` are counted by the Ads plan (`app/ads_plan.py`).

The account is the `payer_ref` of the API key. A key without an account counts under its fingerprint; a request with only `X-MolTrust-DID` counts under the account of that DID, otherwise under the DID.

## Headers on every counted answer

```
X-MolTrust-Receipt-Kind: evidence
X-MolTrust-Evidence-Used: 8000
X-MolTrust-Evidence-Limit: 10000
X-MolTrust-Evidence-Plan: free
X-MolTrust-Evidence-Upgrade: https://moltrust.ch/pricing?plan=evidence_100k#evidence   (from 80 %)
X-MolTrust-Evidence-Overage: 1                                                          (paid plans, past 100 %)
```

## Example: free quota used up

`POST /enforce/check`, HTTP 402 (held word for word by `test_example_402_body`):

```json
{
  "error": "evidence_quota_exhausted",
  "message": "The free plan includes 10000 receipts per calendar month (UTC); 2027-01 is used up. Receipts about your own agents stay on the agent plan; recomputing a receipt is always free. The next plan: https://moltrust.ch/pricing?plan=evidence_100k#evidence",
  "plan": "free",
  "month": "2027-01",
  "used": 10000,
  "limit": 10000,
  "upgrade": "https://moltrust.ch/pricing?plan=evidence_100k#evidence",
  "next_plan": "evidence_100k",
  "checkout": {"endpoint": "POST https://api.moltrust.ch/billing/checkout",
               "body": {"tier": "evidence_100k"}, "auth": "X-API-Key"},
  "usage": "GET https://api.moltrust.ch/evidence/usage"
}
```

## Count of an account

`GET /evidence/usage?month=YYYY-MM` with `X-API-Key` (or `X-MolTrust-DID`):

```json
{
  "account": "pyr_…",
  "month": "2027-01",
  "plan": "free",
  "evidence": {"used": 8000, "limit": 10000, "remaining": 2000, "percent": 80.0,
               "overage": 0, "overage_events_unreported": 0, "warned_80": true},
  "agent_plan": {"operations": 412},
  "upgrade": "https://moltrust.ch/pricing?plan=evidence_100k#evidence",
  "rules": "One operation (mandate + transaction) counts once per month, whatever the verdict. Own agents count on the agent plan, other agents on the evidence quota. Ratifying or recomputing a receipt never counts."
}
```

For the Stripe meter hand-off, `GET /admin/evidence/meter?month=YYYY-MM` (`x-admin-key`) lists every account with `used`, `overage`, `overage_events_unreported` and `stripe_customer_id`. Unreported events are the rows of `evidence_overage_events` with `reported_at IS NULL`.

## x402 routes on a plan key

`POST /evidence/charge` with `X-API-Key` and `{"route": "POST /guard/api/molcheck/check", "op": "<sha256 hex of the request>"}` draws one call from the account's evidence quota. 200 covered, 402 free quota used up, 403 the key has no account and the route charges per call via x402 as before.
