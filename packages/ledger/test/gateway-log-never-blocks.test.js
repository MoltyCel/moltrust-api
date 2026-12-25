'use strict';
// Invariant c-ledger-log-never-blocks, gateway half (acceptance criterion 3 of
// LEDGER-GATEWAY-1221): in log mode the service answers 200 to everything,
// within the limit whatever the check does, and counts what went over it.
//
// Runs daily next to log-never-blocks.test.js, on a server with other work to
// do. Where time matters the check blocks for BLOCK_MS and the answer has
// ANSWER_MS: far apart, so that a busy machine does not turn this red.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');
const test = require('node:test');

const { gateway } = require('../gateway');
const { request, tmpdir, readNdjson } = require('./helpers');
const f = require('./fixtures');

const SLOW_WORKER = path.join(__dirname, 'slow-worker.js');
const BLOCK_MS = 3000;
const ANSWER_MS = 1000;

async function start(t, options) {
  const file = path.join(tmpdir(), 'ledger.ndjson');
  const g = gateway(Object.assign({ sink: file, site: 'gw', jwks: f.JWKS, workerFile: SLOW_WORKER,
    restartDelayMs: 50 }, options));
  const { port } = await g.listen(0);
  let closed = false;
  const close = async () => { if (!closed) { closed = true; await g.close(); } };
  t.after(close);
  return { g, port, file, close };
}

const asked = (uri, extra) => Object.assign(
  { 'x-original-method': 'GET', 'x-original-uri': uri, 'x-real-ip': '203.0.113.77' }, extra,
);

function raw(port, bytes) {
  return new Promise((resolve, reject) => {
    const s = net.connect(port, '127.0.0.1', () => s.write(bytes));
    const chunks = [];
    s.on('data', (c) => chunks.push(c));
    s.on('end', () => resolve(Buffer.concat(chunks).toString('latin1')));
    s.on('error', reject);
  });
}

async function until(what, condition) {
  const end = Date.now() + 10000;
  while (!(await condition())) {
    if (Date.now() > end) throw new Error(`timed out waiting for ${what}`);
    await new Promise((r) => { setTimeout(r, 20); });
  }
}

test('a check over the limit: answered 200 meanwhile, counted, row still written', async (t) => {
  const { g, port, file, close } = await start(t, { timeoutMs: 50 });
  const before = Date.now();
  const res = await request(port, 'GET', '/auth-request', asked('/slow', { 'x-test-block-ms': String(BLOCK_MS) }));
  const second = await request(port, 'GET', '/auth-request', asked('/behind-it'));
  const took = Date.now() - before;
  assert.equal(res.status, 200);
  assert.equal(second.status, 200);
  assert.ok(took < ANSWER_MS, `both answered after ${took} ms, while the check blocks for ${BLOCK_MS}`);
  await until('the counter', async () => (await g.stats()).timeouts === 2);
  await until('the check to end', async () => (await g.stats()).inFlight === 0);
  await close();
  assert.deepEqual(readNdjson(file).map((r) => [r.path, r.decision, r.reason]), [
    ['/slow', 'pass', 'attestation_missing'],
    ['/behind-it', 'pass', 'attestation_missing'],
  ]);
});

test('a worker that dies: answered 200 without a check, lost calls counted, then rows again', async (t) => {
  const { g, port, file, close } = await start(t, { restartDelayMs: 500 });
  assert.equal((await request(port, 'GET', '/auth-request', asked('/crash', { 'x-test-crash': '1' }))).status, 200);
  await until('the worker to be gone', async () => (await request(port, 'GET', '/healthz')).status === 503);
  assert.equal((await request(port, 'GET', '/auth-request', asked('/while-down'))).status, 200);
  await until('a new worker', async () => (await request(port, 'GET', '/healthz')).status === 200);
  assert.equal((await request(port, 'GET', '/auth-request', asked('/after'))).status, 200);
  await until('the check', async () => (await g.stats()).inFlight === 0);
  const st = await g.stats();
  assert.equal(st.lost, 2);
  assert.equal(st.workerRestarts, 1);
  await close();
  assert.deepEqual(readNdjson(file).map((r) => r.path), ['/after']);
});

test('more checks in flight than allowed: answered 200, counted as lost', async (t) => {
  const { g, port } = await start(t, { maxPending: 1 });
  await request(port, 'GET', '/auth-request', asked('/a', { 'x-test-block-ms': '500' }));
  assert.equal((await request(port, 'GET', '/auth-request', asked('/b'))).status, 200);
  assert.equal((await g.stats()).lost, 1);
});

test('requests that name no call, or are not HTTP a parser accepts: 200, counted, no row', async (t) => {
  const { g, port, file, close } = await start(t);
  assert.equal((await request(port, 'GET', '/', {})).status, 200);
  assert.equal((await request(port, 'GET', '/auth-request', {})).status, 200, 'headers not configured');
  assert.match(await raw(port, 'GET /auth-request HTTP/1.1\r\nHost: x\r\nX-A: a\u0001b\r\n\r\n'), /^HTTP\/1\.1 200 /);
  assert.match(await raw(port, 'CONNECT a:1 HTTP/1.1\r\nHost: a\r\n\r\n'), /^HTTP\/1\.1 200 /);
  const st = await g.stats();
  assert.equal(st.unrecognised, 3);
  assert.equal(st.unparsed, 1);
  assert.equal(st.denied, 0);
  await close();
  assert.deepEqual(readNdjson(file), []);
});

test('hostile headers and a sink that cannot write: 200, the lost row is counted', async (t) => {
  const { g, port } = await start(t, { sink: path.join(tmpdir(), 'missing', 'ledger.ndjson') });
  const cases = [
    {},
    { 'x-moltrust-attestation': 'a.b.c', 'x-moltrust-proof': '!!', 'x-moltrust-timestamp': 'x' },
    { 'payment-signature': '%%%not-base64%%%' },
    { 'x-moltrust-attestation': 'a'.repeat(60 * 1024) }, // what Envoy lets through
    { 'x-real-ip': 'not an address' },
    { expect: 'something' },
  ];
  for (const extra of cases) {
    const res = await request(port, 'GET', '/auth-request', asked('/x', extra));
    assert.equal(res.status, 200, JSON.stringify(extra).slice(0, 80));
  }
  // `ledger` is null when the worker does not answer in time, as on a busy runner.
  await until('the sink to fail', async () => (await g.stats()).ledger?.sinkErrors === cases.length);
});

test('silence probe: a healthy service writes one row per call and counts nothing', async (t) => {
  const { g, port, file, close } = await start(t, { timeoutMs: 5000 });
  for (let i = 0; i < 20; i += 1) {
    assert.equal((await request(port, 'GET', '/auth-request', asked(`/n/${i}`))).status, 200);
  }
  await until('the checks', async () => (await g.stats()).inFlight === 0);
  const st = await g.stats();
  assert.deepEqual([st.passed, st.denied, st.timeouts, st.unrecognised, st.unparsed, st.lost, st.workerRestarts],
    [20, 0, 0, 0, 0, 0, 0]);
  assert.equal(st.ledger.sinkErrors + st.ledger.gateErrors + st.ledger.rowErrors, 0);
  await close();
  assert.equal(readNdjson(file).length, 20);
  assert.ok(fs.statSync(file).size > 0);
});
