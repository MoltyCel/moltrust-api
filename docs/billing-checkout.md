# Self-service checkout with a 28-day trial

ops CHECKOUT-API-1216, decision of 2026-12-16 (variant A). Code: `app/subscriptions.py`, hooks in `app/billing.py`. Tests: `tests/test_subscriptions_checkout.py`. Test-mode run: `STRIPE_SECRET_KEY_TEST=sk_test_… scripts/stripe_testmode_proof.sh` (fires Stripe CLI events if the CLI is installed, then `scripts/stripe_testmode_proof.py`).

## Plans

| `tier` | Stripe line items | Trial | Card |
|---|---|---|---|
| `base` | `STRIPE_PRICE_BASE_MONTHLY` × 1 | 28 days | only after the trial |
| `scale` | `STRIPE_PRICE_SCALE_MONTHLY` × 1 | 28 days | only after the trial |
| `verifier_pro` | `STRIPE_PRICE_VERIFIER_PRO_MONTHLY` × 1, `STRIPE_PRICE_RECEIPT_OVERAGE` (metered) | 28 days | only after the trial |
| `verifier_usage` | `STRIPE_PRICE_RECEIPT_OVERAGE` (metered) | none | at checkout |

With a trial the session carries `mode=subscription`, `payment_method_collection=if_required`, `subscription_data.trial_period_days=28` and `subscription_data.trial_settings.end_behavior.missing_payment_method=pause` (Stripe: docs.stripe.com/billing/subscriptions/trials/free-trials, "Checkout" under "pause"). Without one, `payment_method_collection=always`.

`ads_pro` and `slot` keep their own path in `app/billing.py`.

## Key, account and Stripe customer (every tier)

Every tier needs `X-API-Key` (401 without, 403 for an unknown key), before Stripe is called. The subscription belongs to the key's account; a `payer_ref` in the body that is not that account is refused with 403, so leave it out. The Stripe customer is the one bound to the account, or a new one created and bound at checkout. It is never looked up by mail address.

`accounts.bind_stripe_customer` writes a binding only into an account that has none. It never overwrites one, and refuses a customer that is bound to another account. A subscription whose customer the webhook cannot bind to the account in its metadata is booked without an account and grants no plan. Origin: ops BILLING-SLOT-1216 (16.12.2026). Guard: invariant `c-billing-refuses-anonymous` (positive list of checkout tiers, probed daily without a key), tests `tests/test_billing_checkout_tiers.py`, `tests/test_billing_customer_binding.py`, `tests/test_billing_trial_concurrency.py`.

## Buying, for a person or an agent

```
POST https://api.moltrust.ch/billing/checkout
X-API-Key: mt_...
{"tier": "verifier_pro"}
```

1. First call for a trial plan: HTTP 202 `email_confirmation_required`, and a link goes to the account's mail address (or to `email` in the body if the account has none). A second call within 10 minutes sends no second mail. One network (IPv4 /24, IPv6 /64) gets five links a day to one mail address, over all accounts; the sixth call answers 429.
2. The link opens `GET /billing/confirm-email?token=…`, a page with one button. The button sends a `POST` to the same address, and only that confirms the address for this account. An agent without a browser sends the `POST` itself, without a body or an API key: `curl -X POST "<link from the mail>"`, answer `{"confirmed": true, "next": "…"}`. The link is valid for 48 hours.
3. The same call again: HTTP 200 with `checkout_url`, `trial_days` (28 or 0) and `card_required`.

HTTP 409 if the account already holds this plan (active, in trial or paused); 503 `checkout_not_configured` if a variable below is missing, before anything is written or sent.

## What an address on an account is worth

`POST /auth/signup` stores the address and does not check it. It refuses nobody because of an address, and every call issues a new key with an account of its own. An address counts as confirmed only for the account whose link was confirmed (`subscriptions.is_confirmed`). Opening the link is not enough: some mail servers open every link of a mail to check it, and that would confirm an address for a stranger who named it (ops FIX-MAILLINK-KLICK-1225, invariant `c-get-routes-read-only`, tests `tests/test_confirm_link_needs_a_click.py`).

- The notice at 80 % of the receipt quota goes to a confirmed address. An unconfirmed one gets the confirmation link in its place, once per account and month, and the notice with the next counted receipt after the confirmation.
- Accounts from before 25.12.2026 follow the same rule. Their keys, credits and plans stay as they are; an address already confirmed for a trial stays confirmed.

