'use strict';
/**
 * Test vectors for the five id_level values of the ledger row (schema v1).
 *
 *   node test/make-vectors.js > test/id-level-vectors.json
 *
 * Each vector is one request (method, path, headers) and the row fields it
 * must produce in log mode and the decision it must get in enforce mode. The
 * expectations are written out here by hand, not computed by the ledger, so a
 * vector checks the ledger instead of repeating it. Headers come from constant
 * key seeds and a pinned clock (fixtures.js); the file is byte-identical on
 * every run. A port of the ledger (L9, Python) replays the same file and must
 * produce the same fields; `ts`, `id` and `ms` are excluded, they differ by
 * construction.
 */

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const crypto = require('crypto');
const f = require('./fixtures');

const sha = (s) => crypto.createHash('sha256').update(s, 'utf8').digest('hex');
const UA = 'vector-agent/1.0';
const NONE = {
  did: null, trust_score: null, credential_types: null, signer: null,
  payer: null, amount: null, asset: null, claimed_did_sha256: null,
};

const GET = 'GET';
const PATH = '/api/orders';

const vectors = [
  {
    name: 'moltrust: valid attestation and proof',
    headers: Object.assign({ 'user-agent': UA }, f.moltrustHeaders(GET, PATH)),
    expected: Object.assign({}, NONE, {
      id_level: 'moltrust', did: f.DID, trust_score: 75,
      credential_types: ['AgentTrustCredential'], reason: 'ok',
    }),
    enforce: { status: 200, decision: 'allow' },
  },
  {
    name: 'signed: RFC 9421 signature with Signature-Agent (read, not verified in 0.1.0)',
    headers: {
      'user-agent': UA,
      'signature-agent': '"https://agent.example"',
      'signature-input': 'sig1=("@authority" "signature-agent");created=1766318400;keyid="poqkLGiymh_W0uP6PZFw-dvez3QJT5SolqXBCW38r0U";tag="web-bot-auth"',
      signature: 'sig1=:AAAA:',
    },
    expected: Object.assign({}, NONE, {
      id_level: 'signed', signer: 'https://agent.example', reason: 'attestation_missing',
    }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'payment: x402 v2 PAYMENT-SIGNATURE, payer read from the authorization',
    headers: { 'user-agent': UA, 'payment-signature': f.paymentSignature() },
    expected: Object.assign({}, NONE, {
      id_level: 'payment', payer: f.PAYER, amount: '10000',
      asset: f.USDC_BASE.toLowerCase(), reason: 'attestation_missing',
    }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'claimed: X-Agent-DID only, kept as a hash',
    headers: { 'user-agent': UA, 'x-agent-did': 'did:moltrust:0000000000000000' },
    expected: Object.assign({}, NONE, {
      id_level: 'claimed', claimed_did_sha256: sha('did:moltrust:0000000000000000'),
      reason: 'attestation_missing',
    }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'anonymous: nothing but a user agent',
    headers: { 'user-agent': UA },
    expected: Object.assign({}, NONE, { id_level: 'anonymous', reason: 'attestation_missing' }),
    enforce: { status: 403, decision: 'deny' },
  },

  // Edges of the five levels.
  {
    name: 'moltrust: verified DID with a withheld score is still moltrust, enforce denies',
    headers: Object.assign({ 'user-agent': UA }, f.moltrustHeaders(GET, PATH, {
      token: f.attestation({ trustScore: null, withheld: true }),
    })),
    expected: Object.assign({}, NONE, {
      id_level: 'moltrust', did: f.DID, credential_types: ['AgentTrustCredential'],
      reason: 'score_withheld',
    }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'not moltrust: a copied attestation with a proof from another key',
    headers: Object.assign({ 'user-agent': UA },
      f.moltrustHeaders(GET, PATH, { signer: f.impostor.priv })),
    expected: Object.assign({}, NONE, { id_level: 'anonymous', reason: 'proof_invalid' }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'claimed: Bearer did: in Authorization',
    headers: { 'user-agent': UA, authorization: 'Bearer did:web:agent.example' },
    expected: Object.assign({}, NONE, {
      id_level: 'claimed', claimed_did_sha256: sha('did:web:agent.example'),
      reason: 'attestation_missing',
    }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'anonymous: X-Payment that names no payer, as in the lab run of 19.12.2026',
    headers: { 'user-agent': UA, 'x-payment': 'eyJ4IjoxfQ==' },
    expected: Object.assign({}, NONE, { id_level: 'anonymous', reason: 'attestation_missing' }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'anonymous: Signature-Agent without a signature',
    headers: { 'user-agent': UA, 'signature-agent': '"https://agent.example"' },
    expected: Object.assign({}, NONE, { id_level: 'anonymous', reason: 'attestation_missing' }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'signed: keyid names the signer when there is no Signature-Agent',
    headers: {
      'user-agent': UA,
      'signature-input': 'sig1=("@method" "@path");created=1766318400;keyid="test-key-ed25519"',
      signature: 'sig1=:AAAA:',
    },
    expected: Object.assign({}, NONE, {
      id_level: 'signed', signer: 'test-key-ed25519', reason: 'attestation_missing',
    }),
    enforce: { status: 403, decision: 'deny' },
  },
  {
    name: 'moltrust wins, and the payment fields land in the same row',
    headers: Object.assign({ 'user-agent': UA, 'payment-signature': f.paymentSignature(),
      'x-agent-did': 'did:moltrust:0000000000000000' }, f.moltrustHeaders(GET, PATH)),
    expected: Object.assign({}, NONE, {
      id_level: 'moltrust', did: f.DID, trust_score: 75,
      credential_types: ['AgentTrustCredential'], payer: f.PAYER, amount: '10000',
      asset: f.USDC_BASE.toLowerCase(),
      claimed_did_sha256: sha('did:moltrust:0000000000000000'), reason: 'ok',
    }),
    enforce: { status: 200, decision: 'allow' },
  },
];

process.stdout.write(JSON.stringify({
  generated_by: '@moltrust/ledger test/make-vectors.js',
  schema: 1,
  note: 'Pinned clock and constant key seeds. Row fields in `expected` are the '
      + 'log-mode row minus ts, id, ms; every vector also checks method, path, '
      + 'status 200, ip_net, ua, mode and site.',
  now_ms: f.NOW_MS,
  method: GET,
  path: PATH,
  jwks: f.JWKS,
  vectors,
}, null, 1) + '\n');
