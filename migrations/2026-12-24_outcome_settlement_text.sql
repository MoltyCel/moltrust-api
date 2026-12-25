-- The winner of a market can be a team name ("Arizona Diamondbacks"); VARCHAR(10)
-- held "Yes" and "No" only (ops DEFEKT-OUTCOME-TRACKER-1223, 2026-12-24).
-- agents/outcome_tracker.py ensure_outcome_column() runs the same statement in its
-- first writing run, so nobody has to apply this by hand.
ALTER TABLE outcome_records ALTER COLUMN settlement_outcome TYPE TEXT;
