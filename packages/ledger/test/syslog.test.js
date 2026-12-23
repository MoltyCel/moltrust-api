'use strict';
// LEDGER-SIEM-1221: the syslog sink against receivers written here, on
// loopback. The run against a real rsyslog is test/integration/rsyslog.js.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const dgram = require('node:dgram');
const dns = require('node:dns');
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');
const test = require('node:test');
const tls = require('node:tls');

const { ledger } = require('..');
const { toCef, toOcsf, syslogSink } = require('../siem');
const { row, FULL, HOSTILE_UA } = require('./siem-rows');
const { startApp, request, tmpdir, settle } = require('./helpers');

const V = JSON.parse(fs.readFileSync(path.join(__dirname, 'id-level-vectors.json'), 'utf8'));
const RFC5424 = /^<(\d{1,3})>1 (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z) ([\x21-\x7e]{1,255}) ([\x21-\x7e]{1,48}) ([\x21-\x7e]{1,128}) ([\x21-\x7e]{1,32}) - ([\s\S]*)$/;

async function until(check, what) {
  const end = Date.now() + 5000;
  while (!check()) {
    if (Date.now() > end) throw new Error(`timed out: ${what}`);
    await new Promise((r) => setTimeout(r, 10));
  }
}

/** Octet-counted frames out of a byte stream (RFC 6587 3.4.1). */
function unframe(buf) {
  const out = [];
  let i = 0;
  while (i < buf.length) {
    const sp = buf.indexOf(0x20, i);
    const len = sp === -1 ? NaN : Number(buf.subarray(i, sp).toString('ascii'));
    if (!Number.isInteger(len) || sp + 1 + len > buf.length) break;
    out.push(buf.subarray(sp + 1, sp + 1 + len).toString('utf8'));
    i = sp + 1 + len;
  }
  return out;
}

async function streamServer(create, port) {
  const state = { data: Buffer.alloc(0), sockets: new Set(), connections: 0 };
  const server = create((s) => {
    state.connections += 1;
    state.sockets.add(s);
    s.unref();
    s.on('data', (d) => { state.data = Buffer.concat([state.data, d]); });
    s.on('error', () => {});
    s.on('close', () => state.sockets.delete(s));
  });
  server.on('tlsClientError', () => { state.refused = (state.refused || 0) + 1; });
  await new Promise((r) => server.listen(port || 0, '127.0.0.1', r));
  server.unref(); // a failed assertion must not leave the process hanging
  state.port = server.address().port;
  state.close = () => new Promise((r) => {
    state.sockets.forEach((s) => s.destroy());
    server.close(r);
  });
  return state;
}

function selfSigned(dir, name) {
  const key = path.join(dir, `${name}.key`);
  const crt = path.join(dir, `${name}.crt`);
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2',
    '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1',
    '-keyout', key, '-out', crt], { stdio: 'ignore' });
  return { key: fs.readFileSync(key), cert: fs.readFileSync(crt) };
}

test('UDP: one RFC 5424 message per datagram, body is the CEF line', async () => {
  const got = [];
  const server = dgram.createSocket('udp4', (m) => got.push(m.toString('utf8')));
  await new Promise((r) => server.bind(0, '127.0.0.1', r));
  server.unref();
  const s = syslogSink({ host: '127.0.0.1', port: server.address().port, transport: 'udp', hostname: 'shop 1' });
  const rows = [FULL(), row({}), row({ decision: 'deny', mode: 'enforce', status: 403 })];
  rows.forEach((r) => s.write(r));
  await s.flush();
  await until(() => got.length === 3, 'three datagrams');
  got.forEach((m, i) => {
    const p = RFC5424.exec(m);
    assert.ok(p, m);
    assert.equal(Number(p[1]), 16 * 8 + [6, 5, 4][i]);
    assert.equal(p[2], rows[i].ts);
    assert.equal(p[3], 'shop1');
    assert.equal(p[4], 'moltrust-ledger');
    assert.equal(p[6], 'CEF');
    assert.equal(p[7], toCef(rows[i]));
  });
  assert.equal(s.stats().written, 3);
  assert.equal(s.stats().errors, 0);
  await s.close();
  server.close();
});

