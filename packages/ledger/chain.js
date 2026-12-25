'use strict';
/**
 * The hash chain over ledger rows, and its check.
 *
 * `prev` of a row is the SHA-256 of the row before it: of the line as it
 * stands in the NDJSON file, without the line feed. Anyone can recompute it,
 *
 *   sed -n 1p ledger.ndjson | tr -d '\n' | sha256sum
 *
 * and compare with `prev` of line 2. For SQLite the same line is rebuilt from
 * the columns, so both sinks give the same hash for the same row.
 *
 * Rows have to be removable: when they reach the retention limit, and when a
 * person asks for erasure. Three control rows keep the chain checkable. They
 * have the fields of every other row, all null except `ts`, `id`, `reason` and
 * `prev`, plus one more key, `chain`, which no other row has.
 *
 *   erased     stands in the place of an erased row. Keeps its `ts` and `prev`,
 *              and in `chain.hash` the hash the row had, for the next `prev`.
 *   erasure    appended by `erase`: `chain.erased` lists [hash, ts] of every
 *              row it replaced, `chain.by` says did, ip_net or payer. Never
 *              the value itself, nor a hash of it: an /24 network has 2^24
 *              values, so its hash gives it away.
 *   retention  appended by `purge`: `chain.last` is the hash of the last row
 *              taken off the front of the ledger, `chain.rows` how many.
 *
 * The hash of an erased row does not lead back to its content. It covers the
 * row's `id`, 80 bits of which are random and are erased with the row.
 *
 * What the chain shows: a row that was changed, inserted, moved or taken out
 * without a control row. What it cannot show by itself: a cut at the end, or a
 * ledger rewritten from some row on, since the chain has no secret in it. For
 * that, keep the head (`verify-chain` prints it) somewhere else and hand it
 * back with `--expect` later.
 */

const crypto = require('crypto');
const { FIELDS, SCHEMA_VERSION } = require('./schema');

const HASH = /^[0-9a-f]{64}$/;
const PROBLEMS_SHOWN = 10;
// A removal lists every row it replaced. Split, so no line grows without limit.
const ERASED_PER_ROW = 500;

function lineHash(line) {
  return crypto.hash('sha256', line, 'hex');
}

function controlRow(fields, chain) {
  const row = {};
  for (const f of FIELDS) row[f] = null;
  return Object.assign(row, { v: SCHEMA_VERSION }, fields, { chain });
}

/** The line that takes the place of an erased row. */
function erasedLine(ts, prev, hash) {
  return JSON.stringify(controlRow({ ts, reason: 'erased', prev }, { hash }));
}

/**
 * The control rows for one removal, `prev` still open. `erased` is a list of
 * [hash, ts]; `chain` is what every row of the removal carries.
 */
function removalRows(reason, chain, erased, meta) {
  const out = [];
  for (let i = 0; i === 0 || i < erased.length; i += ERASED_PER_ROW) {
    const part = erased.slice(i, i + ERASED_PER_ROW);
    out.push(controlRow({ ts: meta.ts, id: meta.id(), reason },
      Object.assign({}, chain, { erased: part })));
  }
  return out;
}

function parse(line) {
  try {
    const row = JSON.parse(line);
    return row !== null && typeof row === 'object' && !Array.isArray(row) ? row : null;
  } catch (_) {
    return null;
  }
}

/** 'row', 'erased', 'erasure', 'retention', or null for anything else. */
function kindOf(row) {
  if (!row || row.v !== SCHEMA_VERSION) return null;
  if (row.chain === undefined) return 'row';
  if (row.chain === null || typeof row.chain !== 'object') return null;
  return ['erased', 'erasure', 'retention'].includes(row.reason) ? row.reason : null;
}

/** The hash the following row refers to. */
function linkHash(line, row) {
  if (kindOf(row) === 'erased' && HASH.test(row.chain.hash)) return row.chain.hash;
  return lineHash(line);
}

// JSON escapes every quote inside a string, so this text only occurs where a
// row has the key. Saves parsing every row in the first pass.
const CHAIN_KEY = '"chain":{';

/**
 * Check a chain. `source.rows()` returns an async iterable of arrays of
 * `{ line, at }`, oldest first. `source.controls()` does the same and may leave
 * out rows that have no `chain`.
 *
 * Resolves to `{ ok, rows, erased, controls, head, problems, problemCount }`.
 * `ok` is false when anything is unclear, an empty ledger included.
 */
async function verifyEntries(source, options) {
  const expect = options && options.expect ? String(options.expect).toLowerCase() : null;

  // First pass: what the removals say is gone.
  const listed = new Map(); // hash -> ts
  let last = null; // the newest cut at the front
  for await (const block of source.controls()) {
    for (const { line } of block) {
      if (!line.includes(CHAIN_KEY)) continue;
      const row = parse(line);
      const kind = kindOf(row);
      if (kind !== 'erasure' && kind !== 'retention') continue;
      for (const e of Array.isArray(row.chain.erased) ? row.chain.erased : []) {
        if (Array.isArray(e)) listed.set(e[0], e[1]);
      }
      if (kind === 'retention' && row.chain.last) last = row.chain.last;
    }
  }

  const report = {
    ok: false, rows: 0, erased: 0, controls: 0, head: null, problems: [], problemCount: 0,
  };
  const problem = (at, code, detail) => {
    report.problemCount += 1;
    if (report.problems.length < PROBLEMS_SHOWN) report.problems.push({ at, code, detail });
  };

  let first = null;
  let lastSeen = false;
  let expectSeen = expect !== null && expect === last;
  let previous = null;
  for await (const block of source.rows()) {
    for (const { line, at } of block) {
      const row = parse(line);
      const kind = kindOf(row);
      if (kind === null) problem(at, 'unreadable', 'not a ledger row');

      const prev = row && row.prev !== undefined ? row.prev : null;
      if (first === null) first = { at, prev };
      else if (prev !== previous) {
        problem(at, 'broken_link', 'prev is not the hash of the row before: '
          + 'the row before was changed, or rows were removed or inserted here');
      }

      const hash = linkHash(line, row);
      if (kind === 'erased') {
        report.erased += 1;
        if (listed.get(hash) !== row.ts || line !== erasedLine(row.ts, prev, hash)) {
          problem(at, 'erased_without_record', 'no erasure or retention row accounts for it');
        }
      } else if (kind === 'erasure' || kind === 'retention') {
        report.controls += 1;
      } else if (kind === 'row') {
        report.rows += 1;
        if (listed.has(hash)) {
          problem(at, 'unfinished_removal', 'recorded as erased but still here; run the command again');
        }
      }
      if (hash === last) lastSeen = true;
      if (hash === expect) expectSeen = true;
      previous = hash;
    }
  }

  if (first === null) {
    problem(null, 'empty', 'there is nothing to check');
  } else if (last !== null && lastSeen) {
    problem(first.at, 'unfinished_removal', 'the retention run did not finish; run it again');
  } else if (first.prev !== last) {
    problem(first.at, 'missing_start', 'rows before this one are gone and no retention row accounts for them');
  }
  if (expect !== null && !expectSeen) {
    problem(null, 'expected_not_found', `no row has the hash ${expect}`);
  }
  report.head = previous;
  report.ok = report.problemCount === 0;
  return report;
}

module.exports = {
  lineHash, linkHash, kindOf, parse, erasedLine, removalRows, verifyEntries, HASH,
};
