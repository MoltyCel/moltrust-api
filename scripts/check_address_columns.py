#!/usr/bin/env python3
"""Every address column in the live database has a limit, and the limit holds.

Compares app/address_retention.py with the database, read-only, and prints
counts, table and column names, never an address:

- OVERDUE <table.column>: rows past their limit plus one day. The job stopped, a
  rule fails, or a writer outside this repo sets its own dates.
- UNLISTED <table.column>: a text column nobody listed that is named like an
  address column, or whose values are addresses. The name alone would miss
  x402_free_calls.net, and the values alone would miss a hash or an empty column.
- MISSING <table.column>: listed, and not in the database. The rule does nothing.

    python3 scripts/check_address_columns.py      # last line ADDRESS COLUMNS OK

A column counts as holding addresses when at least half of its values are one.
Free text that callers write (a display name, a context label) can contain a
single address, and one such row must not turn this red.

JSON columns are not read. A database that cannot be read prints UNREADABLE.
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.address_retention import ELSEWHERE, RULES  # noqa: E402

LISTED = {r.name for r in RULES + ELSEWHERE}

NAMED_LIKE_AN_ADDRESS = "(^|_)(ip|ips|net|ip_hash|ip_prefix|remote_addr|fingerprint)$"

COLUMNS = """
SELECT c.relname AS t, a.attname AS c, a.attname ~ $1 AS named
  FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
 WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
   AND a.attnum > 0 AND NOT a.attisdropped
   AND format_type(a.atttypid, NULL) IN ('text', 'character varying', 'character', 'inet', 'cidr')
 ORDER BY 1, 2
"""

# The patterns keep versions, times and plain numbers away from the cast check.
IS_ADDRESS = r"""(length({v}) BETWEEN 3 AND 50
  AND ({v} ~ '^[0-9]{{1,3}}([.][0-9]{{1,3}}){{3}}(/[0-9]{{1,2}})?$'
       OR {v} ~ '^[0-9a-fA-F:.]*:[0-9a-fA-F:.]*:[0-9a-fA-F:.]*(/[0-9]{{1,3}})?$')
  AND pg_input_is_valid({v}, 'inet'))"""


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


async def overdue(conn) -> list[str]:
    out = []
    for rule in RULES + ELSEWHERE:
        n = await conn.fetchval(rule.overdue())
        if n:
            out.append(f"OVERDUE {rule.name}: {n} row(s) past {rule.days} days, emptied by {rule.by}")
    return out


async def unlisted(conn) -> tuple[int, list[str]]:
    rows = await conn.fetch(COLUMNS, NAMED_LIKE_AN_ADDRESS)
    present = {f"{r['t']}.{r['c']}" for r in rows}
    out = [f"MISSING {name}: listed in app/address_retention.py, not in the database"
           for name in sorted(LISTED - present)]
    for r in rows:
        name = f"{r['t']}.{r['c']}"
        if name in LISTED:
            continue
        if r["named"]:
            out.append(f"UNLISTED {name}: named like an address column")
            continue
        v = _ident(r["c"]) + "::text"
        hit = await conn.fetchrow(
            f"SELECT count(*) FILTER (WHERE {IS_ADDRESS.format(v=v)}) AS n, "  # nosec B608 - names from pg_catalog, quoted
            f"count(*) FILTER (WHERE {v} <> '') AS filled FROM public.{_ident(r['t'])}")
        if hit["n"] and hit["n"] * 2 >= hit["filled"]:
            out.append(f"UNLISTED {name}: {hit['n']} of {hit['filled']} value(s) are addresses")
    return len(rows), out


async def check(conn) -> list[str]:
    scanned, columns = await unlisted(conn)
    if not scanned:
        return ["UNREADABLE: no text column found, the catalogue read is broken"]
    if any(c.startswith("MISSING") for c in columns):
        return columns  # a rule on a missing column cannot be counted
    findings = await overdue(conn) + columns
    return findings or [f"ADDRESS COLUMNS OK: {scanned} text columns read, {len(LISTED)} listed"]


async def main() -> int:
    try:
        import asyncpg
        conn = await asyncpg.connect(
            user="moltstack", database=os.environ.get("DB_NAME", "moltstack"),
            server_settings={"default_transaction_read_only": "on", "timezone": "UTC"})
        try:
            lines = await check(conn)
        finally:
            await conn.close()
    except Exception as exc:  # noqa: BLE001 - any failure to read is the answer
        print(f"UNREADABLE: {type(exc).__name__}")
        return 2
    print("\n".join(lines))
    return 0 if lines[-1].startswith("ADDRESS COLUMNS OK") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
