#!/usr/bin/env python3
"""Does a confirmed violation cost its penalty, in every branch of the score?

Standing check for docs/invariants/c-violation-penalty-applies.yaml (ops
FIX-IMPORT-REHAB-1223, FIX-STRAFE-RUECKFALL-1223). A penalty that is never
applied looks like an agent without violations. Three questions, all to the
shipped code:

1. Penalty. One violation, then a score import, then a real new endorser.
2. Score. A seed without a violation keeps its base score, with one it loses
   the penalty, with one of the zero-score kinds it has 0. When the violations
   cannot be read, the score is withheld.
3. Records. Every agent with a confirmed violation gets its penalty computed,
   and every confirmation time that decides about a penalty can be read.

The rows of 1 and 2 go into temporary tables with the columns of the live ones,
which hide the live tables from this connection only. Nothing is written to a
live table, and the column types are those of the live schema.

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
SEED_SCORE = 80.0


async def _temp_tables(conn, *tables: str) -> None:
    """Empty copies of `tables`, seen by this connection instead of the live ones.

    LIKE without INCLUDING DEFAULTS: the default of endorsements.id would draw
    numbers from the live sequence. The indexes are for ON CONFLICT.
    """
    for table in tables:
        await conn.execute(
            f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING INDEXES) ON COMMIT DROP")


async def _violate(conn, kind: str) -> None:
    confirmed = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
    await conn.execute(
        "INSERT INTO pg_temp.violation_records (id, agent_did, principal_did, violation_type, "
        "adjudicator_type, confirmed_at, reversed) "
        "VALUES ('probe', $1, 'did:moltrust:probe-principal', $2, 'external', $3, false)",
        PROBE_DID, kind, confirmed.strftime("%Y-%m-%dT%H:%M:%SZ"))


async def _endorse(conn, row_id: int, endorser: str) -> None:
    now = datetime.datetime.now(datetime.timezone.utc)
    await conn.execute(
        "INSERT INTO pg_temp.endorsements (id, endorser_did, endorsed_did, skill, evidence_hash, "
        "evidence_timestamp, vertical, weight, issued_at, expires_at) "
        "VALUES ($1, $2, $3, 'general', $4, $5, 'core', 1.0, $5, $6)",
        row_id, endorser, PROBE_DID, f"probe-{row_id}", now, now + datetime.timedelta(days=90))


async def probe(conn) -> list[str]:
    from app.swarm import violation_penalty as vp

    whole = vp.SEVERITY_ADJUDICATED[KIND]
    found = []

    async def expect(step: str, want: float) -> None:
        try:
            async with conn.transaction():  # a savepoint, so that a failed query ends here
                got, _ = await vp.compute_violation_penalty(conn, PROBE_DID)
        except vp.ViolationsUnreadable:
            found.append(f"{step}: no penalty, expected {want} (query failed)")
            return
        if abs(got - want) > 0.01:
            found.append(f"{step}: penalty {got}, expected {want}")

    tx = conn.transaction()
    await tx.start()
    try:
        await _temp_tables(conn, "violation_records", "endorsements")
        await _violate(conn, KIND)
        await expect("confirmed violation", whole)
        await _endorse(conn, 1, "did:moltrust:external_import")
        await expect("after a score import", whole)
        await _endorse(conn, 2, "did:moltrust:probe-endorser")
        await expect("after a real new endorser", whole * (1 - 1 / vp.R_TARGET))
    finally:
        await tx.rollback()
    return found


async def probe_score(conn) -> list[str]:
    import asyncpg

    from app.swarm import violation_penalty as vp
    from app.swarm.trust_score import compute_phase2_score

    found = []

    async def expect(step: str, want: float | None) -> None:
        # Without a cached row the score is computed, and none is there to compare
        # with, so no CAEP event is raised for the probe.
        await conn.execute("DELETE FROM pg_temp.trust_score_cache")
        try:
            r = await compute_phase2_score(PROBE_DID, conn)
        except asyncpg.InFailedSQLTransactionError:
            found.append(f"{step}: the score was computed on after a failed query")
            return
        if r["score"] != want or r["withheld"] is not (want is None):
            found.append(f"{step}: score {r['score']}, expected "
                         f"{'none, withheld' if want is None else want}")

    tx = conn.transaction()
    await tx.start()
    try:
        await _temp_tables(
            conn, "violation_records", "endorsements", "swarm_seeds", "trust_score_cache")
        await conn.execute(
            "INSERT INTO pg_temp.swarm_seeds (did, base_score) VALUES ($1, $2)", PROBE_DID, SEED_SCORE)
        await expect("seed without a violation", SEED_SCORE)
        for kind, points in sorted(vp.SEVERITY_ADJUDICATED.items()):
            await _violate(conn, kind)
            await expect(f"seed with {kind}", max(0.0, SEED_SCORE - points))
            await conn.execute("DELETE FROM pg_temp.violation_records")
        # Last, because the failed query ends the transaction.
        await conn.execute("ALTER TABLE pg_temp.violation_records RENAME COLUMN agent_did TO gone")
        await expect("violations not readable", None)
    finally:
        await tx.rollback()
    return found


async def records(conn) -> list[str]:
    from app.swarm import violation_penalty as vp

    rows = await conn.fetch(
        "SELECT id, agent_did, violation_type, confirmed_at FROM violation_records "
        "WHERE reversed = false AND adjudicator_type <> 'evaluator' "
        "AND violation_type = ANY($1::text[]) ORDER BY id", list(vp.SEVERITY_ADJUDICATED))
    found = [f"record {r['id']}: confirmed_at is no time"
             for r in rows if r["violation_type"] in vp.GRADED_ADJUDICATED
             and vp._confirmed_at(r["confirmed_at"]) is None]
    for did in sorted({r["agent_did"] for r in rows}):
        try:
            await vp.compute_violation_penalty(conn, did)
        except vp.ViolationsUnreadable:
            found.append(f"{did}: penalty not computed (query failed)")
    return found


async def check() -> list[str]:
    import asyncpg

    from app.db_login import db_login

    # No statement cache: a statement prepared against a live table must not be
    # reused while the temporary one hides it, or the other way round.
    conn = await asyncpg.connect(**db_login(), statement_cache_size=0)
    try:
        return await probe(conn) + await probe_score(conn) + await records(conn)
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
