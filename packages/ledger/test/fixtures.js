'use strict';
/**
 * Keys, clock and request headers for the ledger tests.
 *
 * Same construction as packages/x402/test/make-fixtures.js: Ed25519 keys from
 * constant seeds and a pinned clock, so every signature is byte-identical on
 * every run and the vectors never expire. No key here belongs to anyone.
 */

const crypto = require('crypto');
const { bindingString } = require('@moltrust/x402');

const b64 = (b) => Buffer.from(b).toString('base64url');

function keyFromSeed(byte) {
  const der = Buffer.concat([
    Buffer.from('302e020100300506032b657004220420', 'hex'),
    Buffer.alloc(32, byte),
  ]);
  const priv = crypto.createPrivateKey({ key: der, format: 'der', type: 'pkcs8' });
  return { priv, pub: crypto.createPublicKey(priv) };
}

const registry = keyFromSeed(0x41);
const agent = keyFromSeed(0x42);
const impostor = keyFromSeed(0x43);

const KID = 'ledger-test-registry';
const DID = 'did:moltrust:00000000000000a1';
const agentHex = Buffer.from(agent.pub.export({ format: 'jwk' }).x, 'base64url').toString('hex');

const JWKS = {
  keys: [{
    kty: 'OKP', crv: 'Ed25519', kid: KID,
    x: registry.pub.export({ format: 'jwk' }).x, use: 'sig', alg: 'EdDSA',
  }],
};

const NOW_MS = Date.UTC(2026, 11, 21, 12, 0, 0);
const NOW_S = Math.floor(NOW_MS / 1000);

function attestation(o) {
  const opts = Object.assign({
    trustScore: 75, withheld: false, credentialTypes: ['AgentTrustCredential'],
  }, o || {});
  const payload = {
    v: 2,
    did: DID,
    public_key: agentHex,
    trust_score: opts.trustScore,
    withheld: opts.withheld,
    credential_types: opts.credentialTypes.slice().sort(),
    computed_at: new Date(NOW_MS).toISOString(),
    valid_until: new Date(NOW_MS + 3600 * 1000).toISOString(),
    policy_version: 'phase2',
  };
  const h = b64(JSON.stringify({ alg: 'EdDSA', typ: 'JWT', kid: KID }));
  const p = b64(JSON.stringify(payload));
  return `${h}.${p}.${b64(crypto.sign(null, Buffer.from(`${h}.${p}`, 'ascii'), registry.priv))}`;
}

/** MolTrust gate headers for `method path`, signed by `signer` (default: the agent). */
function moltrustHeaders(method, path, o) {
  const opts = Object.assign({ token: attestation(), signer: agent.priv }, o || {});
  const ts = String(NOW_S);
  return {
    'x-moltrust-attestation': opts.token,
    'x-moltrust-timestamp': ts,
    'x-moltrust-proof': b64(crypto.sign(null, bindingString(method, path, DID, ts), opts.signer)),
  };
}

const PAYER = '0x1111111111111111111111111111111111111111';
const PAY_TO = '0x2222222222222222222222222222222222222222';
const USDC_BASE = '0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913';

/** An x402 v2 PAYMENT-SIGNATURE value. Read by the ledger, never settled. */
function paymentSignature() {
  const payload = {
    x402Version: 2,
    accepted: {
      scheme: 'exact', network: 'eip155:8453', asset: USDC_BASE,
      amount: '10000', payTo: PAY_TO, maxTimeoutSeconds: 60,
    },
    resource: { url: 'https://shop.example/api/orders' },
    payload: {
      signature: `0x${'ab'.repeat(65)}`,
      authorization: {
        from: PAYER, to: PAY_TO, value: '10000',
        validAfter: '0', validBefore: String(NOW_S + 600), nonce: `0x${'cd'.repeat(32)}`,
      },
    },
  };
  return Buffer.from(JSON.stringify(payload), 'utf8').toString('base64');
}

module.exports = {
  DID, JWKS, KID, NOW_MS, NOW_S, PAYER, PAY_TO, USDC_BASE,
  agent, impostor, registry, attestation, moltrustHeaders, paymentSignature,
};
