"""In-memory stand-in for the few tables the ads plan and billing paths touch.

No database: the fake answers the exact statements app/ads_plan.py, app/billing.py
and app/accounts.py send, and returns None / [] for anything else (the credit and
request-log middlewares run their own statements and tolerate that).
"""
from __future__ import annotations

from contextlib import asynccontextmanager


class FakeDB:
    def __init__(self):
        self.api_keys: dict = {}      # key -> {"payer_ref", "email"}
        self.accounts: dict = {}      # payer_ref -> {"stripe_customer_id", "email"}
        self.subs: dict = {}          # stripe_subscription_id -> row dict
        self.meter: dict = {}         # (key_fp, month_key) -> verdicts
        self.accounts_seen: dict = {} # (key_fp, month_key) -> set of account_id
        self.payments: set = set()
        self.statements: list = []
        # evidence quota (app/evidence_quota.py)
        self.agent_payer: dict = {}   # did -> payer_ref
        self.ev_ops: dict = {}        # (account_ref, month_key, op_id) -> kind
        self.ev_meter: dict = {}      # (account_ref, month_key, kind) -> {used, overage, warned_80_at}
        self.ev_overage: list = []    # (account_ref, month_key, op_id)
        self.confirmed: set = set()   # account_ref with a confirmed mail address

    # -- helpers for tests
    def add_key(self, key, payer_ref=None, email="buyer@example.com", customer=None,
                owner_did=None, confirmed=True):
        self.api_keys[key] = {"payer_ref": payer_ref, "email": email, "owner_did": owner_did}
        if payer_ref:
            self.accounts.setdefault(payer_ref, {"stripe_customer_id": customer, "email": email})
            if confirmed:
                self.confirmed.add(payer_ref)

    def key_row(self, forms):
        """The row for `key = ANY(forms)` (app/api_key_store.py). Rows are seeded
        by the key itself, as they were written before keys were stored as digests."""
        return next((self.api_keys[f] for f in forms if f in self.api_keys), None)

    def bind_agent(self, did, payer_ref):
        self.agent_payer[did] = payer_ref

    def ev_used(self, account_ref, month_key, kind="evidence"):
        return (self.ev_meter.get((account_ref, month_key, kind)) or {}).get("used", 0)

    def add_sub(self, sub_id, payer_ref, tier="ads_pro", quantity=1, active=True):
        self.subs[sub_id] = {"stripe_subscription_id": sub_id, "payer_ref": payer_ref,
                             "tier": tier, "quantity": quantity, "active": active}

    def pool(self):
        return FakePool(self)


class FakePool:
    def __init__(self, db):
        self.db = db

    @asynccontextmanager
    async def _cm(self):
        yield FakeConn(self.db)

    def acquire(self):
        return self._cm()


