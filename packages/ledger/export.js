'use strict';
/**
 * Export of ledger rows for a period, as CSV.
 *
 * Reads an NDJSON ledger with all its rotated files, or a SQLite ledger, and
 * writes RFC 4180 CSV in UTF-8 with the field names of the schema as header.
 * Rows are streamed; memory does not grow with the ledger.
 *
 * A cell that starts with = + - @, tab or CR gets a leading apostrophe. The
 * User-Agent and several other fields are set by the caller, and a spreadsheet
 * would run such a cell as a formula.
 *
 * A line that is not a readable row is never skipped silently: the result
 * carries the count and the first positions, and the command exits with 3.
 */

const fs = require('fs');
const path = require('path');
const { FIELDS, SCHEMA_VERSION } = require('./schema');
const { listRotated } = require('./rotate');

const EOL = '\r\n';
const FORMULA_START = /^[=+\-@\t\r]/;
const NEEDS_QUOTES = /[",\r\n]/;
const FLUSH_CHARS = 1 << 18;
const UNREADABLE_SHOWN = 10;

// --------------------------------------------------------------------------
// CSV
// --------------------------------------------------------------------------

/** One value as a CSV cell. null is an empty cell, a list is JSON text. */
function csvCell(value) {
  if (value === null || value === undefined) return '';
  let s = typeof value === 'object' ? JSON.stringify(value) : String(value);
  if (FORMULA_START.test(s)) s = `'${s}`;
  return NEEDS_QUOTES.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function csvHeader() {
  return FIELDS.join(',') + EOL;
}

function csvRow(row) {
  let line = csvCell(row[FIELDS[0]]);
  for (let i = 1; i < FIELDS.length; i += 1) line += `,${csvCell(row[FIELDS[i]])}`;
  return line + EOL;
}

// --------------------------------------------------------------------------
// The period
// --------------------------------------------------------------------------

const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
const TIMESTAMP = /^(\d{4})-(\d{2})-(\d{2})T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})$/;
const DAY_MS = 86400000;

/**
 * A limit of the period in milliseconds. A date means the whole UTC day: as
 * `from` its start, as `to` its end. A timestamp needs Z or an offset, since
 * a local time without one means something else on every machine.
 */
function parseLimit(value, name) {
  const text = String(value);
  const m = DATE_ONLY.exec(text) || TIMESTAMP.exec(text);
  const bad = () => new TypeError(
    `${name}: expected YYYY-MM-DD or a timestamp with Z or an offset, got ${JSON.stringify(text)}`);
  if (!m) throw bad();
  const day = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  // 2026-02-30 would otherwise become 2 March.
  if (day.getUTCMonth() !== Number(m[2]) - 1 || day.getUTCDate() !== Number(m[3])) throw bad();
  if (DATE_ONLY.test(text)) return day.getTime() + (name === 'to' ? DAY_MS : 0);
  const ms = Date.parse(text);
  if (Number.isNaN(ms)) throw bad();
  return ms;
}

/** { from, to } in milliseconds: from <= ts < to. */
function parsePeriod(from, to) {
  const period = { from: parseLimit(from, 'from'), to: parseLimit(to, 'to') };
  if (period.from >= period.to) throw new TypeError('from must be before to');
  return period;
}

// --------------------------------------------------------------------------
// Reading
// --------------------------------------------------------------------------

/**
 * Lines of an open file up to `size` bytes, in arrays, split on \n only.
 * readline would also split on U+2028, which JSON strings may contain.
 */
async function* lineBlocks(handle, size) {
  if (size === 0) return;
  const stream = handle.createReadStream({
    start: 0, end: size - 1, encoding: 'utf8', autoClose: false, highWaterMark: 1 << 20,
  });
  let rest = '';
  for await (const chunk of stream) {
    const lines = (rest + chunk).split('\n');
    rest = lines.pop();
    yield lines;
  }
  if (rest) yield [rest];
}

/**
 * The files of an NDJSON ledger, opened, oldest first, the current one last.
 * The current file is opened before the directory is read: if the ledger
 * rotates in between, the open handle still holds those rows, and the renamed
 * file is recognised by its inode and not read twice. A rotated file that is
 * gone when its turn comes was past its time: only a retention run deletes one.
 */
