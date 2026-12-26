// Both 403 answers of requireScore name a registration that exists (ops
// FIX-MPP-REGISTER-LINK-1223). Up to 1.0.5 they named
// https://moltrust.ch/register, a page that answers 404. That the address is a
// POST route of the API is checked by scripts/check_register_urls.py.
const test = require('node:test');
const assert = require('node:assert');
const mpp = require('../index');

const REGISTER_URL = 'https://api.moltrust.ch/identity/register-pop';
const WALLET = '0x742d35Cc6634C0532925a3b844Bc9e7595f8fE00';

async function denial(headers, score) {
  const original = mpp.getScore;
  mpp.getScore = async () => score;
  const r = { code: null, body: null };
  r.status = (c) => { r.code = c; return r; };
  r.json = (b) => { r.body = b; return r; };
  try {
    await mpp.requireScore({ minScore: 60 })({ headers }, r, () => assert.fail('was let through'));
  } finally {
    mpp.getScore = original;
  }
  assert.strictEqual(r.code, 403);
  return r.body;
}

test('a credential without a wallet is sent to the registration', async () => {
  const body = await denial({}, 90);
  assert.strictEqual(body.reason, 'no_wallet_in_mpp_credential');
  assert.strictEqual(body.register, REGISTER_URL);
});

test('a wallet with too low a score is sent to the registration', async () => {
  const cred = { challenge: {}, payload: {}, source: 'did:pkh:eip155:4217:' + WALLET };
  const authorization = 'Payment ' + Buffer.from(JSON.stringify(cred)).toString('base64');
  const body = await denial({ authorization }, 10);
  assert.strictEqual(body.error, 'trust_score_insufficient');
  assert.strictEqual(body.register, REGISTER_URL);
});
