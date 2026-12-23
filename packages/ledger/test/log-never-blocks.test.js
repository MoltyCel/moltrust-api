'use strict';
// Invariant c-ledger-log-never-blocks (docs/invariants), acceptance criterion 2
// of LEDGER-CORE-1221: in log mode the ledger never stops, delays or changes a
// request. A sink that cannot write counts the lost rows; the request still
// gets the handler's answer.
//
// The invariant runs this file daily against the deployed checkout. Keep it
// free of anything outside node:*, express and the two packages.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const { ledger } = require('..');
const { startApp, request, tmpdir, readNdjson, memorySink, settle } = require('./helpers');
const f = require('./fixtures');

const isRoot = typeof process.getuid === 'function' && process.getuid() === 0;
const now = () => f.NOW_MS;

// Requests that exercise every branch of row building, including hostile ones.
const REQUESTS = [
  ['anonymous', {}],
  ['valid MolTrust caller', f.moltrustHeaders('GET', '/api/orders')],
  ['garbage attestation', { 'x-moltrust-attestation': 'a.b.c', 'x-moltrust-proof': '!!',
    'x-moltrust-timestamp': 'yesterday' }],
  ['attestation without proof', { 'x-moltrust-attestation': f.attestation() }],
  ['payment header not base64', { 'payment-signature': '%%%not-base64%%%' }],
  ['payment header JSON array', { 'x-payment': Buffer.from('[1,2]').toString('base64') }],
  ['signature input without keyid', { signature: 'x', 'signature-input': 'sig1=()' }],
  ['huge user agent', { 'user-agent': '='.repeat(7000) }],
  ['handler answers 500', { 'x-test-status': '500' }],
  ['handler answers 404', { 'x-test-status': '404' }],
];

async function runAll(mw) {
  const app = await startApp(mw);
  try {
    for (const [name, headers] of REQUESTS) {
      const want = Number(headers['x-test-status'] || 200);
      const res = await request(app.port, 'GET', '/api/orders?q=1', headers);
      assert.equal(res.status, want, `${name}: status`);
      assert.equal(res.body.ok, true, `${name}: the handler answered`);
    }
    assert.equal(app.reached.length, REQUESTS.length, 'every request reached the handler');
    await settle();
    await mw.flush();
  } finally {
    await app.close();
  }
}

test('read-only NDJSON file: every request goes through, lost rows are counted', async (t) => {
  if (isRoot) {
    t.skip('root ignores file modes; the directory and missing-path cases below still run');
    return;
  }
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  fs.writeFileSync(file, '');
  fs.chmodSync(file, 0o444);
  const mw = ledger({ sink: file, mode: 'log', site: 'readonly', jwks: f.JWKS, now });
  await runAll(mw);
  assert.equal(fs.readFileSync(file, 'utf8'), '', 'nothing was written');
  const st = mw.stats();
  assert.equal(st.rows, REQUESTS.length);
  assert.equal(st.sinkErrors, REQUESTS.length, 'each lost row is counted');
});

test('read-only SQLite file: every request goes through, lost rows are counted', async (t) => {
  if (isRoot) {
    t.skip('root ignores file modes');
    return;
  }
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.db');
  // A valid, empty database the ledger may read but not write.
  const { DatabaseSync } = require('node:sqlite');
  const db = new DatabaseSync(file);
  db.exec('CREATE TABLE t (x)');
  db.close();
  fs.chmodSync(file, 0o444);
  const mw = ledger({ sink: file, mode: 'log', site: 'readonly-db', jwks: f.JWKS, now });
  await runAll(mw);
  await mw.close();
  const st = mw.stats();
  assert.equal(st.rows, REQUESTS.length);
  assert.equal(st.sinkErrors, REQUESTS.length);
});

test('sink path is a directory, and a path under a missing directory: requests go through', async () => {
  const dir = tmpdir();
  const asDir = path.join(dir, 'is-a-dir.ndjson');
  fs.mkdirSync(asDir);
  const missing = path.join(dir, 'missing', 'deeper', 'ledger.ndjson');
  const mw = ledger({ sink: [asDir, missing], mode: 'log', site: 'dirs', jwks: f.JWKS, now });
  await runAll(mw);
  const st = mw.stats();
  assert.equal(st.sinkErrors, 2 * REQUESTS.length);
});

test('a sink that throws on write: requests go through, errors are counted', async () => {
  const mw = ledger({
    sink: { write() { throw new Error('disk on fire'); } },
    mode: 'log', site: 'throws', jwks: f.JWKS, now,
  });
  await runAll(mw);
  assert.equal(mw.stats().sinkErrors, REQUESTS.length);
});

test('a clock that throws: decisions and rows fail, requests still go through', async () => {
  // A stand-in for a bug anywhere in the ledger's own code on the request path.
  const mw = ledger({
    sink: memorySink(), mode: 'log', site: 'bad-clock', jwks: f.JWKS,
    now: () => { throw new Error('clock gone'); },
  });
  await runAll(mw);
  const st = mw.stats();
  assert.equal(st.gateErrors, REQUESTS.length);
  assert.equal(st.rowErrors, REQUESTS.length);
});

test('silence probe: a writable sink gets one row per request and counts no error', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  const mw = ledger({ sink: file, mode: 'log', site: 'writable', jwks: f.JWKS, now });
  await runAll(mw);
  const rows = readNdjson(file);
  assert.equal(rows.length, REQUESTS.length);
  assert.deepEqual(rows.map((r) => r.decision), REQUESTS.map(() => 'pass'));
  assert.deepEqual(rows.map((r) => r.status),
    REQUESTS.map(([, h]) => Number(h['x-test-status'] || 200)));
  assert.equal(rows[7].ua.length, 300, 'user agent clipped');
  assert.equal(rows[0].query_sha256.length, 64, 'query kept as a hash only');
  assert.equal(mw.stats().sinkErrors, 0);
});
