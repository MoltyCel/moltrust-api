'use strict';
/**
 * The row schema. In a file of its own so the command line tool can read a
 * ledger without loading the gate.
 */

const SCHEMA_VERSION = 1;

// The row, field by field and in this order. Every key is present in every
// row, null where it does not apply, so a CSV export or a SQLite table has one
// shape. Order is part of the schema: a port (L9) that writes the same keys in
// another order does not produce the same bytes.
const FIELDS = [
  'v', 'ts', 'id', 'method', 'path', 'query_sha256', 'status', 'ms', 'ip_net', 'ua',
  'id_level', 'did', 'trust_score', 'credential_types', 'signer', 'payer', 'amount',
  'asset', 'claimed_did_sha256', 'decision', 'reason', 'mode', 'prev', 'site',
];

module.exports = { FIELDS, SCHEMA_VERSION };
