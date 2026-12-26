-- The DIDs registered in the basic version (ops CHINA-BASIC-1226,
-- app/basic_version.py): POST /identity/register-pop with "anchor": "none".
--
-- A row means that no transaction is ever sent for this DID and that it has no
-- free calls. The choice is made once, at registration, and no route changes or
-- removes a row. `agents` belongs to postgres and takes no columns, so the
-- choice has its own table.
--
-- app/basic_version.py ensure_table runs this file at startup, so nobody has to
-- apply it by hand. Without the table the anchor batches fail and sign nothing.

CREATE TABLE IF NOT EXISTS basic_version_agents (
    did        text        PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now()
);
