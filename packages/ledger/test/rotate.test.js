'use strict';
// NDJSON rotation by size and by day (LEDGER-CSV-1221, criterion 3).

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { Writable } = require('node:stream');

const { ledger, ndjsonSink } = require('..');
const { exportCsv } = require('../export');
const { startApp, request, tmpdir, readNdjson, settle } = require('./helpers');
const { parseCsv } = require('./csv');
const f = require('./fixtures');

const isRoot = typeof process.getuid === 'function' && process.getuid() === 0;

const row = (ts, id) => ({ v: 1, ts, id, ua: 'x'.repeat(100) });
// Without the lock file next to the ledger (lock.js).
const ledgerFiles = (dir) => fs.readdirSync(dir).filter((n) => !n.endsWith('.lock')).sort();
const ids = (file) => readNdjson(file).map((r) => r.id);

async function exportedIds(file, from, to) {
  let text = '';
  const out = new Writable({ write(c, _e, cb) { text += c; cb(); } });
  const res = await exportCsv({ ledger: file, from, to, out });
  assert.equal(res.unreadable, 0);
  const [header, ...records] = parseCsv(text);
  return records.map((r) => r[header.indexOf('id')]);
}

test('by day: requests on two UTC days end up in two files', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  const midnight = Date.UTC(2026, 11, 22);
  let clock = midnight - 1000;
  const mw = ledger({ sink: file, site: 's', jwks: f.JWKS, now: () => clock });
  const app = await startApp(mw);
  try {
    await request(app.port, 'GET', '/before', {});
    await settle();
    clock = midnight;
    await request(app.port, 'GET', '/after', {});
    await settle();
    await mw.close();
  } finally {
    await app.close();
  }
  assert.deepEqual(ledgerFiles(dir), ['ledger.2026-12-21.0001.ndjson', 'ledger.ndjson']);
  assert.deepEqual(readNdjson(path.join(dir, 'ledger.2026-12-21.0001.ndjson')).map((r) => r.path), ['/before']);
  assert.deepEqual(readNdjson(file).map((r) => r.path), ['/after']);
  assert.equal(mw.stats().rotateErrors, 0);
});

test('by day: a batch over midnight is split, and a restart remembers the day of the file', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  const first = ndjsonSink(file);
  first.write(row('2026-12-20T23:59:59.000Z', 'a'));
  first.write(row('2026-12-21T00:00:00.000Z', 'b'));
  await first.close();
  assert.deepEqual(ids(path.join(dir, 'ledger.2026-12-20.0001.ndjson')), ['a']);
  const second = ndjsonSink(file); // a new process on the same file
  second.write(row('2026-12-21T09:00:00.000Z', 'c'));
  await second.flush();
  assert.deepEqual(ids(file), ['b', 'c'], 'same day: appended');
  second.write(row('2026-12-22T00:00:01.000Z', 'd'));
  await second.flush();
  second.write(row('2026-12-21T23:59:59.000Z', 'e'));
  await second.close();
  assert.deepEqual(ids(path.join(dir, 'ledger.2026-12-21.0001.ndjson')), ['b', 'c']);
  assert.deepEqual(ids(file), ['d', 'e'], 'a clock set back does not rotate');
});

test('by size: no file grows beyond maxBytes, every row is kept once and in order', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  const maxBytes = 2000;
  const sink = ndjsonSink(file, { rotate: { maxBytes, daily: false } });
  const want = [];
  for (let i = 0; i < 200; i += 1) {
    const id = String(i).padStart(4, '0');
    want.push(id);
    sink.write(row('2026-12-21T10:00:00.000Z', id));
    if (i % 7 === 0) await sink.flush();
  }
  await sink.close();
  const names = ledgerFiles(dir);
  assert.ok(names.length > 10, `${names.length} files`);
  for (const n of names) assert.ok(fs.statSync(path.join(dir, n)).size <= maxBytes, n);
  assert.equal(sink.stats().written, 200);
  // The export reads all files, in order, as one ledger.
  assert.deepEqual(await exportedIds(file, '2026-12-21', '2026-12-21'), want);
});

