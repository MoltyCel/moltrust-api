// The wallet that requireScore scores must be the wallet mppx binds to the
// payment. mppx binds only the credential `source`; `payload.address` and a
// top-level `from` are not verified by mppx, so they must not name a wallet.
// getScore must read trust_score when the API returns one.
const test = require('node:test');
const assert = require('node:assert');
const https = require('node:https');
const { EventEmitter } = require('node:events');
const mpp = require('../index');

const PAYER = '0x742d35Cc6634C0532925a3b844Bc9e7595f8fE00';
const NAMED = '0x2222222222222222222222222222222222222222';

function header(cred) {
  const full = { challenge: { id: 't', intent: 'charge', method: 'tempo', realm: 't.example', request: {} }, ...cred };
  return 'Payment ' + Buffer.from(JSON.stringify(full)).toString('base64url');
}

function res() {
  const r = { code: null, body: null };
  r.status = (c) => { r.code = c; return r; };
  r.json = (b) => { r.body = b; return r; };
  return r;
}

async function gate(cred, score, options = { minScore: 30 }) {
  const original = mpp.getScore;
  const asked = [];
  mpp.getScore = async (w) => { asked.push(w); return score; };
  try {
    const rq = { headers: { authorization: header(cred) } };
    const r = res();
    let passed = false;
    await mpp.requireScore(options)(rq, r, () => { passed = true; });
    return { passed, r, rq, asked };
  } finally {
    mpp.getScore = original;
  }
}

// Replays a /wallet body through the real getScore, without network.
async function scoreFor(wallet, body) {
  const original = https.get;
  https.get = (url, cb) => {
    assert.strictEqual(String(url), 'https://api.moltrust.ch/wallet/' + wallet);
    const r = new EventEmitter();
    process.nextTick(() => { cb(r); r.emit('data', JSON.stringify(body)); r.emit('end'); });
    return new EventEmitter();
  };
  try {
    return await mpp.getScore(wallet);
  } finally {
    https.get = original;
  }
}

test('payload.address alone names no wallet and is denied', async () => {
  const cred = { payload: { hash: '0x' + 'ab'.repeat(32), type: 'hash', address: NAMED } };
  assert.strictEqual(mpp.extractWalletFromMPP({ headers: { authorization: header(cred) } }), null);
  const { passed, r, asked } = await gate(cred, 90);
  assert.strictEqual(passed, false);
  assert.strictEqual(r.code, 403);
  assert.strictEqual(r.body.reason, 'no_wallet_in_mpp_credential');
  assert.deepStrictEqual(asked, []);
});

test('top-level from alone names no wallet and is denied', async () => {
  const cred = { payload: { hash: '0x' + 'ab'.repeat(32), type: 'hash' }, from: NAMED };
  assert.strictEqual(mpp.extractWalletFromMPP({ headers: { authorization: header(cred) } }), null);
  const { passed, r, asked } = await gate(cred, 90);
  assert.strictEqual(passed, false);
  assert.strictEqual(r.code, 403);
  assert.strictEqual(r.body.reason, 'no_wallet_in_mpp_credential');
  assert.deepStrictEqual(asked, []);
});

test('source is used, and wins over payload.address and from', async () => {
  const cred = {
    payload: { hash: '0x' + 'ab'.repeat(32), type: 'hash', address: NAMED },
    from: NAMED,
    source: 'did:pkh:eip155:4217:' + PAYER,
  };
  assert.strictEqual(mpp.extractWalletFromMPP({ headers: { authorization: header(cred) } }), PAYER);
  const { asked } = await gate(cred, 90);
  assert.deepStrictEqual(asked, [PAYER]);
});

test('a valid source with a sufficient score still passes', async () => {
  const { passed, r, rq } = await gate({ payload: { signature: '0x12', type: 'transaction' }, source: 'did:pkh:eip155:4217:' + PAYER }, 60);
  assert.strictEqual(passed, true);
  assert.strictEqual(r.code, null);
  assert.deepStrictEqual(rq.moltrust, { wallet: PAYER, score: 60, protocol: 'mpp' });
});

test('trust_score is preferred over shadow_score', async () => {
  const w = '0x3000000000000000000000000000000000000001';
  assert.strictEqual(await scoreFor(w, { found: true, shadow_score: 38, trust_score: 5 }), 5);
});

test('trust_score 0 counts as 0', async () => {
  const w = '0x3000000000000000000000000000000000000002';
  assert.strictEqual(await scoreFor(w, { found: true, shadow_score: 38, trust_score: 0 }), 0);
});

test('trust_score null falls back to shadow_score', async () => {
  const w = '0x3000000000000000000000000000000000000003';
  assert.strictEqual(await scoreFor(w, { found: true, shadow_score: 31, trust_score: null }), 31);
});

// /wallet answers a wallet whose DID is revoked with trust_score null,
// grade REVOKED and revoked {at, reason}; its shadow_score must not stand in.
test('a wallet of a revoked DID scores 0, not its shadow_score', async () => {
  const w = '0x3000000000000000000000000000000000000005';
  const body = { found: true, shadow_score: 38, trust_score: null, grade: 'REVOKED',
    revoked: { at: '2026-12-01T00:00:00Z', reason: 'key_compromise' }, verified: false };
  assert.strictEqual(await scoreFor(w, body), 0);
});

test('grade REVOKED alone is enough', async () => {
  const w = '0x3000000000000000000000000000000000000006';
  assert.strictEqual(await scoreFor(w, { found: true, shadow_score: 38, trust_score: null, grade: 'REVOKED' }), 0);
});

test('an unknown wallet scores 0', async () => {
  const w = '0x3000000000000000000000000000000000000004';
  assert.strictEqual(await scoreFor(w, { wallet: w, found: false }), 0);
});
