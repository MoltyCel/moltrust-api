'use strict';
/**
 * Export of one million rows, timed: `npm run bench:export`.
 *
 * Writes the ledger through the real NDJSON sink with its default rotation
 * (rows of realistic size, every tenth User-Agent a formula, two days), then
 * runs `moltrust-ledger export` as a process of its own and measures wall time
 * from start to exit. The CSV is counted afterwards, so a fast export of too
 * few rows does not pass. Exits with 1 above 60 seconds.
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { ndjsonSink, ulid } = require('..');

const ROWS = Number(process.argv[2] || 1000000);
const LIMIT_S = 60;
const START = Date.UTC(2026, 11, 20);
const STEP = (2 * 86400000) / ROWS;
const UAS = [
  'Mozilla/5.0 (compatible; ExampleAgent/1.2; +https://agent.example/bot)',
  'python-httpx/0.28.1',
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
    + 'Chrome/143.0.0.0 Safari/537.36',
];

function makeRow(i) {
  const ms = START + Math.floor(i * STEP);
  const known = i % 4 === 0;
  return {
    v: 1,
    ts: new Date(ms).toISOString(),
    id: ulid(ms),
    method: 'GET',
    path: `/api/orders/${i}`,
    query_sha256: i % 2 ? crypto.createHash('sha256').update(String(i)).digest('hex') : null,
    status: 200,
    ms: 12.345,
    ip_net: '203.0.113.0',
    ua: i % 10 === 0 ? '=HYPERLINK("http://evil.example","x")' : UAS[i % 3],
    id_level: known ? 'moltrust' : 'anonymous',
    did: known ? 'did:moltrust:0123456789abcdef' : null,
    trust_score: known ? 72 : null,
    credential_types: known ? ['AgentTrustCredential'] : null,
    signer: null,
    payer: null,
    amount: null,
    asset: null,
    claimed_did_sha256: null,
    decision: 'pass',
    reason: known ? 'ok' : 'attestation_missing',
    mode: 'log',
    prev: null,
    site: 'bench',
  };
}

async function main() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'moltrust-ledger-bench-'));
  try {
    const file = path.join(dir, 'ledger.ndjson');
    const sink = ndjsonSink(file);
    for (let i = 0; i < ROWS; i += 1) {
      sink.write(makeRow(i));
      if (i % 5000 === 4999) await sink.flush();
    }
    await sink.close();
    const { written } = sink.stats();
    if (written !== ROWS) throw new Error(`sink wrote ${written} of ${ROWS}`);
    const files = fs.readdirSync(dir);
    const bytes = files.reduce((n, name) => n + fs.statSync(path.join(dir, name)).size, 0);

    const out = path.join(dir, 'out.csv');
    const started = process.hrtime.bigint();
    const r = spawnSync(process.execPath, [path.join(__dirname, '..', 'cli.js'), 'export',
      '--from', '2026-12-20', '--to', '2026-12-21', '--format', 'csv', '--ledger', file, '--out', out],
    { encoding: 'utf8' });
    const seconds = Number(process.hrtime.bigint() - started) / 1e9;
    if (r.status !== 0) throw new Error(`export exited with ${r.status}: ${r.stderr}`);

    let lines = 0;
    for await (const chunk of fs.createReadStream(out)) {
      for (let p = chunk.indexOf(10); p !== -1; p = chunk.indexOf(10, p + 1)) lines += 1;
    }
    if (lines !== ROWS + 1) throw new Error(`CSV has ${lines} lines, expected ${ROWS + 1}`);

    console.log(`machine   ${os.cpus()[0].model}, ${os.cpus().length} cores, `
      + `${Math.round(os.totalmem() / 2 ** 30)} GiB, ${os.type()} ${os.release()}, node ${process.version}`);
    console.log(`ledger    ${ROWS} rows, ${files.length} files, ${(bytes / 1e6).toFixed(0)} MB NDJSON`);
    console.log(`csv       ${lines - 1} rows, ${(fs.statSync(out).size / 1e6).toFixed(0)} MB`);
    console.log(`export    ${seconds.toFixed(2)} s (limit ${LIMIT_S} s)`);
    if (seconds > LIMIT_S) process.exitCode = 1;
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
