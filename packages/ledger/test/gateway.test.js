'use strict';
// The gateway service: both ways in, the rows they give, enforce mode and the
// command line. Log mode's promise has its own file, gateway-log-never-blocks.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const { spawn, spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const { gateway } = require('../gateway');
const { FIELDS } = require('..');
const { startApp, request, tmpdir, readNdjson, memorySink, settle } = require('./helpers');
const { ledger } = require('..');
const f = require('./fixtures');
const live = require('../examples/gateway/lab/agent');

const CLI = path.join(__dirname, '..', 'cli.js');
const SLOW_WORKER = path.join(__dirname, 'slow-worker.js');

async function serve(options, calls) {
  const file = path.join(tmpdir(), 'ledger.ndjson');
  // 5 s: these tests are about the answers, not about the limit.
  const g = gateway(Object.assign({ sink: file, site: 'gw', jwks: live.JWKS, timeoutMs: 5000 }, options));
  const { port } = await g.listen(0);
  const answers = [];
  try {
    for (const [method, url, headers] of calls) answers.push(await request(port, method, url, headers));
  } finally {
    await g.close();
  }
  return { answers, rows: readNdjson(file), stats: g };
}

test('both ways in give the same row, field order included', async () => {
  const h = Object.assign({ 'user-agent': 'agent/1', 'x-real-ip': '203.0.113.77' },
    live.headers('POST', '/api/orders'));
  const { answers, rows } = await serve({}, [
    ['POST', '/ext-authz/api/orders?a=1', h],
    ['GET', '/auth-request', Object.assign({ 'x-original-method': 'POST', 'x-original-uri': '/api/orders?a=1' }, h)],
  ]);
  assert.deepEqual(answers.map((a) => a.status), [200, 200]);
  assert.equal(rows.length, 2);
  for (const r of rows) {
    assert.deepEqual(Object.keys(r), FIELDS);
    assert.equal(r.method, 'POST');
    assert.equal(r.path, '/api/orders');
    assert.equal(r.query_sha256, crypto.createHash('sha256').update('a=1').digest('hex'));
    assert.equal(r.ip_net, '203.0.113.0');
    assert.equal(r.id_level, 'moltrust');
    assert.equal(r.did, live.DID);
    assert.equal(r.reason, 'ok');
    assert.equal(r.status, null);
    assert.equal(r.ms, null);
  }
  const same = ({ id, ts, prev, ...rest }) => rest;
  assert.deepEqual(same(rows[0]), same(rows[1]));
});

test('the service and the middleware agree on a call', async () => {
  const h = { 'user-agent': 'agent/1', 'x-agent-did': 'did:moltrust:0000000000000000',
    'payment-signature': f.paymentSignature() };
  const sink = memorySink();
  const app = await startApp(ledger({ sink, site: 'gw', jwks: live.JWKS }));
  await request(app.port, 'GET', '/api/orders', h);
  await settle();
  await app.close();
  const { rows } = await serve({}, [
    ['GET', '/ext-authz/api/orders', Object.assign({ 'x-real-ip': '127.0.0.1' }, h)],
  ]);
  const same = ({ id, ts, ms, status, ...rest }) => rest;
  assert.deepEqual(same(rows[0]), same(sink.rows[0]));
});

test('no X-Real-IP: no ip_net, rather than the gateway\'s own', async () => {
  const { rows } = await serve({}, [['GET', '/ext-authz/x', {}]]);
  assert.equal(rows[0].ip_net, null);
});

test('X-Ledger-Id names the row', async () => {
  const file = path.join(tmpdir(), 'ledger.ndjson');
  const g = gateway({ sink: file, site: 'gw', jwks: live.JWKS });
  const { port } = await g.listen(0);
  const res = await fetch(`http://127.0.0.1:${port}/ext-authz/x`);
  await g.close();
  assert.match(res.headers.get('x-ledger-id'), /^[0-9A-HJKMNP-TV-Z]{26}$/);
  assert.equal(readNdjson(file)[0].id, res.headers.get('x-ledger-id'));
});

test('enforce: the decision is the answer, the row says the same', async () => {
  const good = live.headers('GET', '/x');
  const { answers, rows } = await serve({ mode: 'enforce', minScore: 50 }, [
    ['GET', '/ext-authz/x', good],
    ['GET', '/ext-authz/other', good], // proof made for another path
    ['GET', '/ext-authz/x', {}],
  ]);
  assert.deepEqual(answers.map((a) => a.status), [200, 403, 403]);
  assert.equal(answers[1].body.error, 'proof_invalid');
  assert.equal(answers[2].body.moltrustGate.reason, 'attestation_missing');
  assert.deepEqual(rows.map((r) => [r.decision, r.reason]),
    [['allow', 'ok'], ['deny', 'proof_invalid'], ['deny', 'attestation_missing']]);
});

