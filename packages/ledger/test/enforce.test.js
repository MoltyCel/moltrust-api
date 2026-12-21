'use strict';
// Acceptance criterion 3 (LEDGER-CORE-1221): log mode lets every request
// through; enforce mode answers like requireMolTrust from @moltrust/x402.
// The comparison runs both middlewares over the same requests and compares
// status and body byte for byte.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { requireMolTrust } = require('@moltrust/x402');

const { ledger } = require('..');
const { startApp, request, memorySink, settle } = require('./helpers');
const f = require('./fixtures');

const V = JSON.parse(fs.readFileSync(path.join(__dirname, 'id-level-vectors.json'), 'utf8'));

// requireMolTrust takes no clock, so the comparison runs at the real time with
// headers made for it: fresh timestamp, the attestation's own validity window
// is an hour around the pinned clock, so re-sign one for now.
function liveCases() {
  const crypto = require('node:crypto');
  const { bindingString } = require('@moltrust/x402');
  const b64 = (b) => Buffer.from(b).toString('base64url');
  const nowMs = Date.now();
  const token = (o) => {
    const payload = {
      v: 2, did: f.DID,
      public_key: Buffer.from(f.agent.pub.export({ format: 'jwk' }).x, 'base64url').toString('hex'),
      trust_score: o && o.withheld ? null : (o && o.score !== undefined ? o.score : 75),
      withheld: Boolean(o && o.withheld),
      credential_types: ['AgentTrustCredential'],
      computed_at: new Date(nowMs).toISOString(),
      valid_until: new Date(nowMs + 600000).toISOString(),
      policy_version: 'phase2',
    };
    const h = b64(JSON.stringify({ alg: 'EdDSA', typ: 'JWT', kid: f.KID }));
    const p = b64(JSON.stringify(payload));
    return `${h}.${p}.${b64(crypto.sign(null, Buffer.from(`${h}.${p}`), f.registry.priv))}`;
  };
  const signed = (tok, signer) => {
    const ts = String(Math.floor(nowMs / 1000));
    return {
      'x-moltrust-attestation': tok, 'x-moltrust-timestamp': ts,
      'x-moltrust-proof': b64(crypto.sign(null,
        bindingString('GET', '/api/orders', f.DID, ts), signer || f.agent.priv)),
    };
  };
  return [
    ['no headers', {}],
    ['claimed DID only', { 'x-agent-did': 'did:moltrust:0000000000000000' }],
    ['payment only', { 'payment-signature': f.paymentSignature() }],
    ['attestation without proof', { 'x-moltrust-attestation': token() }],
    ['garbage attestation', { 'x-moltrust-attestation': 'x.y.z', 'x-moltrust-proof': 'a',
      'x-moltrust-timestamp': '1' }],
    ['valid caller', signed(token())],
    ['score below minimum', signed(token({ score: 10 }))],
    ['withheld score', signed(token({ withheld: true }))],
    ['proof from another key', signed(token(), f.impostor.priv)],
  ];
}

const GATE = { minScore: 50 };

test('enforce answers exactly like requireMolTrust, request by request', async () => {
  const sink = memorySink();
  const ours = await startApp(ledger(Object.assign({ sink, mode: 'enforce', site: 's', jwks: f.JWKS }, GATE)));
  const theirs = await startApp(requireMolTrust(Object.assign({ jwks: f.JWKS, autoRegister: false }, GATE)));
  try {
    const cases = liveCases();
    let denied = 0;
    for (const [name, headers] of cases) {
      const a = await request(ours.port, 'GET', '/api/orders', headers);
      const b = await request(theirs.port, 'GET', '/api/orders', headers);
      assert.equal(a.status, b.status, `${name}: status`);
      assert.deepEqual(a.body, b.body, `${name}: body`);
      if (a.status === 403) denied += 1;
    }
    // Both kinds occurred, so the comparison compared something.
    assert.ok(denied > 0 && denied < cases.length, `denied ${denied} of ${cases.length}`);
    assert.equal(ours.reached.length, theirs.reached.length);
    await settle();
    assert.equal(sink.rows.length, cases.length, 'a row for every request, allowed or denied');
  } finally {
    await ours.close();
    await theirs.close();
  }
});

test('enforce passes onDeny the same decision and block as requireMolTrust', async () => {
  const seen = [];
  const onDeny = (req, res, decision, block) => {
    seen.push({ decision, block });
    res.status(402).json({ mine: true });
  };
  const ours = await startApp(ledger({ sink: memorySink(), mode: 'enforce', site: 's', jwks: f.JWKS, onDeny }));
  const theirs = await startApp(requireMolTrust({ jwks: f.JWKS, autoRegister: false, onDeny }));
  try {
    const a = await request(ours.port, 'GET', '/api/orders', {});
    const b = await request(theirs.port, 'GET', '/api/orders', {});
    assert.equal(a.status, 402);
    assert.equal(b.status, 402);
    assert.deepEqual(seen[0], seen[1]);
    assert.equal(seen[0].block.invite, undefined, 'no registration invite from the ledger');
  } finally {
    await ours.close();
    await theirs.close();
  }
});

test('log mode lets every vector through, including those enforce denies', async () => {
  const sink = memorySink();
  const app = await startApp(ledger({ sink, site: 's', jwks: V.jwks, now: () => V.now_ms }));
  try {
    for (const v of V.vectors) {
      const res = await request(app.port, 'GET', V.path, v.headers);
      assert.equal(res.status, 200, v.name);
    }
    assert.equal(app.reached.length, V.vectors.length);
    await settle();
    assert.ok(sink.rows.every((r) => r.mode === 'log' && r.decision === 'pass'));
    assert.ok(V.vectors.some((v) => v.enforce.status === 403), 'the vectors include denials');
  } finally {
    await app.close();
  }
});

test('log is the default mode', async () => {
  const sink = memorySink();
  const app = await startApp(ledger({ sink, site: 's', jwks: f.JWKS }));
  try {
    assert.equal((await request(app.port, 'GET', '/x', {})).status, 200);
    await settle();
    assert.equal(sink.rows[0].mode, 'log');
  } finally {
    await app.close();
  }
});