class FakeConn:
    def __init__(self, db: FakeDB):
        self.db = db

    @asynccontextmanager
    async def _tx(self):
        yield self

    def transaction(self):
        return self._tx()

    async def fetchval(self, sql, *a):
        d = self.db
        d.statements.append(sql)
        if "SELECT payer_ref FROM api_keys WHERE key" in sql:
            return (d.key_row(a[0]) or {}).get("payer_ref")
        if "COALESCE(SUM(COALESCE(quantity" in sql:
            return sum((r["quantity"] or 1) for r in d.subs.values()
                       if r["payer_ref"] == a[0] and r["active"] and r["tier"] == a[1])
        if "SELECT verdicts FROM ads_verdict_meter" in sql:
            return d.meter.get((a[0], a[1]))
        if "SELECT stripe_subscription_id FROM billing_subscriptions" in sql:
            for r in d.subs.values():
                if r["payer_ref"] == a[0] and r["tier"] == a[1] and r["active"]:
                    return r["stripe_subscription_id"]
            return None
        if "SELECT payer_ref FROM agent_payer WHERE did" in sql:
            return d.agent_payer.get(a[0])
        if "SELECT email FROM accounts WHERE payer_ref" in sql:
            return (d.accounts.get(a[0]) or {}).get("email")
        if "FROM billing_email_confirmations" in sql and "confirmed_at IS NOT NULL" in sql:
            return 1 if a[0] in d.confirmed else None
        if "SELECT kind FROM evidence_ops" in sql:
            return d.ev_ops.get((a[0], a[1], a[2]))
        if "SELECT used FROM evidence_meter" in sql:
            return (d.ev_meter.get((a[0], a[1], a[2])) or {}).get("used")
        if "UPDATE evidence_meter SET warned_80_at = now()" in sql:
            row = d.ev_meter.get((a[0], a[1], a[2]))
            if row is None or row.get("warned_80_at") is not None:
                return None
            row["warned_80_at"] = "now"
            return 1
        if "SELECT count(*) FROM evidence_overage_events" in sql:
            return sum(1 for e in d.ev_overage if e[0] == a[0] and e[1] == a[1])
        if "SELECT payer_ref FROM accounts WHERE stripe_customer_id = $1 AND payer_ref <> $2" in sql:
            for ref, acc in d.accounts.items():
                if acc.get("stripe_customer_id") == a[0] and ref != a[1]:
                    return ref
            return None
        return None

    async def fetchrow(self, sql, *a):
        d = self.db
        d.statements.append(sql)
        if "k.owner_did AS did" in sql:
            k = d.key_row(a[0])
            if k is None:
                return None
            acc = d.accounts.get(k["payer_ref"]) or {}
            return {"did": k.get("owner_did"), "email": acc.get("email") or k["email"]}
        if "FROM api_keys k LEFT JOIN accounts a" in sql:
            k = d.key_row(a[0])
            if k is None:
                return None
            acc = d.accounts.get(k["payer_ref"]) or {}
            return {"payer_ref": k["payer_ref"],
                    "stripe_customer_id": acc.get("stripe_customer_id"),
                    "email": acc.get("email") or k["email"]}
        if "INSERT INTO ads_verdict_meter" in sql and "RETURNING verdicts" in sql:
            fp, mk, cap = a
            cur = d.meter.get((fp, mk))
            if cur is None:
                d.meter[(fp, mk)] = 1
                return {"verdicts": 1}
            if cur < cap:
                d.meter[(fp, mk)] = cur + 1
                return {"verdicts": cur + 1}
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
        self.db.statements.append(sql)
        if "SELECT account_id FROM ads_account_seen" in sql:
            return [{"account_id": x} for x in sorted(self.db.accounts_seen.get((a[0], a[1]), ()))]
        if "SELECT tier FROM billing_subscriptions" in sql and "ANY(" in sql:
            return [{"tier": r["tier"]} for r in self.db.subs.values()
                    if r["payer_ref"] == a[0] and r["active"] and r["tier"] in a[1]]
        if "SELECT kind, used, overage, warned_80_at FROM evidence_meter" in sql:
            return [{"kind": k[2], **v} for k, v in self.db.ev_meter.items()
                    if k[0] == a[0] and k[1] == a[1]]
        if "FROM evidence_meter m LEFT JOIN accounts a" in sql:
            out = []
            for (ref, mk, kind), v in sorted(self.db.ev_meter.items()):
                if mk == a[0] and kind == a[1]:
                    out.append({"account_ref": ref, "used": v["used"], "overage": v["overage"],
                                "stripe_customer_id": (self.db.accounts.get(ref) or {}).get(
                                    "stripe_customer_id"),
                                "unreported": sum(1 for e in self.db.ev_overage
                                                  if e[0] == ref and e[1] == mk)})
            return out
        return []

    async def execute(self, sql, *a):
        d = self.db
        d.statements.append(sql)
        if "INSERT INTO ads_verdict_meter" in sql:
            d.meter[(a[0], a[1])] = d.meter.get((a[0], a[1]), 0) + 1
        elif "INSERT INTO ads_account_seen" in sql:
            d.accounts_seen.setdefault((a[0], a[1]), set()).add(a[2])
        elif "INSERT INTO billing_subscriptions" in sql:
            (sid, cust, tier, did, payer_ref, active, period_end, cape, ref, qty) = a
            row = d.subs.get(sid, {})
            row.update({"stripe_subscription_id": sid, "stripe_customer_id": cust,
                        "tier": tier, "payer_ref": row.get("payer_ref") or payer_ref,
                        "active": active, "current_period_end": period_end,
                        "cancel_at_period_end": cape, "quantity": qty})
            d.subs[sid] = row
        elif "UPDATE accounts SET stripe_customer_id" in sql:
            acc = d.accounts.get(a[1])
            if acc is not None and (acc.get("stripe_customer_id") is None
                                    or "stripe_customer_id IS NULL" not in sql):
                acc["stripe_customer_id"] = a[0]
        elif "INSERT INTO accounts" in sql:
            d.accounts.setdefault(a[0], {"stripe_customer_id": None, "email": a[1]})
        elif "UPDATE api_keys SET payer_ref" in sql:
            (d.key_row(a[1]) or d.api_keys.setdefault(a[1][0], {"email": None}))["payer_ref"] = a[0]
        elif "INSERT INTO evidence_ops" in sql:
            d.ev_ops.setdefault((a[0], a[1], a[2]), a[3])
        elif "INSERT INTO evidence_meter" in sql:
            row = d.ev_meter.setdefault((a[0], a[1], a[2]),
                                        {"used": 0, "overage": 0, "warned_80_at": None})
            row["used"] += 1
            row["overage"] += a[3]
        elif "INSERT INTO evidence_overage_events" in sql:
            if (a[0], a[1], a[2]) not in d.ev_overage:
                d.ev_overage.append((a[0], a[1], a[2]))
        elif "UPDATE evidence_meter SET warned_80_at = NULL" in sql:
            row = d.ev_meter.get((a[0], a[1], a[2]))
            if row is not None:
                row["warned_80_at"] = None
        return "OK"