async function openNdjson(target) {
  const open = [];
  try {
    let current = null;
    try {
      const handle = await fs.promises.open(target, 'r');
      current = { path: target, handle };
      open.push(current);
      current.stat = await handle.stat({ bigint: true });
    } catch (err) {
      // No current file right after a rotation; the rotated ones may exist.
      if (err.code !== 'ENOENT') throw err;
    }
    const files = [];
    for (const f of await listRotated(target)) {
      let handle;
      try {
        handle = await fs.promises.open(f.path, 'r');
      } catch (err) {
        if (err.code === 'ENOENT') continue;
        throw err;
      }
      const entry = { path: f.path, handle };
      open.push(entry);
      entry.stat = await handle.stat({ bigint: true });
      if (current && entry.stat.ino === current.stat.ino && entry.stat.dev === current.stat.dev) continue;
      files.push(entry);
    }
    if (current) files.push(current);
    if (!files.length) throw new Error(`no ledger at ${target}`);
    return { files, close: () => Promise.all(open.map((e) => e.handle.close())) };
  } catch (err) {
    await Promise.all(open.map((e) => e.handle.close().catch(() => {})));
    throw err;
  }
}

async function* ndjsonRows(target, period, report) {
  const { files, close } = await openNdjson(target);
  try {
    for (const f of files) {
      let number = 0;
      for await (const lines of lineBlocks(f.handle, Number(f.stat.size))) {
        const rows = [];
        for (const line of lines) {
          number += 1;
          if (line === '') continue;
          let row = null;
          try { row = JSON.parse(line); } catch (_) { /* counted below */ }
          const ts = row && row.v === SCHEMA_VERSION ? Date.parse(row.ts) : NaN;
          if (Number.isNaN(ts)) {
            report.unreadable += 1;
            if (report.unreadableAt.length < UNREADABLE_SHOWN) {
              report.unreadableAt.push(`${f.path}:${number}`);
            }
          } else if (ts >= period.from && ts < period.to) {
            rows.push(row);
          }
        }
        yield rows;
      }
    }
  } finally {
    await close();
  }
}

async function* sqliteRows(target, period) {
  const { DatabaseSync } = require('node:sqlite');
  const db = new DatabaseSync(target, { readOnly: true });
  try {
    // `ts` is written by toISOString(), one fixed form, so text order is time order.
    const query = db.prepare(
      `SELECT ${FIELDS.join(', ')} FROM ledger WHERE ts >= ? AND ts < ? ORDER BY ts, rowid`);
    let rows = [];
    for (const row of query.iterate(
      new Date(period.from).toISOString(), new Date(period.to).toISOString())) {
      rows.push(row);
      if (rows.length === 1000) {
        yield rows;
        rows = [];
      }
    }
    yield rows;
  } finally {
    db.close();
  }
}

/** SQLite by its file header, so a database with any file name is recognised. */
async function isSqlite(target) {
  let handle;
  try {
    handle = await fs.promises.open(target, 'r');
  } catch (err) {
    if (err.code === 'ENOENT') return false;
    throw err;
  }
  try {
    const { buffer, bytesRead } = await handle.read(Buffer.alloc(16), 0, 16, 0);
    return bytesRead === 16 && buffer.toString('latin1') === 'SQLite format 3\0';
  } finally {
    await handle.close();
  }
}

// --------------------------------------------------------------------------
// The export
// --------------------------------------------------------------------------

/**
 * Write the rows of a period to a writable stream. Does not end the stream.
 *
 *   exportCsv({ ledger: 'ledger.ndjson', from: '2026-12-01', to: '2026-12-31', out })
 *
 * Resolves to { rows, unreadable, unreadableAt }. Rows come in the order of
 * the files and lines (NDJSON) or by time (SQLite).
 */
async function exportCsv(options) {
  const target = path.resolve(options.ledger);
  const period = parsePeriod(options.from, options.to);
  const { out } = options;
  const report = { rows: 0, unreadable: 0, unreadableAt: [] };
  const source = await isSqlite(target)
    ? sqliteRows(target, period) : ndjsonRows(target, period, report);

  // The callback reports a failed write (disk full, closed pipe) and holds the
  // reader back until the stream has taken the text.
  const write = (text) => new Promise((resolve, reject) => {
    out.write(text, 'utf8', (err) => (err ? reject(err) : resolve()));
  });

  let text = csvHeader();
  for await (const rows of source) {
    for (const row of rows) {
      text += csvRow(row);
      report.rows += 1;
      if (text.length >= FLUSH_CHARS) {
        await write(text);
        text = '';
      }
    }
  }
  if (text) await write(text);
  return report;
}

module.exports = {
  exportCsv, csvCell, csvHeader, csvRow, parsePeriod,
  isSqlite, lineBlocks, openNdjson,
};
