-- One row per call of a priced route that was charged or carries an
-- Idempotency-Key (ops FIX-API-WIEDERHOLUNG-1225, app/paid_calls.py).
--
-- Until 25.12.2026 a charge was only a ledger row. If the answer was lost, the
-- same request sent again was run and charged a second time, and a charge whose
-- call never ran stayed. credit_transactions is append-only, so the outcome of
-- a charge is kept beside it.
--
--   state  open     charged or claimed, no outcome yet
--          done     the handler returned; `answer` holds what it returned
--          void     refused, failed or never run; a charge was given back
--          unknown  a writing handler was started and never came back
--
-- idem_hash is a digest over caller, route and Idempotency-Key; answer is
-- encrypted under a key derived from the same three, which are not stored.
-- idem_hash, fingerprint and answer are erased after 24 hours, the rest stays
-- with the ledger row it explains.
--
-- app/paid_calls.py ensure_table runs this file at startup, so nobody has to
-- apply it by hand.

CREATE TABLE IF NOT EXISTS credit_calls (
    call_id     uuid        PRIMARY KEY,
    did         text,
    ref         text        NOT NULL,
    cost        bigint      NOT NULL DEFAULT 0,
    charge_tx   bigint      UNIQUE,
    refund_tx   bigint      UNIQUE,
    state       text        NOT NULL DEFAULT 'open'
                CHECK (state IN ('open', 'done', 'void', 'unknown')),
    runner      text        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    started_at  timestamptz,
    closed_at   timestamptz,
    idem_hash   text,
    fingerprint text,
    answer      bytea
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_credit_calls_idem
    ON credit_calls (idem_hash) WHERE idem_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_credit_calls_open
    ON credit_calls (created_at) WHERE state = 'open';
CREATE INDEX IF NOT EXISTS idx_credit_calls_kept
    ON credit_calls (created_at) WHERE idem_hash IS NOT NULL;
