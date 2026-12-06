"""The public agent figures, derived from the registry export and nothing else.

This used to run its own SQL with its own bucket list. That was the second
generation path, and on 2026-09-27 the two disagreed: this one excluded
platforms by name while the export included them, and the file that went live
listed fifty partner DIDs individually. There is now one query
(`app/sql/registry_export.sql`), one bucket definition, and one snapshot; this
module only reshapes what `app.registry_export` already built.

Anything that wants the rows themselves calls `registry_export.build` directly.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone

from app import registry_export
from app.registry_export import IncompleteRead  # re-exported for callers

SOURCE = "app/sql/registry_export.sql"

__all__ = ["read", "window", "IncompleteRead"]


def read(as_of: str | None = None) -> dict:
    """Headline figures plus the per-day series, at one snapshot.

    Raises IncompleteRead when the export cannot show that its buckets account
    for every row it read.
    """
    doc, row_buckets = registry_export.build_with_row_buckets(as_of)
    totals, by_bucket = doc["totals"], doc["by_bucket"]

    counted = registry_export.COUNTED
    per_day = Counter()
    unmeasured = 0
    for row, bucket in zip(doc["rows"], row_buckets):
        if bucket not in counted:
            continue
        if row["kind"] == "aggregate":
            # The aggregate row carries no registration dates by design, so the
            # series below is the itemised buckets only. It feeds a rate, not a
            # headline, and partner registrations do not arrive in bursts.
            continue
        per_day[row["registered"]] += 1
        unmeasured += 1 if row["before_telemetry_cutoff"] else 0

    cutoff = (date.fromisoformat(doc["as_of"][:10]) - timedelta(days=7)).isoformat()
    recent = sum(n for day, n in per_day.items() if day >= cutoff)

    return {
        "counts": {
            "public": totals["registered_with_anchor"],
            "activated": totals["activated_counted"],
            "unmeasured": unmeasured,
            "deducted": by_bucket.get("own_test", {}).get("dids", 0),
            "anchors": totals["anchors"],
            "roots": totals["roots"],
        },
        "buckets": [
            {"bucket": b, "dids": v["dids"], "anchors": v["anchors"],
             "activated": v["activated"], "counted": b in counted}
            for b, v in sorted(by_bucket.items())
        ],
        "per_day": [{"day": d, "registered": n} for d, n in sorted(per_day.items())][-14:],
        "rate7": round(recent / 7.0, 2),
        "as_of": doc["as_of"],
        "generated_at": doc["generated_at"],
    }


def window(days: int | None = 7, *, since: str | None = None,
           as_of: str | None = None) -> dict:
    """Registrations in a window, by bucket, with the activation figure.

    The Weekly Proof, the daily report (scripts/sm_kpis.py) and the admin
    funnel used to run their own queries with their own platform lists and
    their own idea of "activated". On 2026-12-06 that meant three definitions
    beside the registry proof: none knew our own agents, none knew loops
    (ops ADOPT-4). They now read this, which reads the same query rows the
    registry proof is built from, after the same own-agent check.

    The window is either the last `days` days before `as_of` or everything
    registered on or after `since` (a date). Agents count by the day they
    registered; activation is as of `as_of`, under the rule in
    app/sql/registry_export.sql. The query only returns agents with an
    anchored credential, so an agent registered in the last hours before the
    next anchoring batch shows up one run later. That is the price of one
    definition, and the registry proof has always paid it.
    """
    as_of = as_of or datetime.now(timezone.utc).replace(
        second=0, microsecond=0).isoformat()
    if since is None:
        since = (date.fromisoformat(as_of[:10]) - timedelta(days=int(days))).isoformat()
    raw = registry_export.rows(as_of)

    in_window = [r for r in raw if (r.get("registered") or "") >= since]
    by_bucket: dict[str, dict] = {}
    for r in in_window:
        slot = by_bucket.setdefault(r["bucket"], {"dids": 0, "authenticated": 0,
                                                  "activated": 0, "loops": 0})
        slot["dids"] += 1
        slot["authenticated"] += 1 if r.get("authenticated") else 0
        slot["activated"] += 1 if r.get("activated") else 0
        slot["loops"] += 1 if r.get("loop_reason") else 0

    def total(key: str, buckets) -> int:
        return sum(by_bucket.get(b, {}).get(key, 0) for b in buckets)

    counted = registry_export.COUNTED
    # Registered on their own or through one of our packages: counted, and
    # neither paid for (bounty) nor a partner's own population.
    reach = tuple(b for b in counted if b not in ("bounty", "partner"))
    platforms = Counter(r.get("platform") or "" for r in in_window
                        if r["bucket"] in reach)
    return {
        "source": SOURCE,
        "as_of": as_of,
        "since": since,
        "registered": total("dids", counted),
        "bounty": total("dids", ("bounty",)),
        "partner": total("dids", ("partner",)),
        "organic": total("dids", ("organic",)),
        "reach": total("dids", reach),
        "own_test": total("dids", ("own_test",)),
        "authenticated": total("authenticated", counted),
        "authenticated_bounty": total("authenticated", ("bounty",)),
        "activated": total("activated", counted),
        "activated_bounty": total("activated", ("bounty",)),
        "activated_organic": total("activated", ("organic",)),
        "loops": total("loops", counted),
        "platforms_reach": len(platforms),
        "top_platforms_reach": platforms.most_common(3),
        "by_bucket": {b: by_bucket[b] for b in sorted(by_bucket)},
    }


def _today() -> str:
    return datetime.now().date().isoformat()