test('TCP: octet counting holds with multi-byte text, one connection, OCSF body', async () => {
  const srv = await streamServer(net.createServer);
  const s = syslogSink({ host: '127.0.0.1', port: srv.port, transport: 'tcp', format: 'ocsf' });
  const rows = [];
  for (let i = 0; i < 450; i += 1) rows.push(row({ ua: `${HOSTILE_UA} ${i}` }));
  rows.forEach((r) => s.write(r));
  await s.flush();
  s.write(rows[0]);
  await s.flush();
  await until(() => unframe(srv.data).length === 451, '451 frames');
  const bodies = unframe(srv.data).map((m) => JSON.parse(RFC5424.exec(m)[7]));
  assert.deepEqual(bodies[0], toOcsf(rows[0]));
  assert.deepEqual(bodies.slice(0, 450).map((e) => e.metadata.uid), rows.map((r) => r.id));
  assert.equal(srv.connections, 1);
  assert.equal(s.stats().written, 451);
  await s.close();
  await srv.close();
});

test('TCP, newline framing: a line per row, whatever the caller sent', async () => {
  const srv = await streamServer(net.createServer);
  const s = syslogSink({ host: '127.0.0.1', port: srv.port, transport: 'tcp', framing: 'newline' });
  const rows = [row({ ua: 'a\r\nb' }), row({ ua: HOSTILE_UA })];
  rows.forEach((r) => s.write(r));
  await s.close();
  await until(() => srv.data.toString('utf8').endsWith('\n'), 'data');
  const lines = srv.data.toString('utf8').split('\n');
  assert.equal(lines.pop(), '');
  assert.deepEqual(lines.map((l) => RFC5424.exec(l)[7]), rows.map(toCef));
  await srv.close();
});

test('TCP: a collector that restarts gets the rows after it is back', async () => {
  const first = await streamServer(net.createServer);
  const s = syslogSink({ host: '127.0.0.1', port: first.port, transport: 'tcp' });
  s.write(row({}));
  await s.flush();
  await until(() => unframe(first.data).length === 1, 'first row');
  await first.close();
  await new Promise((r) => setTimeout(r, 50));

  s.write(row({})); // nobody listens: lost and counted
  await s.flush();
  assert.equal(s.stats().errors, 1);

  const second = await streamServer(net.createServer, first.port);
  const after = row({});
  s.write(after);
  await s.flush();
  await until(() => unframe(second.data).length === 1, 'row after restart');
  assert.match(unframe(second.data)[0], new RegExp(`externalId=${after.id} `));
  assert.deepEqual({ written: s.stats().written, errors: s.stats().errors }, { written: 2, errors: 1 });
  await s.close();
  await second.close();
});

test('TLS: delivers to a collector whose certificate verifies, sends nothing to another', async () => {
  const dir = tmpdir();
  const good = selfSigned(dir, 'good');
  const other = selfSigned(dir, 'other');
  const srv = await streamServer((on) => tls.createServer(good, on));

  const s = syslogSink({ host: 'localhost', port: srv.port, transport: 'tls', ca: good.cert });
  s.write(FULL());
  await s.close();
  await until(() => unframe(srv.data).length === 1, 'row over TLS');
  assert.equal(s.stats().written, 1);

  for (const ca of [other.cert, undefined]) {
    const wrong = syslogSink({ host: 'localhost', port: srv.port, transport: 'tls', ca });
    wrong.write(FULL());
    await wrong.close();
    assert.equal(wrong.stats().errors, 1);
    assert.equal(wrong.stats().written, 0);
  }
  assert.equal(unframe(srv.data).length, 1);
  await srv.close();
  assert.throws(() => syslogSink({ host: 'h', transport: 'tls', rejectUnauthorized: false }), /cannot be switched off/);
});

test('log mode: an unreachable or stalled collector never touches the request', async () => {
  const stalled = await streamServer((on) => net.createServer({ pauseOnConnect: true }, on));
  const sinks = [
    syslogSink({ host: '127.0.0.1', port: 1, transport: 'tcp', timeoutMs: 200 }),
    syslogSink({ host: '127.0.0.1', port: 1, transport: 'tls', timeoutMs: 200 }),
    syslogSink({ host: 'collector.invalid', transport: 'udp', timeoutMs: 200 }),
    syslogSink({ host: '127.0.0.1', port: stalled.port, transport: 'tls', timeoutMs: 200 }),
  ];
  const mw = ledger({ sink: sinks, mode: 'log', site: 's', jwks: V.jwks, now: () => V.now_ms });
  const app = await startApp(mw);
  try {
    for (let i = 0; i < 10; i += 1) {
      const res = await request(app.port, 'GET', '/api/orders', {});
      assert.equal(res.status, 200);
    }
    await settle();
    await mw.close();
    assert.equal(app.reached.length, 10);
    assert.equal(mw.stats().sinkErrors, 40);
    assert.equal(mw.stats().pending, 0);
  } finally {
    await app.close();
    await stalled.close();
  }
});

