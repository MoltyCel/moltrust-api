'use strict';
/**
 * The SQLite ledger as a chain. The order of the chain is the order of rowid,
 * and the hash of a row is that of the line the NDJSON sink would have written.
 */

const { FIELDS } = require('./schema');
const { execWaiting } = require('./lock');
const {
  kindOf, lineHash, linkHash, erasedLine, removalRows,
} = require('./chain');

// `chain` is null except in control rows (chain.js).
const COLUMNS = [
  ['v', 'INTEGER'], ['ts', 'TEXT'], ['id', 'TEXT PRIMARY KEY'], ['method', 'TEXT'],
  ['path', 'TEXT'], ['query_sha256', 'TEXT'], ['status', 'INTEGER'], ['ms', 'REAL'],
  ['ip_net', 'TEXT'], ['ua', 'TEXT'], ['id_level', 'TEXT'], ['did', 'TEXT'],
  ['trust_score', 'REAL'], ['credential_types', 'TEXT'], ['signer', 'TEXT'],
  ['payer', 'TEXT'], ['amount', 'TEXT'], ['asset', 'TEXT'],
  ['claimed_did_sha256', 'TEXT'], ['decision', 'TEXT'], ['reason', 'TEXT'],
  ['mode', 'TEXT'], ['prev', 'TEXT'], ['site', 'TEXT'], ['chain', 'TEXT'],
];
const NAMES = COLUMNS.map(([n]) => n);
const JSON_COLUMNS = new Set(['credential_types', 'chain']);

const INSERT = `INSERT INTO ledger (${NAMES.join(', ')}) VALUES (${NAMES.map(() => '?').join(', ')})`;
const UPDATE = `UPDATE ledger SET ${NAMES.map((n) => `${n} = ?`).join(', ')} WHERE rowid = ?`;
const SELECT = `SELECT rowid AS position, ${NAMES.join(', ')} FROM ledger`;

async function openLedger(target) {
  const { DatabaseSync } = require('node:sqlite');
  const db = new DatabaseSync(target);
  try {
    // Without this SQLite only marks deleted content as free, and it stays
    // readable in the file.
    await execWaiting(db, 'PRAGMA secure_delete = ON');
    await execWaiting(db,
      `CREATE TABLE IF NOT EXISTS ledger (${COLUMNS.map(([n, t]) => `${n} ${t}`).join(', ')})`);
    await execWaiting(db, 'CREATE INDEX IF NOT EXISTS ledger_ts ON ledger (ts)');
    return db;
  } catch (err) {
    try { db.close(); } catch (_) { /* already failing */ }
    throw err;
  }
}

function values(row) {
  return NAMES.map((n) => {
    const v = row[n];
    if (v === undefined || v === null) return null;
    return JSON_COLUMNS.has(n) ? JSON.stringify(v) : v;
  });
}

function toRow(record) {
  const row = {};
  for (const f of FIELDS) row[f] = record[f];
  if (row.credential_types !== null) row.credential_types = JSON.parse(row.credential_types);
  if (record.chain !== null) row.chain = JSON.parse(record.chain);
  return row;
}

function toEntry(record) {
  let row = null;
  let line;
  try {
    row = toRow(record);
    line = JSON.stringify(row);
  } catch (_) {
    // A column that should hold JSON and does not. No row has this line.
    line = JSON.stringify(record);
  }
  return { row, line };
}

/** Insert rows at the end of the chain. The caller holds the transaction. */
function append(db, rows) {
  const tail = db.prepare(`${SELECT} ORDER BY rowid DESC LIMIT 1`).get();
  let head = null;
  if (tail) {
    const { row, line } = toEntry(tail);
    head = linkHash(line, row);
  }
  const insert = db.prepare(INSERT);
  for (const row of rows) {
    const linked = Object.assign({}, row, { prev: head });
    insert.run(...values(linked));
    head = lineHash(JSON.stringify(linked));
  }
}

function replaceErased(db, erased) {
  const update = db.prepare(UPDATE);
  for (const e of erased) {
    update.run(...values(JSON.parse(erasedLine(e.ts, e.prev, e.hash))), e.position);
  }
}

const UNREADABLE = 'v IS NOT 1 OR ts IS NULL';
const count = (db, where) => db.prepare(`SELECT count(*) AS n FROM ledger WHERE ${where}`).get().n;

