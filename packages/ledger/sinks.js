'use strict';
/**
 * Sinks for ledger rows: an NDJSON file and a SQLite database.
 *
 * A sink never throws into the request and never makes one wait. `write(row)`
 * puts the row on an in-memory queue and returns; the queue is written out
 * after the current tick. A write that fails is counted (`stats().errors`, in
 * rows) and the rows are gone: the ledger loses a line rather than a request.
 * The queue is capped (`maxPending`, default 10000 rows); rows beyond the cap
 * are dropped and counted (`stats().dropped`), so a sink that cannot keep up
 * costs rows, not memory.
 *
 * Neither sink holds a failed state. The NDJSON sink opens the file for each
 * batch and the SQLite sink reopens after an error, so a disk that comes back
 * or a permission that is fixed is picked up by the next batch.
 */

const fs = require('fs');
const path = require('path');
const { rotationOptions, probe, rotate, dayOf } = require('./rotate');

const DEFAULT_MAX_PENDING = 10000;

function queueSink(writeBatch, options) {
  const maxPending = (options && options.maxPending) || DEFAULT_MAX_PENDING;
  const counts = { written: 0, errors: 0, dropped: 0 };
  let pending = [];
  let running = null;
  let scheduled = false;

  async function drain() {
    while (pending.length) {
      const batch = pending;
      pending = [];
      try {
        await writeBatch(batch);
        counts.written += batch.length;
      } catch (err) {
        // A batch can span a rotation; the part before it is on disk.
        const written = (err && err.rowsWritten) || 0;
        counts.written += written;
        counts.errors += batch.length - written;
      }
    }
  }

  function kick() {
    scheduled = false;
    if (running) return;
    running = drain().finally(() => {
      running = null;
      if (pending.length) schedule();
    });
  }

  function schedule() {
    if (scheduled) return;
    scheduled = true;
    setImmediate(kick);
  }

  return {
    write(row) {
      if (pending.length >= maxPending) {
        counts.dropped += 1;
        return;
      }
      pending.push(row);
      schedule();
    },
    async flush() {
      for (;;) {
        if (running) await running;
        if (!pending.length) return;
        kick();
      }
    },
    stats() {
      return Object.assign({}, counts, { pending: pending.length });
    },
  };
}

/**
 * NDJSON: one JSON object per line, appended. `rotate` is `{ maxBytes, daily }`
 * (default 100 MiB and daily, UTC) or false; see rotate.js. A rotation that
 * fails is counted in `stats().rotateErrors` and writing goes on in the
 * current file.
 */
function ndjsonSink(file, options) {
  if (typeof file !== 'string' || !file) throw new TypeError('ndjson sink needs a path');
  const target = path.resolve(file);
  const rotation = rotationOptions(options ? options.rotate : undefined);
  let rotateErrors = 0;

  const append = (text) => fs.promises.appendFile(target, text, { encoding: 'utf8', mode: 0o640 });

  const q = queueSink(async (rows) => {
    const lines = rows.map((r) => `${JSON.stringify(r)}\n`);
    if (!rotation) {
      await append(lines.join(''));
      return;
    }
    let current = await probe(target);
    let mayRotate = true;
    let from = 0; // first line not yet written
    const writeUpTo = async (end) => {
      if (end === from) return;
      try {
        await append(lines.slice(from, end).join(''));
      } catch (err) {
        err.rowsWritten = from;
        throw err;
      }
      from = end;
    };
    for (let i = 0; i < lines.length; i += 1) {
      const bytes = Buffer.byteLength(lines[i]);
      const day = dayOf(rows[i].ts);
      // Only forward: a clock set back does not open a file for a past day.
      const due = current.size > 0 && (current.size + bytes > rotation.maxBytes
        || (rotation.daily && day !== null && current.day !== null && day > current.day));
      if (due && mayRotate) {
        await writeUpTo(i);
        try {
          await rotate(target, current.day || day || new Date().toISOString().slice(0, 10));
          current = await probe(target);
        } catch (_) {
          rotateErrors += 1;
          mayRotate = false; // the next batch tries again
        }
      }
      if (current.size === 0) current.day = day;
      current.size += bytes;
    }
    await writeUpTo(lines.length);
  }, options);

  const queueStats = q.stats;
  return Object.assign(q, {
    type: 'ndjson',
    path: target,
    stats: () => Object.assign(queueStats(), { rotateErrors }),
    close: () => q.flush(),
  });
}