test('enforce: over the limit, worker gone, unreadable request are all 403', async (t) => {
  const file = path.join(tmpdir(), 'ledger.ndjson');
  const g = gateway({ sink: file, site: 'gw', jwks: live.JWKS, mode: 'enforce', timeoutMs: 200,
    workerFile: SLOW_WORKER, restartDelayMs: 60000 });
  t.after(() => g.close());
  const { port } = await g.listen(0);
  const good = live.headers('GET', '/x');

  // Warm-up without a limit in the way: the first decision loads the crypto.
  const slow = await request(port, 'GET', '/ext-authz/x', Object.assign({ 'x-test-block-ms': '600' }, good));
  assert.equal(slow.status, 403, 'a valid caller, decided too late');
  assert.equal(slow.body.error, 'gate_timeout');
  assert.equal((await request(port, 'GET', '/', good)).status, 403);

  while ((await g.stats()).inFlight) await new Promise((r) => { setTimeout(r, 10); });
  const crash = await request(port, 'GET', '/ext-authz/x', Object.assign({ 'x-test-crash': '1' }, good));
  assert.equal(crash.status, 403);
  assert.equal(crash.body.error, 'gate_unavailable');
  assert.equal((await request(port, 'GET', '/ext-authz/x', good)).status, 403, 'no worker');
  const st = await g.stats();
  assert.deepEqual([st.passed, st.denied, st.timeouts, st.lost], [0, 4, 1, 2]);
});

test('enforce: a late decision does not turn the row into an allow', async () => {
  const file = path.join(tmpdir(), 'ledger.ndjson');
  const g = gateway({ sink: file, site: 'gw', jwks: live.JWKS, mode: 'enforce', timeoutMs: 100,
    workerFile: SLOW_WORKER });
  const { port } = await g.listen(0);
  await request(port, 'GET', '/ext-authz/x',
    Object.assign({ 'x-test-block-ms': '400' }, live.headers('GET', '/x')));
  await g.close();
  assert.deepEqual(readNdjson(file).map((r) => [r.decision, r.reason]), [['deny', 'gate_timeout']]);
});

test('options that make no ledger: listen rejects, nothing listens', async () => {
  await assert.rejects(gateway({ sink: 'x.ndjson', site: 's', jwks: '/does/not/exist.json' }).listen(0), /ENOENT/);
  await assert.rejects(gateway({ sink: 'x.ndjson', site: 's', jwks: live.JWKS, mode: 'maybe' }).listen(0), /mode/);
  assert.throws(() => gateway({ timeoutMs: 0 }), /timeoutMs/);
});

test('command line: serves, answers, writes the queue out on SIGTERM', async () => {
  const dir = tmpdir();
  const jwks = path.join(dir, 'jwks.json');
  const file = path.join(dir, 'ledger.ndjson');
  fs.writeFileSync(jwks, JSON.stringify(live.JWKS));
  const child = spawn(process.execPath,
    [CLI, 'serve', '--site', 'cli', '--jwks', jwks, '--ledger', file, '--port', '0']);
  const port = await new Promise((resolve, reject) => {
    let text = '';
    child.stderr.on('data', (c) => {
      text += c;
      const m = /on 127\.0\.0\.1:(\d+), limit 50 ms/.exec(text);
      if (m) resolve(Number(m[1]));
    });
    child.once('exit', () => reject(new Error(text)));
  });
  assert.equal((await request(port, 'GET', '/ext-authz/x', {})).status, 200);
  const code = new Promise((resolve) => { child.once('exit', resolve); });
  child.kill('SIGTERM');
  assert.equal(await code, 0);
  assert.deepEqual(readNdjson(file).map((r) => [r.site, r.path]), [['cli', '/x']]);
});

test('command line: wrong usage is 2, a key set that cannot be read is 1', () => {
  const run = (...args) => spawnSync(process.execPath, [CLI, ...args],
    { encoding: 'utf8', env: Object.assign({}, process.env, { MOLTRUST_LEDGER: '' }) });
  const full = ['serve', '--site', 's', '--ledger', path.join(tmpdir(), 'l.ndjson'), '--jwks', '/none.json'];
  assert.equal(run().status, 2);
  assert.equal(run('serve').status, 2);
  assert.equal(run('serve', '--site', 's', '--jwks', 'x').status, 2, 'no ledger');
  assert.equal(run(...full, '--timeout-ms', '0').status, 2);
  assert.equal(run(...full, '--mode', 'block').status, 2);
  assert.equal(run(...full, '--no-such-flag').status, 2);
  assert.equal(run(...full).status, 1);
  assert.equal(run('help').status, 0);
});
