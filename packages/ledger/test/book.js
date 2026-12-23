'use strict';
/**
 * Ledgers for the retention, erasure and chain tests: written through the real
 * sinks, read back and tampered with past them.
 */

const { spawnSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const { DatabaseSync } = require('node:sqlite');
const { ndjsonSink, sqliteSink, FIELDS } = require('..');
const { listRotated } = require('../rotate');
const { tmpdir } = require('./helpers');

const CLI = path.join(__dirname, '..', 'cli.js');
const DAY = 86400000;
const NOW = Date.UTC(2026, 11, 22, 12);
const at = (daysAgo) => new Date(NOW - daysAgo * DAY).toISOString();

let serial = 0;
function row(over) {
  const r = {};
  for (const k of FIELDS) r[k] = null;
  serial += 1;
  return Object.assign(r, {
    v: 1, ts: at(0), id: `ROW${String(serial).padStart(23, '0')}`, method: 'GET', path: '/api/orders',
    status: 200, ms: 1.5, ip_net: '203.0.113.0', ua: 'agent/1', id_level: 'anonymous',
    decision: 'pass', reason: 'attestation_missing', mode: 'log', site: 'shop',
  }, over);
}

const KINDS = ['ndjson', 'sqlite'];

async function write(kind, file, rows) {
  const sink = kind === 'ndjson' ? ndjsonSink(file) : sqliteSink(file);
  for (const r of rows) sink.write(r);
  await sink.close();
  if (sink.stats().errors) throw new Error('sink errors');
}

/** A ledger with these rows, one day per file for NDJSON. */
async function book(kind, rows) {
  const file = path.join(tmpdir(), kind === 'ndjson' ? 'ledger.ndjson' : 'ledger.db');
  await write(kind, file, rows);
  return file;
}

/** Every row as it is stored, control rows included, in order. */
async function stored(file) {
  if (file.endsWith('.db')) {
    const db = new DatabaseSync(file, { readOnly: true });
    try {
      return db.prepare('SELECT * FROM ledger ORDER BY rowid').all().map((r) => {
        const o = Object.assign({}, r);
        if (o.chain === null) delete o.chain;
        else o.chain = JSON.parse(o.chain);
        return o;
      });
    } finally {
      db.close();
    }
  }
  const files = (await listRotated(file)).map((f) => f.path);
  if (fs.existsSync(file)) files.push(file);
  return files.flatMap((f) => fs.readFileSync(f, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l)));
}

/** All bytes in the directory of the ledger, whatever the file. */
function bytes(file) {
  const dir = path.dirname(file);
  return Buffer.concat(fs.readdirSync(dir).map((n) => fs.readFileSync(path.join(dir, n)))).toString('latin1');
}

function cli(args) {
  const r = spawnSync(process.execPath, ['--no-warnings', CLI, ...args], {
    encoding: 'utf8', env: Object.assign({}, process.env, { MOLTRUST_LEDGER: '' }),
  });
  return { code: r.status, out: r.stdout, err: r.stderr };
}

module.exports = {
  CLI, DAY, NOW, KINDS, at, row, write, book, stored, bytes, cli,
};