test('a row larger than maxBytes is written, alone in its file', async () => {
  const file = path.join(tmpdir(), 'ledger.ndjson');
  const sink = ndjsonSink(file, { rotate: { maxBytes: 10 } });
  for (const id of ['a', 'b', 'c']) sink.write(row('2026-12-21T10:00:00.000Z', id));
  await sink.close();
  assert.equal(ledgerFiles(path.dirname(file)).length, 3);
  assert.deepEqual(await exportedIds(file, '2026-12-21', '2026-12-21'), ['a', 'b', 'c']);
});

test('an existing rotated file is never overwritten', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  const old = path.join(dir, 'ledger.2026-12-20.0001.ndjson');
  fs.writeFileSync(old, 'mine\n');
  const sink = ndjsonSink(file);
  sink.write(row('2026-12-20T10:00:00.000Z', 'a'));
  sink.write(row('2026-12-21T10:00:00.000Z', 'b'));
  await sink.close();
  assert.equal(fs.readFileSync(old, 'utf8'), 'mine\n');
  assert.deepEqual(ids(path.join(dir, 'ledger.2026-12-20.0002.ndjson')), ['a']);
});

test('rotation that cannot rename: requests go through, rows stay, the failure is counted', async (t) => {
  if (isRoot) {
    t.skip('root ignores file modes');
    return;
  }
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  const mw = ledger({
    sink: { type: 'ndjson', path: file, rotate: { maxBytes: 1 } },
    site: 's',
    jwks: f.JWKS,
    now: () => f.NOW_MS,
  });
  const app = await startApp(mw);
  try {
    assert.equal((await request(app.port, 'GET', '/1', {})).status, 200);
    await settle();
    await mw.flush();
    fs.chmodSync(dir, 0o555);
    for (const p of ['/2', '/3']) assert.equal((await request(app.port, 'GET', p, {})).status, 200);
    await settle();
    await mw.flush();
  } finally {
    fs.chmodSync(dir, 0o755);
    await app.close();
  }
  assert.deepEqual(readNdjson(file).map((r) => r.path), ['/1', '/2', '/3']);
  const st = mw.stats();
  assert.equal(st.sinkErrors, 0);
  assert.ok(st.rotateErrors >= 1);
});

test('several processes on one file: no row lost, none twice', async () => {
  const file = path.join(tmpdir(), 'ledger.ndjson');
  const script = `
    const { ndjsonSink } = require(${JSON.stringify(path.join(__dirname, '..', 'sinks.js'))});
    const s = ndjsonSink(${JSON.stringify(file)}, { rotate: { maxBytes: 1500 } });
    (async () => {
      for (let i = 0; i < 300; i += 1) {
        s.write({ v: 1, ts: '2026-12-21T10:00:00.000Z', id: process.argv[1] + '-' + i });
        await s.flush();
      }
      if (s.stats().errors) process.exit(1);
    })();`;
  const codes = await Promise.all(['p', 'q', 'r', 's'].map((name) => new Promise((resolve) => {
    spawn(process.execPath, ['-e', script, name], { stdio: 'inherit' }).on('exit', resolve);
  })));
  assert.deepEqual(codes, [0, 0, 0, 0]);
  const got = await exportedIds(file, '2026-12-21', '2026-12-21');
  assert.equal(got.length, 1200);
  assert.equal(new Set(got).size, 1200);
});

test('rotate: false keeps one file; wrong options are refused when the sink is built', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  const sink = ndjsonSink(file, { rotate: false });
  sink.write(row('2026-12-20T10:00:00.000Z', 'a'));
  sink.write(row('2026-12-21T10:00:00.000Z', 'b'));
  await sink.close();
  assert.deepEqual(ledgerFiles(dir), ['ledger.ndjson']);
  for (const rotate of [true, null, { maxBytes: 0 }, { maxBytes: '1MB' }, { daily: 1 }, { maxbytes: 5 }]) {
    assert.throws(() => ndjsonSink(file, { rotate }), TypeError, JSON.stringify(rotate));
  }
});
