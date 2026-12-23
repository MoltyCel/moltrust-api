'use strict';
/**
 * A registered agent for the lab, with a registry of its own: test keys from
 * constant seeds, so a call with id_level=moltrust can be shown without an
 * account and without a call to api.moltrust.ch. Nobody owns these keys, and a
 * ledger that uses the real key set does not accept them.
 *
 *   node agent.js jwks                    the lab's key set
 *   node agent.js headers GET /api/orders curl arguments, one per line
 */

const crypto = require('crypto');

const KID = 'gateway-lab-registry';
const DID = 'did:moltrust:00000000000000a1';

function keyFromSeed(byte) {
  const der = Buffer.concat([
    Buffer.from('302e020100300506032b657004220420', 'hex'), Buffer.alloc(32, byte),
  ]);
  const priv = crypto.createPrivateKey({ key: der, format: 'der', type: 'pkcs8' });
  return { priv, x: crypto.createPublicKey(priv).export({ format: 'jwk' }).x };
}

const registry = keyFromSeed(0x51);
const agent = keyFromSeed(0x52);
const b64 = (v) => Buffer.from(v).toString('base64url');

const JWKS = { keys: [{ kty: 'OKP', crv: 'Ed25519', kid: KID, x: registry.x, use: 'sig', alg: 'EdDSA' }] };

function attestation(now) {
  const signed = [{ alg: 'EdDSA', typ: 'JWT', kid: KID }, {
    v: 2,
    did: DID,
    public_key: Buffer.from(agent.x, 'base64url').toString('hex'),
    trust_score: 75,
    withheld: false,
    credential_types: ['AgentTrustCredential'],
    computed_at: new Date(now).toISOString(),
    valid_until: new Date(now + 3600 * 1000).toISOString(),
    policy_version: 'phase2',
  }].map((part) => b64(JSON.stringify(part))).join('.');
  return `${signed}.${b64(crypto.sign(null, Buffer.from(signed), registry.priv))}`;
}

/** The three gate headers for one call. The proof covers method and path, not the query. */
function headers(method, path) {
  const now = Date.now();
  const ts = String(Math.floor(now / 1000));
  const binding = ['moltrust-gate/v1', method, path, DID, ts].join('\n');
  return {
    'x-moltrust-attestation': attestation(now),
    'x-moltrust-timestamp': ts,
    'x-moltrust-proof': b64(crypto.sign(null, Buffer.from(binding), agent.priv)),
  };
}

module.exports = { DID, JWKS, headers };

if (require.main === module) {
  const [what, method, path] = process.argv.slice(2);
  if (what === 'jwks') {
    process.stdout.write(`${JSON.stringify(JWKS)}\n`);
  } else {
    for (const [k, v] of Object.entries(headers(method, path))) process.stdout.write(`-H\n${k}: ${v}\n`);
  }
}
