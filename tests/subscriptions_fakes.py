"""In-memory stand-in for the tables app/subscriptions.py and the billing webhook touch
(ops CHECKOUT-API-1216). Answers the exact statements those modules send and
returns None / [] / "OK" for anything else (the app's middlewares run their own)."""
from __future__ import annotations

import datetime as _dt
from contextlib import asynccontextmanager


class SubsDB:
    def __init__(self):
        self.api_keys: dict = {}        # key -> {"payer_ref", "email"}
        self.accounts: dict = {}        # payer_ref -> {"stripe_customer_id", "email"}
        self.subs: dict = {}            # sid -> row
        self.confirmations: dict = {}   # (payer_ref, email_norm) -> row
        self.claims: list = []          # dict rows
        self.reminders: set = set()
        self.overage: list = []         # {"id", "account_ref", "month_key", "reported_at"}
        self.agents: dict = {}          # payer_ref -> count
        self.payments: set = set()

    def add_key(self, key, payer_ref=None, email="buyer@acme-robotics.example", customer=None):
        self.api_keys[key] = {"payer_ref": payer_ref, "email": email}
        if payer_ref:
            self.accounts.setdefault(payer_ref, {"stripe_customer_id": customer, "email": email})

    def key_row(self, forms):
        """The row for `key = ANY(forms)` (app/api_key_store.py). Rows are seeded
        by the key itself, as they were written before keys were stored as digests."""
        return next((self.api_keys[f] for f in forms if f in self.api_keys), None)

    def held(self, kind, value):
        return [c for c in self.claims if c["kind"] == kind and c["value"] == value
                and c["released_at"] is None]

    def pool(self):
        return _Pool(self)


class _Pool:
    def __init__(self, db):
        self.db = db

    @asynccontextmanager
    async def _cm(self):
        yield _Conn(self.db)

    def acquire(self):
        return self._cm()


