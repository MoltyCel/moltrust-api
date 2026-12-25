"""Every column that holds a caller's network address, and when it is emptied
(ops FIX-IP-FRISTEN-1223, 23.12.2026).

request_log is deleted after 30 days. Until this module the same addresses, or a
hash of them, stayed in eleven other tables without an end date. An address is
shortened before it is stored (app/ip_anon.py: /24, /64), and it still belongs
to somebody. A hash of one is no better: 2^24 networks are tried out in seconds.

RULES is run once a day by agents/retention_cleanup.py. The row stays where
something still counts it (a gate decision, a registration, a free call), and
only the address goes. ELSEWHERE names the columns another program empties.
scripts/check_address_columns.py compares both lists with the live database, so
a new address column without an entry here turns the selftest red.

Our own networks stay in place: funnel_is_internal recognises our registrations
by them, and the reports leave our own calls out by them.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from app.funnel import INTERNAL_IP_PREFIXES

log = logging.getLogger("address-retention")

# The limit of request_log, so no table knows an address longer than the log.
LIMIT_DAYS = 30

# What goes into a column that cannot be NULL. The reports filter
# x402_free_calls.net with NOT LIKE, which would drop a NULL row from the count.
EXPIRED = "expired"

# Server, loopback and private ranges, plus the operator network of app/funnel.py.
OWN_PREFIXES = ("46.225.175.", "127.", "10.", "192.168.", "172.16.") + tuple(INTERNAL_IP_PREFIXES)
# What the app stores for a client without an address.
NOT_ADDRESSES = ("unknown", "localhost", "::1", EXPIRED)


def _foreign(col: str) -> str:
    """The column holds something that is not ours. An unreadable value counts as
    an address, so it goes too."""
    words = ", ".join(f"'{w}'" for w in NOT_ADDRESSES)
    own = " AND ".join(f"{col} NOT LIKE '{p}%'" for p in OWN_PREFIXES)
    return f"{col} IS NOT NULL AND {col} NOT IN ({words}) AND {own}"


def _older(col: str, days: int) -> str:
    """A row without a date counts as old: its age cannot be shown."""
    return f"({col} IS NULL OR {col} < now() - interval '{int(days)} days')"


@dataclass(frozen=True)
class Rule:
    table: str
    column: str
    purpose: str
    holds: str                      # SQL: the row still holds an address
    since: str                      # SQL: the date the limit counts from
    change: str | None = None       # SET clause; None deletes the row
    also: str = ""                  # SQL: a further condition for expiry
    days: int = LIMIT_DAYS
    by: str = "agents/retention_cleanup.py"

    @property
    def name(self) -> str:
        return f"{self.table}.{self.column}"

    def where(self, extra_days: int = 0) -> str:
        parts = [self.holds, _older(self.since, self.days + extra_days)]
        if self.also:
            parts.append(self.also)
        return " AND ".join(f"({p})" for p in parts)

    def statement(self) -> str:
        # Built from the constants in this file only.
        if self.change is None:
            return f"DELETE FROM {self.table} WHERE {self.where()}"  # nosec B608
        return f"UPDATE {self.table} SET {self.change} WHERE {self.where()}"  # nosec B608

    def overdue(self, extra_days: int = 1) -> str:
        """Rows past the limit. One day on top: the job runs once a day, so right
        before a run a value can be 30 days and 24 hours old."""
        return f"SELECT count(*) FROM {self.table} WHERE {self.where(extra_days)}"  # nosec B608


_MONTH_END = "to_date(month_key, 'YYYY-MM') + interval '1 month'"

RULES = (
    Rule("gate_events", "caller_ip",
         "tell our own gate checks from others, look into abuse",
         _foreign("caller_ip"), "created_at", "caller_ip = NULL"),
    Rule("agents", "registration_ip",
         "registration limit per network and 24 hours; agent_profile reads request_log by it",
         _foreign("registration_ip"), "created_at", "registration_ip = NULL"),
    Rule("email_path_registrations", "registration_ip",
         "none today, the limit per network reads agents",
         _foreign("registration_ip"), "created_at", "registration_ip = NULL"),
    Rule("x402_free_calls", "net",
         "free calls per network and day (written by moltguard)",
         _foreign("net"), "ts", f"net = '{EXPIRED}'"),
    Rule("x402_verify_calls", "caller_ip",
         "different callers per DID in /x402/stats, our own calls apart from others",
         _foreign("caller_ip"), "called_at", "caller_ip = NULL"),
    # A network seen by moltguard alone is not refreshed, so a visit counts too.
    Rule("ip_geo_cache", "ip_prefix",
         "name and country of the networks in request_log without asking the provider again",
         "ip_prefix IS NOT NULL", "enriched_at",
         also="NOT EXISTS (SELECT 1 FROM request_log r WHERE r.ip = ip_geo_cache.ip_prefix)"),
    Rule("caller_labels", "ip",
         "names given by hand in the admin panel, for networks in request_log",
         _foreign("ip"), "updated_at",
         also="NOT EXISTS (SELECT 1 FROM request_log r WHERE r.ip = caller_labels.ip)"),
    Rule("usage_registrations", "fingerprint",
         "same DID for a repeated call, valid for IDEMPOTENCY_DAYS (hash of address and User-Agent)",
         f"fingerprint NOT LIKE '{EXPIRED}:%'", "created_at", f"fingerprint = '{EXPIRED}:' || did"),
    Rule("reseller_applications", "ip_hash",
         "spot repeated applications (hash)",
         "ip_hash IS NOT NULL", "ts", "ip_hash = NULL"),
    Rule("evidence_ops", "account_ref",
         "monthly quota of callers without an account (hash)",
         "account_ref LIKE 'addr:%'", _MONTH_END),
    Rule("evidence_meter", "account_ref",
         "monthly quota of callers without an account (hash)",
         "account_ref LIKE 'addr:%'", _MONTH_END),
)

# Emptied by another program. Only the check reads these.
ELSEWHERE = (
    Rule("request_log", "ip", "request log", _foreign("ip"), "ts"),
    Rule("known_callers", "ip", "none, runs empty", _foreign("ip"), "first_seen"),
    Rule("contact_inbox", "ip", "contact form, 12 months with the message",
         _foreign("ip"), "received_at", days=366),
    Rule("gate_sources", "net", "link a refused request to a later one with an attestation",
         _foreign("net"), "ts", days=90, by="moltguard src/services/gateLog.ts"),
    Rule("probe_agents", "first_seen_ip", "none, no program writes the table",
         "first_seen_ip IS NOT NULL", "created_at", by="nobody"),
)

# /x402/verify stored the full address until ops FIX-X402-VERIFY-IP-1223. The rows
# from that time that are younger than the limit are cut to the network here, as
# app/ip_anon.py cuts a new one. The date is the one from which
# c-ip-anonymized-per-network counts the column: a full address stored later is a
# defect of the route, and cutting it here every night would hide it.
SHORTEN = """
UPDATE x402_verify_calls v SET caller_ip = n.net
  FROM (SELECT DISTINCT caller_ip, CASE WHEN pg_input_is_valid(caller_ip, 'inet') THEN
               host(network(set_masklen(caller_ip::inet,
                    CASE family(caller_ip::inet) WHEN 4 THEN 24 ELSE 64 END))) END AS net
          FROM x402_verify_calls
         WHERE called_at < timestamp '2026-12-26 00:00:00'
           AND caller_ip IS NOT NULL AND caller_ip NOT IN ('127.0.0.1', '::1')) n
 WHERE v.caller_ip = n.caller_ip AND n.net <> n.caller_ip
   AND v.called_at < timestamp '2026-12-26 00:00:00'"""


async def clear_expired(conn) -> dict[str, int | None]:
    """Run every rule. {"table.column": rows changed}, None for a rule that failed.

    One statement per rule, so a missing table costs its own line and not the
    others. None and 0 are different answers: nothing was due, or nobody looked.
    """
    result: dict[str, int | None] = {}
    try:
        log.info("Addresses: x402_verify_calls shortened, %s", await conn.execute(SHORTEN))
    except Exception as exc:  # noqa: BLE001 - named in the digest line
        result["x402_verify_calls.caller_ip shortening"] = None
        log.error("Addresses: x402_verify_calls not shortened (%s)", type(exc).__name__)
    for rule in RULES:
        try:
            done = await conn.execute(rule.statement())
            result[rule.name] = int(done.split()[-1]) if done else 0
            log.info("Addresses: %s, %d row(s) past %d days",
                     rule.name, result[rule.name], rule.days)
        except Exception as exc:  # noqa: BLE001 - named in the digest line
            result[rule.name] = None
            log.error("Addresses: %s not cleared (%s)", rule.name, type(exc).__name__)
    return result