test('UDP: a socket that cannot be bound costs its rows, not the sink', async () => {
  const got = [];
  const server = dgram.createSocket('udp4', (m) => got.push(m));
  await new Promise((r) => server.bind(0, '127.0.0.1', r));
  server.unref();
  const s = syslogSink({ host: '127.0.0.1', port: server.address().port, transport: 'udp', timeoutMs: 1000 });
  const { bind } = dgram.Socket.prototype;
  dgram.Socket.prototype.bind = function failing() {
    process.nextTick(() => this.emit('error', Object.assign(new Error('bind EMFILE'), { code: 'EMFILE' })));
    return this;
  };
  try {
    s.write(row({}));
    await s.flush();
  } finally {
    dgram.Socket.prototype.bind = bind;
  }
  assert.deepEqual(s.stats(), { written: 0, errors: 1, dropped: 0, pending: 0, lastError: 'EMFILE' });
  s.write(row({}));
  await s.flush();
  await until(() => got.length === 1, 'the row after the failure');
  assert.deepEqual(s.stats(), { written: 1, errors: 1, dropped: 0, pending: 0, lastError: null });
  await s.close();
  server.close();
});

test('UDP: a name with both address families goes to IPv4 unless told otherwise', async (t) => {
  const got = [];
  const server = dgram.createSocket('udp4', (m) => got.push(m));
  await new Promise((r) => server.bind(0, '127.0.0.1', r));
  server.unref();
  t.mock.method(dns.promises, 'lookup', async (host, opts) => [
    { address: '::1', family: 6 }, { address: '127.0.0.1', family: 4 },
  ].filter((a) => !opts.family || a.family === opts.family));
  const s = syslogSink({ host: 'collector.example', port: server.address().port, transport: 'udp' });
  s.write(row({}));
  await s.close();
  await until(() => got.length === 1, 'the row on IPv4');
  const six = syslogSink({ host: 'collector.example', port: server.address().port, transport: 'udp', family: 6 });
  six.write(row({}));
  await six.close();
  await new Promise((r) => setTimeout(r, 50));
  assert.equal(got.length, 1);
  server.close();
});

test('TCP: a connection the collector closed in good order is replaced without a pause', async () => {
  const srv = await streamServer(net.createServer);
  const s = syslogSink({ host: '127.0.0.1', port: srv.port, transport: 'tcp' });
  s.write(row({}));
  await s.flush();
  await until(() => unframe(srv.data).length === 1, 'first row');
  srv.sockets.forEach((c) => c.end());
  await new Promise((r) => setTimeout(r, 100));
  const before = Date.now();
  s.write(row({}));
  await s.flush();
  assert.ok(Date.now() - before < 500, `took ${Date.now() - before} ms`);
  await until(() => unframe(srv.data).length === 2, 'second row');
  assert.equal(srv.connections, 2);
  assert.equal(s.stats().errors, 0);
  await s.close();
  await srv.close();
});

test('options are checked when the sink is built', () => {
  assert.throws(() => syslogSink({ host: 'h', transport: 'tls', ca: 'ca.pem' }), /ca must be/);
  assert.throws(() => syslogSink({ host: 'h', transport: 'tls', cert: 'nope', key: 'nope' }));
  assert.throws(() => syslogSink({ host: 'h', transport: 'udp', family: 5 }), /family/);
  assert.throws(() => syslogSink({ transport: 'tcp' }), /host/);
  assert.throws(() => syslogSink({ host: 'h' }), /transport/);
  assert.throws(() => syslogSink({ host: 'h', transport: 'tcp', port: 0 }), /port/);
  assert.throws(() => syslogSink({ host: 'h', transport: 'tcp', facility: 24 }), /facility/);
  assert.throws(() => syslogSink({ host: 'h', transport: 'tcp', framing: 'x' }), /framing/);
  assert.throws(() => syslogSink({ host: 'h', transport: 'tcp', format: 'x' }), /format/);
});
