-- 2026-11-29_fantasy_lineups_settled_by.sql
-- Who wrote the settle result of a fantasy lineup.
--
-- The settle fields (actual_score, rank, total_entries, prize_usd,
-- percentile, settled_at) are written once by app/fantasy.py:settle_lineup,
-- whose UPDATE only matches a row with settled_at IS NULL. settled_by records
-- the DID of the API key that made that write. Nullable: rows settled before
-- this column existed stay NULL and are not backfilled, and a key with no
-- agent behind it has no DID to record.
--
-- app/fantasy.py runs the same ALTER at startup (ensure_fantasy_table), so a
-- deploy before this file is applied does not break the settle route.
--
-- If the app role cannot ALTER this table, use the side table at the end of
-- this file instead (commented out), keyed by commitment_hash, and have
-- settle_lineup write into it in the same transaction.
--
-- Idempotent. Apply by hand before the deploy that ships the settle change:
--   psql -h localhost -U moltstack -d moltstack \
--        -f migrations/2026-11-29_fantasy_lineups_settled_by.sql

BEGIN;

ALTER TABLE fantasy_lineups ADD COLUMN IF NOT EXISTS settled_by TEXT;

COMMIT;

-- Side-table form, only for a database where the ALTER above is refused:
--
-- CREATE TABLE IF NOT EXISTS fantasy_lineup_settlements (
--     commitment_hash TEXT PRIMARY KEY,
--     settled_by      TEXT,
--     settled_at      TIMESTAMPTZ NOT NULL DEFAULT now()
-- );
