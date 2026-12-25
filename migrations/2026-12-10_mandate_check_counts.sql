-- Counters for POST /mandate-check (ops MANDAT-CHECK-1209, criterion 5).
--
-- One row per day, register source and outcome. Every call is counted, including
-- calls for a source the endpoint does not read (Handelsregister) and calls that
-- fail, so demand per source is measurable. Counts only: no identifier, no key,
-- no envelope content.
--
-- Idempotent, role-owned. Apply by hand before the deploy that ships
-- app/mandate_check_routes.py:
--   psql -h localhost -U moltstack -d moltstack -f <this file>

CREATE TABLE IF NOT EXISTS mandate_check_counts (
    day     date    NOT NULL,
    source  text    NOT NULL CHECK (source IN ('zefix', 'handelsregister', 'unknown')),
    outcome text    NOT NULL CHECK (outcome IN ('deviations', 'no_deviations', 'not_found',
                                                'source_unavailable', 'bad_request')),
    n       integer NOT NULL DEFAULT 0,
    PRIMARY KEY (day, source, outcome)
);

-- Example query (the same one GET /mandate-check/counts runs):
--   SELECT source, outcome, sum(n) FROM mandate_check_counts
--    WHERE day > current_date - 30 GROUP BY source, outcome ORDER BY 1, 2;
