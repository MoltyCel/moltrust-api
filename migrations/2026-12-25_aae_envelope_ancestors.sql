-- The ancestors a delegated AAE was accepted with (ops FIX-AAE-ELTERNWIDERRUF-1224).
--
-- POST /vc/aae/evaluate asks for the revocation status of every ancestor. The signed
-- bytes of the stored envelope name only the id of the parent, so the place to ask is
-- kept from the submit: a list of {aae_id, issuer_did, subject_did, revocation_check},
-- parent first. aae_envelopes is append-only, hence a table beside it. A delegated
-- envelope without a row here is denied.
--
-- app/enforcement/envelope_store.py ensure_ancestors_table creates the same table at
-- startup, so nobody has to apply this by hand.

CREATE TABLE IF NOT EXISTS aae_envelope_ancestors (
    aae_ref     varchar(100) PRIMARY KEY,
    ancestors   jsonb        NOT NULL CHECK (jsonb_typeof(ancestors) = 'array'),
    recorded_at timestamptz  NOT NULL DEFAULT now()
);