Guard: invariant `c-unconfirmed-mail-has-no-effect`, tests `tests/test_signup_foreign_mail.py` (ops FIX-SIGNUP-MAIL-1224).

## One trial per address and per domain

The trial is reserved under the normalized address (lowercase, no `+tag`, gmail dots removed) and under the mail domain. Domains in `config/public_mail_domains.txt` only count the address. A reservation moves to a newer link of the same account (the older session is expired at Stripe), is released on `checkout.session.expired`, and is kept for good on `checkout.session.completed`. An account that had its trial gets none again, under any address.

Two requests at the same moment get one trial: `reserve_trial` reports success only for rows it wrote itself (or its own pending reservation) and rolls back partial ones, and `bind_trial_session` locks the account's rows before it reads the previous session (ops BILLING-SLOT-1216).

## Webhook

| Event | Effect |
|---|---|
| `customer.subscription.created` / `updated` / `resumed` | row in `billing_subscriptions`, `status` = Stripe status; active unless paused, canceled, unpaid or incomplete_expired |
| `customer.subscription.paused` / `deleted` | inactive: the account falls back to the free plan |
| `customer.subscription.trial_will_end` | one mail with `STRIPE_PORTAL_LOGIN_URL`; 503 to Stripe (retry) if it cannot be sent |
| `checkout.session.completed` / `expired` | trial reservation kept / released |

Signature check as before (`STRIPE_WEBHOOK_SECRET`, `stripe.Webhook.construct_event`). Invariants `c-stripe-webhook-events` (endpoint subscribed to every event above) and `c-paused-subscription-not-active`.

## Usage to Stripe

`python -m scripts.stripe_meter_sync [--month YYYY-MM]`:

- unreported rows of `evidence_overage_events` (BELEG-ZAEHLUNG-1216) → one meter event per account and run on `STRIPE_METER_EVENT_RECEIPTS`, `value` = number of receipts, `identifier` = hash of the rows (Stripe deduplicates retries for at least 24 h); rows are marked reported only after Stripe accepted the event. Accounts without a Stripe customer are counted as `no_customer` and left unreported.
- number of agents (`agent_payer`) of each account with an active Base or Scale subscription, minus the included 2 or 75 → quantity of `STRIPE_PRICE_BASE_EXTRA_AGENT` / `STRIPE_PRICE_SCALE_OVERAGE_SLOT`, `proration_behavior=none` (the next invoice carries the new count).

## Configuration

Only from the environment (`~/.moltrust_secrets` on the server); test and live mode have different ids. No product, price or meter id in the code. `STRIPE_PRICE_BASE_MONTHLY` and `STRIPE_PRICE_SCALE_OVERAGE_SLOT` already exist on the server and point at the live v2 prices (`mt_v2_base_monthly`, `mt_v2_scale_overage_slot`, read 2026-12-16). `STRIPE_PRICE_SCALE` and `STRIPE_PRICE_PROFESSIONAL` hold archived CHF prices and are not read.

| Variable | Value |
|---|---|
| `STRIPE_PRICE_BASE_MONTHLY` | Base, USD 19 / month |
| `STRIPE_PRICE_SCALE_MONTHLY` | Scale, USD 299 / month |
| `STRIPE_PRICE_VERIFIER_PRO_MONTHLY` | Verifier Pro, USD 399 / month |
| `STRIPE_PRICE_RECEIPT_OVERAGE` | metered on the receipts meter, USD 1 per 10,000 (`unit_amount_decimal` 0.01 cent) |
| `STRIPE_PRICE_BASE_EXTRA_AGENT` | USD 6 per agent above 2 |
| `STRIPE_PRICE_SCALE_OVERAGE_SLOT` | USD 3.50 per agent above 75 |
| `STRIPE_METER_EVENT_RECEIPTS` | `event_name` of the meter |
| `STRIPE_PORTAL_LOGIN_URL` | login link of the customer portal configuration |

`scripts/stripe_testmode_proof.py` builds the same catalogue in test mode and shows the shape (meter with `customer_mapping.event_payload_key=stripe_customer_id`, `value_settings.event_payload_key=value`, sum aggregation).
