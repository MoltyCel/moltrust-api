'use strict';
// Acceptance criterion 4 (LEDGER-CORE-1221): autoRegister is fixed off, and no
// request through the ledger makes a network call to api.moltrust.ch.
//
// The opt-outs a host might have set are removed first, CI included: with CI
// set, @moltrust/x402 would not register anyway and the test would pass for
// the wrong reason. Every outbound route Node has is watched: fetch,
// http(s).request/get, net.connect and DNS lookups. The control at the end
// builds the bare gate with the same environment and must be seen calling
// api.moltrust.ch, which shows the watch works. It runs last because the
// package registers at most once per process.

delete process.env.CI;
delete process.env.MOLTRUST_NO_AUTO_REGISTER;

const assert = require('node:assert/strict');
const dns = require('node:dns');
const http = require('node:http');
const https = require('node:https');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');
const test = require('node:test');

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'moltrust-ledger-net-'));
process.env.MOLTRUST_IDENTITY_FILE = path.join(tmp, 'x402-identity.json');

const calls = [];
const record = (via, target) => calls.push({ via, target: String(target) });

globalThis.fetch = async (url) => {
  record('fetch', url && url.href ? url.href : url);
  throw new Error('network disabled in this test');
};
for (const [name, mod] of [['http', http], ['https', https]]) {
  for (const fn of ['request', 'get']) {
    const orig = mod[fn];
    mod[fn] = function watched(...args) {
      const a = args[0];
      const host = typeof a === 'string' || a instanceof URL ? new URL(a).host : (a && (a.host || a.hostname));
      record(`${name}.${fn}`, host);
      return orig.apply(this, args);
    };
  }
}
const origConnect = net.Socket.prototype.connect;
net.Socket.prototype.connect = function watched(...args) {
  // http calls connect with Node's normalized form, [options, callback].
  const a = Array.isArray(args[0]) ? args[0][0] : args[0];
  record('net.connect', a && typeof a === 'object' ? (a.host || a.path || a.port) : a);
  return origConnect.apply(this, args);
};
const origLookup = dns.lookup;
dns.lookup = function watched(host, ...rest) {
  record('dns.lookup', host);
  return origLookup.call(this, host, ...rest);
};

const { gateFor } = require('@moltrust/x402');
const { ledger } = require('..');
const { startApp, request, memorySink } = require('./helpers');
const f = require('./fixtures');

const moltrust = (c) => /moltrust\.ch/i.test(c.target);
const outbound = (c) => !/^(127\.0\.0\.1|localhost(:\d+)?|\d+|127\.0\.0\.1:\d+)$/.test(c.target);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

test('autoRegister: true is refused', () => {
  assert.throws(() => ledger({ sink: memorySink(), site: 's', jwks: f.JWKS, autoRegister: true }),
    /autoRegister cannot be switched on/);
});

test('ledger in both modes, no opt-out in the environment: no call to api.moltrust.ch', async () => {
  for (const mode of ['log', 'enforce']) {
    // operatorDid deliberately absent: it would disable registration by itself.
    const app = await startApp(ledger({ sink: memorySink(), mode, site: 's', jwks: f.JWKS }));
    try {
      for (const headers of [{}, f.moltrustHeaders('GET', '/api/orders'),
        { 'x-agent-did': 'did:moltrust:0000000000000000' }]) {
        await request(app.port, 'GET', '/api/orders', headers);
      }
    } finally {
      await app.close();
    }
  }
  // Registration would start on setImmediate after the first decision.
  await wait(200);
  assert.deepEqual(calls.filter(moltrust), [], 'no call to api.moltrust.ch');
  assert.deepEqual(calls.filter(outbound), [], 'no outbound call at all');
  assert.equal(fs.existsSync(process.env.MOLTRUST_IDENTITY_FILE), false, 'no identity written');
});

test('control: the bare gate with the same environment does call api.moltrust.ch', async () => {
  const decide = gateFor({ jwks: f.JWKS });
  decide('GET', '/api/orders', {});
  await wait(200);
  assert.ok(calls.some(moltrust), `the watch sees registration: ${JSON.stringify(calls)}`);
});
