'use strict';
// Data protection defaults (LEDGER-DATENSCHUTZ-1221, criterion 3; section 2.9
// of the inbound-ledger spec): what a request carries in clear and must not
// reach the disk. Looks at every byte in the ledger's directory, so a column,
// a journal or a rotated file cannot be forgotten.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const http = require('node:http');
const path = require('node:path');
const test = require('node:test');
const express = require('express');

const { ledger, FIELDS } = require('..');
const { tmpdir, settle } = require('./helpers');
const { stored, bytes } = require('./book');
const f = require('./fixtures');

const IPV4 = '198.51.100.77';
const IPV6 = '2001:db8:aa:bb:1234:5678:9abc:def0';
const SECRETS = {
  query: 'email=jane.doe%40example.org&token=q-secret-1',
  'query value': 'jane.doe',
  'claimed DID': 'did:web:jane.example',
  authorization: 'bearer-secret-2',
  cookie: 'cookie-secret-3',
  'other header': 'header-secret-4',
  body: 'body-secret-5',
  'IPv4 address': IPV4,
  'IPv6 address': IPV6,
  'IPv6 host part': '1234:5678',
  'end of a long User-Agent': 'ua-secret-6',
};

function send(port, from, headers) {
  return new Promise((resolve, reject) => {
    const req = http.request({
      host: '127.0.0.1',
      port,
      method: 'POST',
      path: `/api/orders?${SECRETS.query}`,
      headers: Object.assign({
        'x-forwarded-for': from,
        'x-agent-did': SECRETS['claimed DID'],
        cookie: `sid=${SECRETS.cookie}`,
        'x-api-key': SECRETS['other header'],
        referer: `https://shop.example/?${SECRETS.query}`,
        'content-type': 'text/plain',
        'user-agent': `agent/1 ${'x'.repeat(300)}${SECRETS['end of a long User-Agent']}`,
      }, headers),
    }, (res) => { res.resume(); res.on('end', () => resolve(res.statusCode)); });
    req.on('error', reject);
    req.end(SECRETS.body);
  });
}

for (const name of ['ledger.ndjson', 'ledger.db']) {
  for (const mode of ['log', 'enforce']) {
    test(`${name}, mode ${mode}: no raw address, query, DID, header or body on disk`, async () => {
      const file = path.join(tmpdir(), name);
      const mw = ledger({ sink: file, mode, site: 'shop', jwks: f.JWKS, now: () => f.NOW_MS });
      const app = express();
      app.set('trust proxy', true); // req.ip is then the full address of the caller
      const seen = [];
      app.use((req, res, next) => { seen.push(req.ip); next(); });
      app.use(mw);
      app.use((req, res) => res.json({ ok: true }));
      const server = await new Promise((r) => { const s = app.listen(0, '127.0.0.1', () => r(s)); });
      const { port } = server.address();
      try {
        await send(port, IPV4, { authorization: `Bearer ${SECRETS.authorization}` });
        await send(port, IPV6, { 'x-agent-did': '', authorization: `Bearer ${SECRETS['claimed DID']}` });
        await send(port, `::ffff:${IPV4}`, { 'payment-signature': f.paymentSignature() });
        await settle();
        await mw.flush();

        const raw = bytes(file);
        assert.deepEqual(seen, [IPV4, IPV6, `::ffff:${IPV4}`], 'the app did see the addresses');
        for (const [what, value] of Object.entries(SECRETS)) {
          assert.ok(!raw.includes(value), `${what} is on disk`);
        }
        assert.ok(!raw.includes(f.paymentSignature().slice(0, 40)), 'payment header is on disk');

        // What is there instead: the shortened values of section 2.9.
        const rows = await stored(file);
        assert.deepEqual(rows.map((r) => r.ip_net), ['198.51.100.0', '2001:db8:aa:bb::', '198.51.100.0']);
        for (const r of rows) {
          assert.deepEqual(Object.keys(r).filter((k) => k !== 'chain'), FIELDS, 'no field beyond the schema');
          assert.equal(r.path, '/api/orders');
          assert.match(r.query_sha256, /^[0-9a-f]{64}$/);
          assert.match(r.claimed_did_sha256, /^[0-9a-f]{64}$/);
          assert.equal(r.ua.length, 300);
        }
      } finally {
        await new Promise((r) => { server.close(r); });
        await mw.close();
      }
    });
  }
}
