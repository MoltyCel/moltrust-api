-- Daily summary per DID (ops ADOPT-DATA-90 K4, 2026-12-06).
--
-- request_log keeps 30 days (agents/retention_cleanup.py). An adoption review
-- needs 90 days and more per agent, so scripts/usage_did_rollup.py folds each
-- complete day into this table before the detail is pruned. 400 days of
-- retention, pruned by the same script.
--
-- authenticated = true: the call carried an API key that resolved to this DID
--   (request_log.agent_did is only ever set on that path, app/main.py
--   credit middleware).
-- authenticated = false: no key resolved, and the DID stands in the path
--   (for example GET /identity/verify/did:moltrust:...).
--
-- Idempotent. Applied by hand before the first run, like every migration here
-- (deploy.sh does not run migrations).
CREATE TABLE IF NOT EXISTS usage_daily_dids (
    day             date        NOT NULL,
    did             text        NOT NULL,
    endpoint_prefix text        NOT NULL,
    status_class    text        NOT NULL,
    authenticated   boolean     NOT NULL,
    calls           bigint      NOT NULL,
    rolled_up_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (day, did, endpoint_prefix, status_class, authenticated)
);

CREATE INDEX IF NOT EXISTS usage_daily_dids_did_idx ON usage_daily_dids (did, day);

COMMENT ON TABLE usage_daily_dids IS
  'Calls per day, DID, endpoint prefix and status class; 400 days (ops ADOPT-DATA-90).';
