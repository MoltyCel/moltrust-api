#!/usr/bin/env python3
"""Hand usage to Stripe (ops CHECKOUT-API-1216).

0. Verifier Pro subscriptions that left their trial get the metered overage
   item (Stripe refuses it while the subscription would pause at trial end).
1. Receipts over the verifier quota (rows of evidence_overage_events from
   BELEG-ZAEHLUNG-1216 with reported_at NULL) go to the Stripe meter named in
   STRIPE_METER_EVENT_RECEIPTS, one meter event per account and run.
2. The number of agents of every account with an active Base or Scale
   subscription becomes the quantity of the plan's extra-agent item
   (agents above the included 2 or 75).

Prints one result line with counts, or the reason it did nothing. Exit 1 on a
Stripe or database error; rows are only marked reported after Stripe accepted
them. Reads STRIPE_SECRET_KEY and the catalogue from the environment and prints
no key material.

  stripe_meter_sync.py [--month YYYY-MM] [--skip-agents]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys


async def run(month, skip_agents) -> int:
    import asyncpg
    import stripe

    from app import subscriptions as subs

    key = os.environ.get("STRIPE_SECRET_KEY", "")
    if not key:
        print("stripe_meter_sync: not run, STRIPE_SECRET_KEY not set")
        return 1
    stripe.api_key = key
    cfg = subs.CatalogConfig.from_env()
    conn = await asyncpg.connect(host=os.getenv("DB_HOST", "localhost"),
                                 database=os.getenv("DB_NAME", "moltstack"),
                                 user=os.getenv("DB_USER", "moltstack"),
                                 password=os.getenv("MOLTSTACK_DB_PW") or None)
    try:
        try:
            pro_items = await subs.sync_overage_items(conn, cfg)
            overage = await subs.report_overage(conn, cfg, month)
            agents = [] if skip_agents else await subs.sync_all_agent_quantities(conn, cfg)
        except subs.NotConfigured as e:
            print(f"stripe_meter_sync: not run, {e} not set")
            return 1
        except stripe.StripeError as e:
            print(f"stripe_meter_sync: stripe error {type(e).__name__}")
            return 1
    finally:
        await conn.close()
    changed = sum(1 for a in agents if a and a["action"] != "unchanged")
    print(f"stripe_meter_sync: ok meter_events={overage['events']} receipts={overage['receipts']} "
          f"no_customer={overage['no_customer']} already_at_stripe={overage['already_at_stripe']} "
          f"agent_subscriptions={len(agents)} "
          f"agent_items_changed={changed} "
          f"pro_overage_items_added={sum(1 for p in pro_items if p['action'] == 'added')}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--month")
    ap.add_argument("--skip-agents", action="store_true")
    a = ap.parse_args()
    return asyncio.run(run(a.month, a.skip_agents))


if __name__ == "__main__":
    sys.exit(main())
