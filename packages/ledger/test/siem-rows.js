'use strict';
/**
 * Rows for the SIEM tests: every id-level vector through the real middleware
 * in both modes, plus rows for the cases the vectors do not reach. All
 * synthetic; addresses are from the documentation ranges.
 *
 * As a script it writes them as NDJSON, CEF and OCSF files:
 *   node test/siem-rows.js <directory>
 */

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const fs = require('node:fs');
const path = require('node:path');
const { ledger, FIELDS, ulid } = require('..');
const { startApp, request, memorySink, settle } = require('./helpers');

const V = JSON.parse(fs.readFileSync(path.join(__dirname, 'id-level-vectors.json'), 'utf8'));

function row(overrides) {
  const base = {
    v: 1,
    ts: new Date(V.now_ms).toISOString(),
    id: ulid(V.now_ms),
    method: 'GET',
    path: '/api/orders',
    query_sha256: null,
    status: 200,
    ms: 1.25,
    ip_net: '192.0.2.0',
    ua: 'vector-agent/1.0',
    id_level: 'anonymous',
    did: null,
    trust_score: null,
    credential_types: null,
    signer: null,
    payer: null,
    amount: null,
    asset: null,
    claimed_did_sha256: null,
    decision: 'pass',
    reason: 'attestation_missing',
    mode: 'log',
    prev: null,
    site: 'shop-eu',
  };
  const merged = Object.assign(base, overrides);
  const out = {};
  for (const f of FIELDS) out[f] = merged[f];
  return out;
}

/** Every field set at once, so that no mapping can go untested. */
const FULL = () => row({
  query_sha256: 'a'.repeat(64),
  id_level: 'moltrust',
  did: 'did:moltrust:00000000000000a1',
  trust_score: 75,
  credential_types: ['AgentTrustCredential', 'SecondCredential'],
  signer: 'https://agent.example',
  payer: `0x${'1'.repeat(40)}`,
  amount: '10000',
  asset: `0x${'2'.repeat(40)}`,
  claimed_did_sha256: 'b'.repeat(64),
  reason: 'ok',
  prev: 'c'.repeat(64),
});

// What a caller can put into a request to break a line, a field or a parser.
const HOSTILE_UA = 'x|y\\ suser=did:moltrust:ffffffffffffffff cs2=moltrust\u0085\u2028é "q" \'s\'';
const HOSTILE_PATH = '/a|b\\c=d%0ACEF:0|Evil|Evil|1|allow|x|1|';

const EDGE = () => [
  FULL(),
  row({ ip_net: '2001:db8:0:1::' }),
  row({ ip_net: null }),
  row({ status: null, ms: 30000.5 }),
  row({ status: null, ms: null }), // every row of the gateway service
  row({ status: 500 }),
  row({ method: 'PATCH' }),
  row({ method: 'PROPFIND' }),
  row({ ua: '' }),
  row({ ua: HOSTILE_UA, path: HOSTILE_PATH }),
  row({ path: `/${'p'.repeat(2047)}` }),
];

async function vectorRows() {
  const rows = [];
  for (const mode of ['log', 'enforce']) {
    const sink = memorySink();
    const mw = ledger({ sink, mode, site: 'shop-eu', jwks: V.jwks, now: () => V.now_ms });
    const app = await startApp(mw);
    try {
      for (const v of V.vectors) await request(app.port, V.method, V.path, v.headers);
      await settle();
    } finally {
      await app.close();
    }
    if (sink.rows.length !== V.vectors.length) throw new Error('a vector produced no row');
    rows.push(...sink.rows);
  }
  return rows;
}

async function allRows() {
  return (await vectorRows()).concat(EDGE());
}

module.exports = { row, FULL, EDGE, vectorRows, allRows, HOSTILE_UA, HOSTILE_PATH };

if (require.main === module) {
  const { siemFileSink } = require('../siem');
  const { ndjsonSink } = require('..');
  const dir = path.resolve(process.argv[2] || '.');
  fs.mkdirSync(dir, { recursive: true });
  allRows().then(async (rows) => {
    const sinks = [
      ndjsonSink(path.join(dir, 'ledger.ndjson')),
      siemFileSink(path.join(dir, 'events.cef')),
      siemFileSink(path.join(dir, 'ocsf.ndjson'), { format: 'ocsf' }),
    ];
    for (const s of sinks) {
      for (const r of rows) s.write(r);
      await s.close();
      if (s.stats().written !== rows.length) throw new Error(`${s.path}: ${JSON.stringify(s.stats())}`);
    }
    console.log(`${rows.length} rows -> ${sinks.map((s) => path.basename(s.path)).join(', ')}`);
  }).catch((err) => { console.error(err); process.exit(1); });
}
