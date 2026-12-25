#!/usr/bin/env python3
"""Does a confirmed violation cost its penalty, and does a score import leave it whole?

Standing check for docs/invariants/c-violation-penalty-applies.yaml (ops
FIX-IMPORT-REHAB-1223). compute_violation_penalty() answers 0 when its query
fails, so a penalty that is never applied looks like an agent without
violations. Two questions, both to the shipped code:

1. Probe. One violation, then a score import, then a real new endorser. The
   rows go into temporary tables with the columns of the live ones, which hide
   the live tables from this connection only. Nothing is written to a live
   table, and the column types are those of the live schema.
2. Records. Every agent with a confirmed graded violation gets its penalty
   computed, and every confirmation time can be read.

Prints one line per finding and the number of findings last. UNREADABLE and
exit 2 when the database cannot be asked.
"""
import asyncio
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROBE_DID = "did:moltrust:probe-violation-penalty"
KIND = "behavioral-fraud"


async def _endorse(conn, row_id: int, endorser: str, issued_at) -> None:
    await conn.execute(
        "INSERT INTO pg_temp.endorsements (id, endorser_did, endorsed_did, skill, evidence_hash, "
        "evidence_timestamp, vertical, weight, issued_at, expires_at) "
        "VALUES ($1, $2, $3, 'general', $4, $5, 'core', 1.0, $5, $6)",
        row_id, endorser, PROBE_DID, f"probe-{row_id}", issued_at,
        issued_at + datetime.timedelta(days=90))


async def probe(conn) -> list[str]:
    from app.swarm import violation_penalty as vp

    whole = vp.SEVERITY_ADJUDICATED[KIND]
    now = datetime.datetime.now(datetime.timezone.utc)
    confirmed = (now - datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = []

    async def expect(step: str, want: float) -> None:
        got, parts = await vp.compute_violation_penalty(conn, PROBE_DID)
        if parts.get("error") or abs(got - want) > 0.01:
            failed = " (query failed)" if parts.get("error") else ""
            found.append(f"{step}: penalty {got}, expected {want}{failed}")

    tx = conn.transaction()
    await tx.start()
    try:
        # LIKE without INCLUDING DEFAULTS: the default of endorsements.id would
        # draw numbers from the live sequence.
        for table in ("violation_records", "endorsements"):
            await conn.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table}) ON COMMIT DROP")
        await conn.execute(
            "INSERT INTO pg_temp.violation_records (id, agent_did, principal_did, violation_type, "
            "adjudicator_type, confirmed_at, reversed) "
            "VALUES ('probe', $1, 'did:moltrust:probe-principal', $2, 'external', $3, false)",
            PROBE_DID, KIND, confirmed)
        await expect("confirmed violation", whole)
        await _endorse(conn, 1, "did:moltrust:external_import", now)
        await expect("after a score import", whole)
        await _endorse(conn, 2, "did:moltrust:probe-endorser", now)
        await expect("after a real new endorser", whole * (1 - 1 / vp.R_TARGET))
    finally:
        await tx.rollback()
    return found


async def records(conn) -> list[str]:
    from app.swarm import violation_penalty as vp

    rows = await conn.fetch(
        "SELECT id, agent_did, confirmed_at FROM violation_records "
        "WHERE reversed = false AND adjudicator_type <> 'evaluator' "
        "AND violation_type = ANY($1::text[]) ORDER BY id", list(vp.GRADED_ADJUDICATED))
    found = [f"record {r['id']}: confirmed_at is no time"
             for r in rows if vp._confirmed_at(r["confirmed_at"]) is None]
    for did in sorted({r["agent_did"] for r in rows}):
        _, parts = await vp.compute_violation_penalty(conn, did)
        if parts.get("error"):
            found.append(f"{did}: penalty not computed (query failed)")
    return found


async def check() -> list[str]:
    import asyncpg

    from app.db_login import db_login

    # No statement cache: a statement prepared against a live table must not be
    # reused while the temporary one hides it, or the other way round.
    conn = await asyncpg.connect(**db_login(), statement_cache_size=0)
    try:
        return await probe(conn) + await records(conn)
    finally:
        await conn.close()


def main() -> int:
    try:
        found = asyncio.run(check())
    except Exception as exc:  # noqa: BLE001 - any failure here means nothing was checked
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    for line in found:
        print(line)
    print(len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