const SQLITE_COLUMNS = [
  ['v', 'INTEGER'], ['ts', 'TEXT'], ['id', 'TEXT PRIMARY KEY'], ['method', 'TEXT'],
  ['path', 'TEXT'], ['query_sha256', 'TEXT'], ['status', 'INTEGER'], ['ms', 'REAL'],
  ['ip_net', 'TEXT'], ['ua', 'TEXT'], ['id_level', 'TEXT'], ['did', 'TEXT'],
  ['trust_score', 'REAL'], ['credential_types', 'TEXT'], ['signer', 'TEXT'],
  ['payer', 'TEXT'], ['amount', 'TEXT'], ['asset', 'TEXT'],
  ['claimed_did_sha256', 'TEXT'], ['decision', 'TEXT'], ['reason', 'TEXT'],
  ['mode', 'TEXT'], ['prev', 'TEXT'], ['site', 'TEXT'],
];

/**
 * SQLite through node:sqlite (Node 22.13 or newer), table `ledger`, one column
 * per row field; `credential_types` is stored as JSON text.
 */
function sqliteSink(file, options) {
  if (typeof file !== 'string' || !file) throw new TypeError('sqlite sink needs a path');
  // Loaded here, not at the top: a host on NDJSON only must not need it.
  const { DatabaseSync } = require('node:sqlite');
  const target = path.resolve(file);
  const names = SQLITE_COLUMNS.map(([n]) => n);
  let db = null;
  let insert = null;

  function open() {
    if (db) return;
    const handle = new DatabaseSync(target);
    try {
      handle.exec(`CREATE TABLE IF NOT EXISTS ledger (${
        SQLITE_COLUMNS.map(([n, t]) => `${n} ${t}`).join(', ')})`);
      handle.exec('CREATE INDEX IF NOT EXISTS ledger_ts ON ledger (ts)');
      insert = handle.prepare(`INSERT INTO ledger (${names.join(', ')}) VALUES (${
        names.map(() => '?').join(', ')})`);
      db = handle;
    } catch (err) {
      try { handle.close(); } catch (_) { /* already failing */ }
      throw err;
    }
  }

  function reset() {
    if (db) {
      try { db.close(); } catch (_) { /* already failing */ }
    }
    db = null;
    insert = null;
  }

  const q = queueSink(async (rows) => {
    try {
      open();
      db.exec('BEGIN');
      try {
        for (const r of rows) {
          insert.run(...names.map((n) => {
            const v = r[n];
            if (v === undefined || v === null) return null;
            return n === 'credential_types' ? JSON.stringify(v) : v;
          }));
        }
        db.exec('COMMIT');
      } catch (err) {
        try { db.exec('ROLLBACK'); } catch (_) { /* nothing to roll back */ }
        throw err;
      }
    } catch (err) {
      reset();
      throw err;
    }
  }, options);

  return Object.assign(q, {
    type: 'sqlite',
    path: target,
    async close() {
      await q.flush();
      reset();
    },
  });
}

const SQLITE_EXT = /\.(db|sqlite|sqlite3)$/i;

/** A sink from the `sink` option: path, `{ type, path }`, or an object with write(). */
function makeSink(spec) {
  if (typeof spec === 'string') {
    return SQLITE_EXT.test(spec) ? sqliteSink(spec) : ndjsonSink(spec);
  }
  if (spec && typeof spec.write === 'function') return spec;
  if (spec && spec.type === 'ndjson') return ndjsonSink(spec.path, spec);
  if (spec && spec.type === 'sqlite') return sqliteSink(spec.path, spec);
  throw new TypeError('sink must be a path, { type: "ndjson"|"sqlite", path }, or an object with write(row)');
}

module.exports = { ndjsonSink, sqliteSink, makeSink, SQLITE_COLUMNS };
