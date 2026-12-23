'use strict';
// Row helpers and option checks.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const test = require('node:test');

const { ledger, ipNet, ulid, FIELDS } = require('..');
const f = require('./fixtures');

test('ip_net cuts IPv4 to /24 and IPv6 to /64, never returns a raw address', () => {
  assert.equal(ipNet('203.0.113.77'), '203.0.113.0');
  assert.equal(ipNet('::ffff:203.0.113.77'), '203.0.113.0');
  assert.equal(ipNet('2001:db8:1:2:3:4:5:6'), '2001:db8:1:2::');
  assert.equal(ipNet('2001:db8::1'), '2001:db8:0:0::');
  assert.equal(ipNet('::1'), '0:0:0:0::');
  assert.equal(ipNet('fe80::1%en0'), 'fe80:0:0:0::');
  assert.equal(ipNet('[2001:db8:aa:bb::9]'), '2001:db8:aa:bb::');
  assert.equal(ipNet('not an ip'), null);
  assert.equal(ipNet(''), null);
});

test('ulid is 26 Crockford characters and sorts by time', () => {
  const a = ulid(f.NOW_MS);
  const b = ulid(f.NOW_MS + 1);
  assert.match(a, /^[0-9A-HJKMNP-TV-Z]{26}$/);
  assert.ok(a.slice(0, 10) < b.slice(0, 10));
  assert.notEqual(ulid(f.NOW_MS), ulid(f.NOW_MS), 'random part differs');
});

test('schema v1 has the fields of the specification, in order', () => {
  assert.deepEqual(FIELDS, [
    'v', 'ts', 'id', 'method', 'path', 'query_sha256', 'status', 'ms', 'ip_net', 'ua',
    'id_level', 'did', 'trust_score', 'credential_types', 'signer', 'payer', 'amount',
    'asset', 'claimed_did_sha256', 'decision', 'reason', 'mode', 'prev', 'site',
  ]);
});

test('options are checked when the middleware is built, not on a request', () => {
  const base = { sink: { write() {} }, site: 's', jwks: f.JWKS };
  assert.throws(() => ledger(Object.assign({}, base, { mode: 'block' })), /mode must be/);
  assert.throws(() => ledger(Object.assign({}, base, { site: ' ' })), /site is required/);
  assert.throws(() => ledger(Object.assign({}, base, { jwks: undefined })), /jwks is required/);
  assert.throws(() => ledger(Object.assign({}, base, { sink: 42 })), /sink must be/);
  assert.throws(() => ledger(Object.assign({}, base, { jwks: { keys: [] } })), /JWKS has no keys/);
  assert.equal(typeof ledger(base), 'function');
});
