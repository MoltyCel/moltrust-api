-- caep_events: allow the event types app/main.py raises.
--
-- The CHECK from 2026-05-09_caep_events.sql names four types. The routes for
-- agent class, revocation, reinstatement, key rotation and SPIFFE binding
-- raise six more. The list below is app/caep.py EVENT_TYPES;
-- tests/test_caep_emitters.py keeps the two equal.
--
-- Idempotent: drops the named constraint if present and adds it again. Runs
-- as the table owner (moltstack), no superuser needed. Existing rows are all
-- trust_score_change and pass the new check.

BEGIN;

ALTER TABLE caep_events DROP CONSTRAINT IF EXISTS caep_events_event_type_check;
ALTER TABLE caep_events ADD CONSTRAINT caep_events_event_type_check CHECK (event_type IN (
    'trust_score_change',
    'flag_added',
    'flag_removed',
    'did_revoked',
    'agent_class_changed',
    'agent_revoked',
    'agent_unrevoked',
    'key_rotated',
    'spiffe_bound',
    'spiffe_unbound'
));

COMMIT;
