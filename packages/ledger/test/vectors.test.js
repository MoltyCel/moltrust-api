'use strict';
// Acceptance criterion 5 (LEDGER-CORE-1221): the five id_level values, replayed
// from test/id-level-vectors.json through Express, in both modes and both
// file sinks.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { DatabaseSync } = require('node:sqlite');

const { ledger, FIELDS, ID_LEVELS } = require('..');
const { startApp, request, tmpdir, readNdjson, settle } = require('./helpers');

const VECTOR_FILE = path.join(__dirname, 'id-level-vectors.json');
const V = JSON.parse(fs.readFileSync(VECTOR_FILE, 'utf8'));
const now = () => V.now_ms;

test('the vector file is what make-vectors.js produces', () => {
  const fresh = execFileSync(process.execPath, [path.join(__dirname, 'make-vectors.js')], {
    encoding: 'utf8',
  });
  assert.equal(fresh, fs.readFileSync(VECTOR_FILE, 'utf8'));
});

test('the vectors cover all five id_level values', () => {
  const levels = new Set(V.vectors.map((v) => v.expected.id_level));
  assert.deepEqual([...levels].sort(), [...ID_LEVELS].sort());
});

function checkRow(row, v, mode, site, first) {
  assert.deepEqual(Object.keys(row), FIELDS, `${v.name}: field order`);
  assert.equal(row.v, 1);
  assert.equal(row.method, V.method);
  assert.equal(row.path, V.path);
  assert.equal(row.query_sha256, null);
  assert.equal(row.ip_net, '127.0.0.0');
  assert.equal(row.ua, v.headers['user-agent']);
  assert.equal(row.mode, mode);
  assert.equal(row.site, site);
  // The value of `prev` is the subject of chain.test.js.
  if (first) assert.equal(row.prev, null);
  else assert.match(row.prev, /^[0-9a-f]{64}$/);
  assert.match(row.id, /^[0-9A-HJKMNP-TV-Z]{26}$/);
  assert.equal(row.ts, new Date(V.now_ms).toISOString());
  assert.equal(typeof row.ms, 'number');
  for (const [k, want] of Object.entries(v.expected)) {
    assert.deepEqual(row[k], want, `${v.name}: ${k}`);
  }
}

test('log mode, NDJSON sink: every vector passes with status 200 and its row', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  const mw = ledger({ sink: file, mode: 'log', site: 'vectors', jwks: V.jwks, now });
  const app = await startApp(mw);
  try {
    for (const v of V.vectors) {
      const res = await request(app.port, V.method, V.path, v.headers);
      assert.equal(res.status, 200, v.name);
    }
    await settle();
    await mw.flush();
    const rows = readNdjson(file);
    assert.equal(rows.length, V.vectors.length);
    V.vectors.forEach((v, i) => {
      checkRow(rows[i], v, 'log', 'vectors', i === 0);
      assert.equal(rows[i].status, 200);
      assert.equal(rows[i].decision, 'pass');
    });
    assert.equal(app.reached.length, V.vectors.length);
    assert.equal(mw.stats().sinkErrors, 0);
  } finally {
    await app.close();
  }
});

test('enforce mode, SQLite sink: allow and deny as the vectors say, one row each', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.db');
  const mw = ledger({ sink: file, mode: 'enforce', site: 'vectors-enforce', jwks: V.jwks, now });
  const app = await startApp(mw);
  try {
    for (const v of V.vectors) {
      const res = await request(app.port, V.method, V.path, v.headers);
      assert.equal(res.status, v.enforce.status, v.name);
    }
    await settle();
    await mw.close();
    const db = new DatabaseSync(file, { readOnly: true });
    const rows = db.prepare('SELECT * FROM ledger ORDER BY rowid').all();
    db.close();
    assert.equal(rows.length, V.vectors.length);
    V.vectors.forEach((v, i) => {
      const row = Object.assign({}, rows[i]);
      row.credential_types = row.credential_types === null ? null : JSON.parse(row.credential_types);
      const ordered = {};
      for (const k of FIELDS) ordered[k] = row[k];
      checkRow(ordered, v, 'enforce', 'vectors-enforce', i === 0);
      assert.equal(ordered.status, v.enforce.status, v.name);
      assert.equal(ordered.decision, v.enforce.decision, v.name);
    });
    const allowed = V.vectors.filter((v) => v.enforce.status === 200).length;
    assert.equal(app.reached.length, allowed);
  } finally {
    await app.close();
  }
});
