#!/usr/bin/env python3
"""Can an agent still choose which of its football picks count?

Standing check for docs/invariants/c-prediction-record-complete.yaml (ops
DEFEKT-API-0102). Two questions to the live rows, with the shipped code:

1. Was a pick closed by hand although the oracle settles its event? Such a row
   does not count, so a lost pick would be gone from the record. Asked for rows
   closed since 02.01.2027; the two older ones are known test rows of March 2026.
2. Does an agent have more than one counted pick for the same game?

Reads only. Prints one line per finding and the number of findings last.
UNREADABLE and exit 2 when the database cannot be asked.
"""
import asyncio
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SINCE = datetime.datetime(2027, 1, 2, tzinfo=datetime.timezone.utc)


async def findings(conn) -> list[str]:
    from app.prediction_count import COUNTED_SQL
    from app.settlement import oracle_event

    closed = await conn.fetch(
        "SELECT id, event_id FROM sports_predictions "
        "WHERE settled_at >= $1 AND outcome->>'source' = 'manual' ORDER BY id", SINCE)
    found = [f"prediction {r['id']}: closed by hand, the oracle settles this event"
             for r in closed if oracle_event(r["event_id"])]
    double = await conn.fetch(
        f"SELECT min(id) AS id, count(*) AS n FROM sports_predictions WHERE {COUNTED_SQL} "
        "GROUP BY agent_did, outcome->>'fixture_id' HAVING count(*) > 1 ORDER BY 1")  # nosec B608 - module constant
    found += [f"prediction {r['id']}: {r['n']} counted picks of one agent for one game" for r in double]
    return found


async def check() -> list[str]:
    import asyncpg

    from app.db_login import db_login

    conn = await asyncpg.connect(**db_login())
    try:
        return await findings(conn)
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
