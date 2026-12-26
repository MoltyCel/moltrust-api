-- First key of a DID that was registered without one (ops ERSTSCHLUESSEL-1224).
--
-- `agents` is postgres-owned and cannot take a new column, so the time of entry
-- and the proof live beside it in a table this role owns. One row per DID: the
-- primary key is what makes the entry a one-time step, also after somebody
-- cleared agents.public_key_hex by hand.
--
-- app.main.ensure_first_key_table creates the same table at startup; this file
-- is the record of it and the form to apply by hand.

CREATE TABLE IF NOT EXISTS agent_first_key (
    did            varchar PRIMARY KEY,
    public_key_hex varchar(64) NOT NULL,
    added_at       timestamptz NOT NULL DEFAULT now(),
    challenge      text NOT NULL,
    signature      text NOT NULL
);

COMMENT ON TABLE agent_first_key IS
  'First Ed25519 key of a DID registered without one, with its proof. Role-owned side table; agents is postgres-owned.';
