"""Build the registry-proof document. One query, one bucket definition, one cut.

Everything that states a public agent figure reads this module: the proof page,
the milestone trigger, and whatever reports it next. There is no second query
and no second bucket list, because there were two of those on 2026-09-27 and the
one nobody was watching published fifty partner DIDs.

Three properties the shape enforces rather than documents:

**The platform universe is an allow-list.** `app/sql/registry_export.sql` names
every platform that produces a row. A platform absent from those four lists
produces nothing — no row, no count, no residue. An exclusion that has to be
written as a name in a `NOT IN` is an exclusion that the next person adding a
bucket forgets.

**Partners are one aggregate row carrying no DID.** Its anchors travel with it,
so the subtotal stays recomputable: every leaf still replays to its root and
every root still stands in a Base transaction. What a reader cannot do is say
which partner, or which agent.

**One cut for all three sources.** Registrations, anchors and the activation
window stop at the same instant. Pinning only the anchors leaves the activation
figure drifting while the rows stand still, which on 2026-09-26 was the
difference between 29 and 30.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone

from app import referral
from app.db_login import db_host

SQL_PATH = os.path.join(os.path.dirname(__file__), "sql", "registry_export.sql")
SCHEMA = "moltrust/registry-proof/v1"
CALLDATA_PREFIX = "MolTrust/VC/v1"

# The buckets that count toward the public figure. `own_test` is carried in the
# file and excluded from every headline. `usage` is an agent that one of our
# client packages registered on its first call, because it carried no DID: a
# real caller running real code, so it counts, and it is reported as its own
# bucket so it never reads as reach (ops WM-2).
COUNTED = ("bounty", "partner", "organic", "usage")
AGGREGATED = ("partner",)

# Every field an itemised agent row carries, and nothing else. The bucket is
# deliberately absent; it survives only in the file-level aggregates.
AGENT_ROW_FIELDS = ("kind", "did", "registered", "before_telemetry_cutoff",
                    "activated", "activated_endpoint_prefix",
                    "last_independent_call_day", "brought", "brought_activated",
                    "anchors")

PARTNER_NOTE = (
    "One row for all partner agents. No DIDs, by agreement. The anchors below "
    "are the full set for this row, so the subtotal stays recomputable: every "
    "leaf replays to its root and every root stands in a Base transaction."
)
AS_OF_NOTE = (
    "Snapshot boundary for registrations, anchors and the activation window "
    "alike. Without it the activation figure drifts while the rows stand still."
)
NOT_RECOMPUTABLE_NOTE = (
    "The activated column comes from our request log. It has no anchor, and a "
    "reader is taking our word for it. Everything else on this page can be "
    "checked against the chain without asking us."
)


class IncompleteRead(RuntimeError):
    """The export ran but could not prove it saw a coherent set."""


class OwnAgentCounted(RuntimeError):
    """One of our own agents landed in a counted bucket."""


# Invariant (ops ADOPT-4, adoption analysis 2026-12-06): no agent with
# agent_type 'system' and no DID of the own-agent list in
# app/sql/registry_export.sql (`own_agents`) sits in a counted bucket. On that
# date TrustScout and moltrust-vet were both in `organic`, because the bucket
# came from the platform string alone. The query now puts them in own_test;
# this check is the guard that fails the export if it ever stops doing so.
OWN_SOURCE = "app/sql/registry_export.sql, CTE own_agents and agent_type 'system'"


def check_own_agents(raw: list[dict]) -> None:
    """Raise OwnAgentCounted if an own agent is in a counted bucket.

    The message names each DID, the bucket it landed in and why it is ours,
    so the failure says where the rule lives and which row broke it.
    """
    bad = [r for r in raw
           if r.get("bucket") in COUNTED
           and (r.get("own_reason") or (r.get("agent_type") or "").strip().lower() == "system")]
    if bad:
        detail = "; ".join(
            f"{r['did']} in {r['bucket']} ({r.get('own_reason') or 'agent_type system'})"
            for r in bad)
        raise OwnAgentCounted(f"own agents in a counted bucket, rule: {OWN_SOURCE}: {detail}")


def rows(as_of: str, sql_path: str | None = None) -> list[dict]:
    """The query rows at `as_of`, after the own-agent invariant.

    Every caller that needs the rows themselves goes through here rather than
    through `_psql`, so no figure can be built from rows the check has not seen.
    """
    raw = _psql(as_of, sql_path) if sql_path else _psql(as_of)
    check_own_agents(raw)
    return raw


def _psql(as_of: str, sql_path: str | None = None, timeout: int = 300) -> list[dict]:
    out = subprocess.run(
        ["psql", "-h", db_host(), "-U", "moltstack", "-d", "moltstack",
         "-X", "-A", "-t", "-P", "pager=off",
         "-v", f"AS_OF={as_of}", "-f", os.path.abspath(sql_path or SQL_PATH)],
        capture_output=True, text=True, timeout=timeout)
    if out.returncode:
        raise RuntimeError(f"psql: {out.stderr[:400]}")
    return [json.loads(line) for line in out.stdout.splitlines() if line.strip()]


def _oldest_per_type(anchors):
    """One anchor per credential type: the earliest issued.

    Between 1 and 3 October 2026 three agents polled /credentials/track-record
    instead of the trust score and were issued one credential per call — 28, 27
    and 20. Every one is validly issued, validly anchored and not revoked. What
    was wrong was the count, and the endpoint no longer mints a fresh credential
    for an unchanged measurement.

    The file keeps the first of each type. A reader counting rows should be
    counting agents and the kinds of claim they hold, not how often somebody's
    retry loop ran. The duplicates stay on chain, because they are true.
    """
    oldest = {}
    for a in sorted(anchors, key=lambda x: (x.get("issued_at") or "",
                                            x.get("credential_id") or 0)):
        oldest.setdefault(a.get("credential_type"), a)
    return list(oldest.values())


def build(as_of: str | None = None, sql_path: str | None = None) -> dict:
    """Run the query at `as_of` and return the v1 document."""
    return build_with_row_buckets(as_of, sql_path)[0]


def build_with_row_buckets(as_of: str | None = None,
                           sql_path: str | None = None) -> tuple[dict, list[str]]:
    """The v1 document, plus the bucket of each row in `rows`, in order.

    The bucket is not published on an agent row. Callers inside this repo that
    need it per row (the per-day series in app.public_count) take it from the
    second element, which never reaches the file.
    """
    as_of = as_of or datetime.now(timezone.utc).replace(
        second=0, microsecond=0).isoformat()
    raw = rows(as_of, sql_path)

    rows_out, row_buckets, totals, by_bucket = [], [], {}, {}
    agg_anchors: dict[str, list] = {b: [] for b in AGGREGATED}
    agg_dids = {b: 0 for b in AGGREGATED}
    agg_activated = {b: 0 for b in AGGREGATED}
    agg_brought = {b: 0 for b in AGGREGATED}
    agg_brought_activated = {b: 0 for b in AGGREGATED}

    withheld = 0
    for r in raw:
        bucket = r["bucket"]
        anchors = r.get("anchors") or []
        kept = _oldest_per_type(anchors)
        withheld += len(anchors) - len(kept)
        anchors = kept
        slot = by_bucket.setdefault(bucket, {"dids": 0, "anchors": 0, "activated": 0})
        slot["dids"] += 1
        slot["anchors"] += len(anchors)
        slot["activated"] += 1 if r.get("activated") else 0

        # How many this DID brought, and how many of those activated (ops G2).
        # The query hands over the facts of each referral; which of them counts
        # is decided in app/referral.py and nowhere else.
        referrals = referral.counts(referral.facts_of(r))

        if bucket in AGGREGATED:
            agg_dids[bucket] += 1
            agg_activated[bucket] += 1 if r.get("activated") else 0
            agg_brought[bucket] += referrals["brought"]
            agg_brought_activated[bucket] += referrals["activated"]
            agg_anchors[bucket].extend(anchors)
            continue

        # An explicit list of what an agent row publishes. The bucket is not on
        # it: which round a DID came from is a statement about a third party,
        # and the split is published once, as `by_bucket`, not per DID.
        row = {
            "kind": "agent",
            "did": r["did"],
            "registered": r["registered"],
            "before_telemetry_cutoff": r["before_telemetry_cutoff"],
            "activated": bool(r.get("activated")),
            "activated_endpoint_prefix": r.get("activated_endpoint_prefix"),
            "last_independent_call_day": r.get("last_independent_call_day"),
            # Two counts and no names: who referred this DID, and whom it
            # referred, is a statement about a third party and stays out of the
            # file for the same reason the bucket does.
            "brought": referrals["brought"],
            "brought_activated": referrals["activated"],
            "anchors": anchors,
        }
        rows_out.append(row)
        row_buckets.append(bucket)

    for bucket in AGGREGATED:
        if not agg_dids[bucket]:
            continue
        # Sorted by leaf, not by credential id: consecutive ids and issue times
        # let a reader line the aggregate up against the itemised rows, which
        # would undo the point of aggregating it.
        shuffled = sorted(agg_anchors[bucket],
                          key=lambda a: (a.get("merkle_proof") or {}).get("leaf", ""))
        for a in shuffled:
            a.pop("credential_id", None)
            a.pop("issued_at", None)
        rows_out.append({
            "kind": "aggregate",
            "bucket": bucket,
            "dids": agg_dids[bucket],
            "activated": agg_activated[bucket],
            "brought": agg_brought[bucket],
            "brought_activated": agg_brought_activated[bucket],
            "note": PARTNER_NOTE,
            "anchors": shuffled,
        })
        row_buckets.append(bucket)

    counted_dids = sum(by_bucket.get(b, {}).get("dids", 0) for b in COUNTED)
    counted_anchors = sum(by_bucket.get(b, {}).get("anchors", 0) for b in COUNTED)
    activated = sum(by_bucket.get(b, {}).get("activated", 0) for b in COUNTED)
    roots, txs = set(), set()
    for r in rows_out:
        for a in r.get("anchors") or []:
            root = (a.get("merkle_proof") or {}).get("root")
            if root:
                roots.add(root)
            if a.get("anchor_tx"):
                txs.add(a["anchor_tx"])

    totals = {
        "duplicates_withheld": withheld,
        "activated_counted": activated,
        "registered_with_anchor": counted_dids,
        "anchors": counted_anchors,
        "roots": len(roots),
        "transactions": len(txs),
        "rows": len(rows_out),
    }

    body = {
        "as_of": as_of,
        "as_of_note": AS_OF_NOTE,
        "counting_rule": {
            "headline": "activated_counted",
            "activated_definition":
                "registered, not revoked, at least one anchored credential, and at "
                "least one authenticated call to an endpoint no bounty task text "
                "prescribed; a DID whose authenticated calls are a loop does not "
                "count: more than 95 percent of them on one endpoint (from 20 "
                "calls), or pauses between calls that keep a fixed beat",
            "own_agents":
                "agents with agent_type system and the DIDs listed in "
                "app/sql/registry_export.sql (own_agents) are in own_test, "
                "whatever platform they registered with",
            "counted_buckets": list(COUNTED),
            "aggregated_buckets": list(AGGREGATED),
            "platform_universe": "allow-list in app/sql/registry_export.sql; a "
                                 "platform absent from it produces no row",
        },
        "totals": totals,
        "by_bucket": by_bucket,
        "duplicates_note":
            "Later credentials of a type a DID already holds are not listed. They "
            "are validly issued, anchored and not revoked; three agents polled the "
            "issuing endpoint instead of the trust score between 1 and 3 October "
            "2026 and were issued one per call. The cause is fixed. The count of "
            "DIDs is unaffected, which the export asserts rather than assumes.",
        "not_recomputable": ["activated", "activated_endpoint_prefix",
                             "last_independent_call_day",
                             "brought", "brought_activated"],
        "not_recomputable_note": NOT_RECOMPUTABLE_NOTE,
        "rows": rows_out,
    }

    # Completeness. The four buckets have to account for every row the query
    # returned, and the counted three have to account for the headline. A reader
    # that cannot show that returns an error, not a number.
    if sum(b["dids"] for b in by_bucket.values()) != len(raw):
        raise IncompleteRead(f"{len(raw)} rows but buckets hold "
                             f"{sum(b['dids'] for b in by_bucket.values())}")
    if counted_dids and not roots:
        raise IncompleteRead("counted agents but no Merkle roots")

    doc = {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "chain": "eip155:8453",
        "calldata_prefix": CALLDATA_PREFIX,
        "leaf_preimage":
            "sha256(credential_id|subject_did|credential_type|issued_at|proof_value)",
        "data_sha256": hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        **body,
    }
    return doc, row_buckets


def counts(as_of: str | None = None) -> dict:
    """Just the totals, for callers that report a figure and nothing else."""
    doc = build(as_of)
    return {"totals": doc["totals"], "by_bucket": doc["by_bucket"],
            "as_of": doc["as_of"]}
