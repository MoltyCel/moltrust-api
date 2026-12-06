-- Change subscriptions for an agent's own DID (ops ADOPT-1-WATCH, adoption
-- analysis 2026-12-06, proposal 1).
--
-- Two callers, llmrt-agent/1.0 and a Python-urllib client, read the same own
-- DID publicly every day for 28 to 31 days. This lets a registered agent ask
-- to be told instead: trust score, credentials and revocation status of the
-- DID its API key is bound to, by HTTPS webhook or by polling.
--
-- Three tables, all role-owned (agents is postgres-owned and takes no column):
--   agent_watch_subscriptions  one row per subscription; webhook_url NULL
--                              means poll only. The HMAC secret is Fernet
--                              ciphertext (app/agent_watch.py), never clear.
--   agent_watch_state          the last observed value per DID and kind. A
--                              change is a difference against this row.
--   agent_watch_changes        every change observed, old and new value. The
--                              poll endpoint and the webhook read the same rows.
--
-- Idempotent. Apply by hand before the deploy that ships app/agent_watch.py:
--   psql -h localhost -U moltstack -d moltstack -f <this file>

CREATE TABLE IF NOT EXISTS agent_watch_subscriptions (
    id                   text PRIMARY KEY
                         DEFAULT ('sub_' || encode(gen_random_bytes(8), 'hex')),
    did                  varchar(128) NOT NULL,
    webhook_url          text,
    secret_enc           bytea,
    kinds                text[] NOT NULL
                         DEFAULT ARRAY['trust_score', 'credential', 'revocation'],
    active               boolean NOT NULL DEFAULT true,
    created_at           timestamptz NOT NULL DEFAULT now(),
    -- delivery cursor: the highest agent_watch_changes.id this subscription
    -- has finished with (delivered, or given up after the retries)
    delivered_through    bigint NOT NULL DEFAULT 0,
    head_attempts        integer NOT NULL DEFAULT 0,
    consecutive_failures integer NOT NULL DEFAULT 0,
    last_delivery_at     timestamptz,
    last_delivery_status text,
    disabled_at          timestamptz,
    disabled_reason      text,
    CHECK ((webhook_url IS NULL) = (secret_enc IS NULL)),
    CHECK (kinds <@ ARRAY['trust_score', 'credential', 'revocation']
           AND cardinality(kinds) > 0)
);

CREATE INDEX IF NOT EXISTS agent_watch_subscriptions_did_idx
    ON agent_watch_subscriptions (did);

CREATE TABLE IF NOT EXISTS agent_watch_state (
    did          varchar(128) NOT NULL,
    kind         text NOT NULL CHECK (kind IN ('trust_score', 'credential', 'revocation')),
    subject      text NOT NULL DEFAULT '',
    value        jsonb,
    observed_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (did, kind, subject)
);

CREATE TABLE IF NOT EXISTS agent_watch_changes (
    id           bigserial PRIMARY KEY,
    did          varchar(128) NOT NULL,
    kind         text NOT NULL CHECK (kind IN ('trust_score', 'credential', 'revocation')),
    subject      text NOT NULL DEFAULT '',
    old_value    jsonb,
    new_value    jsonb,
    observed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS agent_watch_changes_did_idx
    ON agent_watch_changes (did, observed_at);

COMMENT ON TABLE agent_watch_subscriptions IS
  'Change subscriptions, own DID only (ops ADOPT-1-WATCH). secret_enc is Fernet ciphertext.';
COMMENT ON TABLE agent_watch_state IS
  'Last observed value per watched DID, kind and subject (credential id, else empty).';
COMMENT ON TABLE agent_watch_changes IS
  'Observed changes, old and new value. Read by GET /caep/changes and the webhook delivery.';