class _Conn:
    def __init__(self, db: SubsDB):
        self.db = db

    @asynccontextmanager
    async def _tx(self):
        yield self

    def transaction(self):
        return self._tx()

    async def fetchval(self, sql, *a):
        d = self.db
        if "SELECT payer_ref FROM api_keys WHERE key" in sql:
            return (d.key_row(a[0]) or {}).get("payer_ref")
        if "FROM billing_subscriptions WHERE payer_ref = $1" in sql and "status = 'paused'" in sql:
            for r in d.subs.values():
                if r["payer_ref"] == a[0] and r["tier"] == a[1] and (r["active"] or r.get("status") == "paused"):
                    return r["stripe_subscription_id"]
            return None
        if "FROM billing_email_confirmations WHERE payer_ref = $1 AND email_norm = $2" in sql:
            row = d.confirmations.get((a[0], a[1]))
            if row is None:
                return None
            if "confirmed_at IS NOT NULL" in sql:
                return 1 if row["confirmed_at"] else None
            return row["sent_at"]
        if "UPDATE billing_email_confirmations SET confirmed_at" in sql:
            row = d.confirmations[(a[0], a[1])]
            if row["confirmed_at"]:
                return None
            row["confirmed_at"] = a[2]
            return 1
        if "FROM billing_trial_claims WHERE payer_ref = $1" in sql and "LIKE 'used:%'" in sql \
                and "SELECT 1" in sql:
            return 1 if any(c["payer_ref"] == a[0] and c["released_at"] is None
                            and (c["session_id"] or "").startswith("used:") for c in d.claims) else None
        if "SELECT session_id FROM billing_trial_claims WHERE payer_ref" in sql:
            for c in d.claims:
                if c["payer_ref"] == a[0] and c["released_at"] is None and c["session_id"] \
                        and not c["session_id"].startswith("used:"):
                    return c["session_id"]
            return None
        if "SELECT email FROM accounts WHERE payer_ref" in sql:
            return (d.accounts.get(a[0]) or {}).get("email")
        if "INSERT INTO billing_trial_reminders" in sql:
            if a[0] in d.reminders:
                return None
            d.reminders.add(a[0])
            return a[0]
        if "SELECT count(*) FROM agent_payer" in sql:
            return d.agents.get(a[0], 0)
        if "INSERT INTO billing_trial_claims" in sql and "RETURNING id" in sql:
            if d.held(a[0], a[1]):
                return None
            d.claims.append({"kind": a[0], "value": a[1], "payer_ref": a[2],
                             "session_id": None, "released_at": None})
            return len(d.claims)
        if "SELECT payer_ref FROM accounts WHERE stripe_customer_id = $1 AND payer_ref <> $2" in sql:
            for ref, acc in d.accounts.items():
                if acc.get("stripe_customer_id") == a[0] and ref != a[1]:
                    return ref
            return None
        return None

    async def fetchrow(self, sql, *a):
        d = self.db
        if "FROM api_keys k LEFT JOIN accounts a" in sql:
            k = d.key_row(a[0])
            if k is None:
                return None
            acc = d.accounts.get(k["payer_ref"]) or {}
            return {"payer_ref": k["payer_ref"], "stripe_customer_id": acc.get("stripe_customer_id"),
                    "email": acc.get("email") or k["email"]}
        if "FROM billing_trial_claims" in sql and "WHERE kind = $1 AND value = $2" in sql:
            h = d.held(a[0], a[1])
            return {"payer_ref": h[0]["payer_ref"], "session_id": h[0]["session_id"]} if h else None
        if "FROM billing_email_confirmations" in sql and "WHERE token_hash = $1" in sql:
            for (p, e), row in d.confirmations.items():
                if row["token_hash"] == a[0]:
                    return {"payer_ref": p, "email_norm": e, "sent_at": row["sent_at"],
                            "confirmed_at": row["confirmed_at"]}
            return None
        if "SELECT stripe_subscription_id, tier FROM billing_subscriptions" in sql:
            for r in d.subs.values():
                if r["payer_ref"] == a[0] and r["active"] and r["tier"] in a[1]:
                    return {"stripe_subscription_id": r["stripe_subscription_id"], "tier": r["tier"]}
            return None
        if "INSERT INTO billing_payments" in sql:
            if a[0] in d.payments:
                return None
            d.payments.add(a[0])
            return {"stripe_invoice_id": a[0]}
        if "SELECT stripe_customer_id FROM accounts WHERE payer_ref = $1 FOR UPDATE" in sql:
            acc = d.accounts.get(a[0])
            return None if acc is None else {"stripe_customer_id": acc.get("stripe_customer_id")}
        return None

    async def fetch(self, sql, *a):
        d = self.db
        if "SELECT id, session_id FROM billing_trial_claims WHERE payer_ref" in sql:
            return [{"id": i, "session_id": c["session_id"]} for i, c in enumerate(d.claims)
                    if c["payer_ref"] == a[0] and c["released_at"] is None
                    and not (c["session_id"] or "").startswith("used:")]
        if "FROM evidence_overage_events e LEFT JOIN accounts a" in sql:
            groups: dict = {}
            for e in d.overage:
                if e["reported_at"] is not None:
                    continue
                if a and e["month_key"] != a[0]:
                    continue
                groups.setdefault(e["account_ref"], []).append(e["id"])
            return [{"account_ref": ref,
                     "stripe_customer_id": (d.accounts.get(ref) or {}).get("stripe_customer_id"),
                     "ids": sorted(ids)} for ref, ids in sorted(groups.items())]
        if "SELECT DISTINCT payer_ref FROM billing_subscriptions" in sql:
            refs = sorted({r["payer_ref"] for r in d.subs.values()
                           if r["active"] and r["payer_ref"] and r["tier"] in a[0]})
            return [{"payer_ref": p} for p in refs]
        return []

    async def execute(self, sql, *a):
        d = self.db
        if "INSERT INTO billing_email_confirmations" in sql:
            d.confirmations[(a[0], a[1])] = {"token_hash": a[2], "sent_at": a[3],
                                             "confirmed_at": (d.confirmations.get((a[0], a[1])) or {}).get("confirmed_at")}
        elif "UPDATE billing_email_confirmations SET sent_at = to_timestamp(0)" in sql:
            d.confirmations[(a[0], a[1])]["sent_at"] = _dt.datetime(1970, 1, 1, tzinfo=_dt.timezone.utc)
        elif "INSERT INTO billing_trial_claims" in sql:
            if not d.held(a[0], a[1]):
                d.claims.append({"kind": a[0], "value": a[1], "payer_ref": a[2],
                                 "session_id": None, "released_at": None})
        elif "UPDATE billing_trial_claims SET session_id = $2 WHERE payer_ref = $1" in sql:
            for c in d.claims:
                if c["payer_ref"] == a[0] and c["released_at"] is None \
                        and not (c["session_id"] or "").startswith("used:"):
                    c["session_id"] = a[1]
        elif "UPDATE billing_trial_claims SET released_at" in sql:
            n = 0
            for c in d.claims:
                if c["session_id"] == a[0] and c["released_at"] is None:
                    c["released_at"] = "now"
                    n += 1
            return f"UPDATE {n}"
        elif "UPDATE billing_trial_claims SET session_id = 'used:'" in sql:
            for c in d.claims:
                if c["session_id"] == a[0] and c["released_at"] is None:
                    c["session_id"] = "used:" + a[0]
        elif "DELETE FROM billing_trial_reminders" in sql:
            d.reminders.discard(a[0])
        elif "INSERT INTO billing_subscriptions" in sql:
            (sid, cust, tier, did, payer_ref, active, period_end, cape, ref, qty) = a
            row = d.subs.get(sid, {})
            row.update({"stripe_subscription_id": sid, "stripe_customer_id": cust, "tier": tier,
                        "payer_ref": row.get("payer_ref") or payer_ref, "active": active,
                        "current_period_end": period_end, "cancel_at_period_end": cape, "quantity": qty})
            d.subs[sid] = row
        elif "UPDATE billing_subscriptions SET status" in sql:
            if a[0] in d.subs:
                d.subs[a[0]]["status"] = a[1]
        elif "UPDATE accounts SET stripe_customer_id" in sql:
            acc = d.accounts.get(a[1])
            if acc is not None and (acc.get("stripe_customer_id") is None
                                    or "stripe_customer_id IS NULL" not in sql):
                acc["stripe_customer_id"] = a[0]
        elif "UPDATE accounts SET email" in sql:
            acc = d.accounts.setdefault(a[0], {"stripe_customer_id": None, "email": None})
            if acc.get("email") is None:
                acc["email"] = a[1]
        elif "INSERT INTO accounts" in sql:
            d.accounts.setdefault(a[0], {"stripe_customer_id": None, "email": a[1]})
        elif "UPDATE api_keys SET payer_ref" in sql:
            (d.key_row(a[1]) or d.api_keys.setdefault(a[1][0], {"email": None}))["payer_ref"] = a[0]
        elif "UPDATE evidence_overage_events SET reported_at" in sql:
            for e in d.overage:
                if e["id"] in a[0]:
                    e["reported_at"] = "now"
        return "OK"