const listed = (erased) => erased.map((e) => [e.hash, e.ts]);

function toErase(position, row, line) {
  return { position, hash: lineHash(line), ts: row.ts, prev: row.prev };
}

/**
 * Erase the rows of `wanted` (privacy.js). SQLite looks for the rows that can
 * match; a signer may be the DID with a key name after it. The caller holds the
 * transaction.
 */
function erase(db, wanted, meta) {
  const where = [];
  const args = [];
  for (const [column, value] of Object.entries(wanted.columns)) {
    where.push(`instr(${column}, ?) = 1`);
    args.push(value);
  }
  if (wanted.text !== null) {
    where.push('instr(lower(path), ?) > 0', "instr(path, '%') > 0");
    args.push(wanted.text);
  }
  const candidates = db.prepare(
    `${SELECT} WHERE chain IS NULL AND (${where.join(' OR ')}) ORDER BY rowid`);
  const erased = [];
  for (const record of candidates.iterate(...args)) {
    const { row, line } = toEntry(record);
    if (kindOf(row) === 'row' && wanted.match(row)) erased.push(toErase(record.position, row, line));
  }
  if (erased.length) {
    append(db, removalRows('erasure', { by: wanted.by }, listed(erased), meta));
    replaceErased(db, erased);
  }
  return { rows: erased.length, unreadable: count(db, UNREADABLE) };
}

/** Remove the rows older than `before`; see ndjson.js. The caller holds the transaction. */
function purge(db, before, retentionDays, meta) {
  const one = (sql, ...args) => db.prepare(sql).get(...args).n;
  const unreadable = count(db, UNREADABLE);
  const total = one('SELECT count(*) AS n FROM ledger WHERE ts < ? AND chain IS NULL', before);
  if (total === 0) return { rows: 0, unreadable };

  // The start of the ledger: everything up to the last expired row before the
  // first one that has to stay.
  const stays = one('SELECT min(rowid) AS n FROM ledger WHERE ts >= ?', before);
  const limit = stays === null ? '' : ` AND rowid < ${stays}`;
  const start = one(`SELECT count(*) AS n FROM ledger WHERE ts < ? AND chain IS NULL${limit}`, before);
  let end = null;
  let last = null;
  if (start) {
    const record = db.prepare(`${SELECT} WHERE ts < ?${limit} ORDER BY rowid DESC LIMIT 1`).get(before);
    const { row, line } = toEntry(record);
    end = record.position;
    last = linkHash(line, row);
  }
  const erased = [];
  if (total > start) {
    const query = db.prepare(`${SELECT} WHERE ts < ? AND chain IS NULL AND rowid > ? ORDER BY rowid`);
    for (const record of query.iterate(before, stays)) {
      const { row, line } = toEntry(record);
      if (kindOf(row) === 'row') erased.push(toErase(record.position, row, line));
    }
  }
  const rows = start + erased.length;
  append(db, removalRows('retention',
    { retention_days: retentionDays, before, rows, last }, listed(erased), meta));
  if (end !== null) db.prepare('DELETE FROM ledger WHERE rowid <= ?').run(end);
  replaceErased(db, erased);
  return { rows, unreadable };
}

/** The source for verifyEntries, on one unchanging state of the database. */
async function snapshot(target) {
  const { DatabaseSync } = require('node:sqlite');
  const db = new DatabaseSync(target, { readOnly: true });
  try {
    db.exec('BEGIN');
    // The first read takes the lock; a writer may be in the way just then.
    await execWaiting(db, 'SELECT 1 FROM ledger LIMIT 1');
  } catch (err) {
    db.close();
    throw err;
  }
  async function* read(where) {
    let block = [];
    for (const record of db.prepare(`${SELECT} ${where} ORDER BY rowid`).iterate()) {
      block.push({ line: toEntry(record).line, at: `row ${record.position}` });
      if (block.length === 1000) {
        yield block;
        block = [];
      }
    }
    yield block;
  }
  return {
    rows: () => read(''),
    controls: () => read('WHERE chain IS NOT NULL'),
    close: async () => db.close(),
  };
}

module.exports = { openLedger, append, erase, purge, snapshot };
