'use strict';
/**
 * Retention, erasure and the chain check, for both kinds of ledger file.
 *
 *   await purge({ ledger, retentionDays })          rows past their time go
 *   await erase({ ledger, did })                    or ipNet, or payer
 *   await verifyChain({ ledger, expect })           see chain.js
 *
 * All three work on a ledger in use. `ledger()` runs `purge` by itself, at the
 * start and once a day, in a worker thread (purge-worker.js).
 */

const fs = require('fs');
const path = require('path');
const { Worker } = require('node:worker_threads');
const ndjson = require('./ndjson');
const sqlite = require('./sqlite');
const { isSqlite } = require('./export');
const { listRotated } = require('./rotate');
const { execWaiting, withFileLock, withTransaction } = require('./lock');
const { verifyEntries, HASH } = require('./chain');
const { sha256, ulid, ipNet } = require('./values');

const DAY_MS = 86400000;
const RETENTION_MIN = 7;
const RETENTION_MAX = 730;

/**
 * Named retention profiles. `days` applies when no `retentionDays` is given,
 * `min` is the shortest value the profile accepts, so that a setting elsewhere
 * cannot quietly undercut it.
 *
 * `regulated`: 184 days. No six calendar months are longer than that, so a row
 * is kept for at least six months, whatever day it was written.
 */
const PROFILES = Object.freeze({
  standard: Object.freeze({ days: 90, min: RETENTION_MIN }),
  regulated: Object.freeze({ days: 184, min: 184 }),
});
const RETENTION_DEFAULT = PROFILES.standard.days;

/** The retention in days for these two options; throws on a wrong pair. */
function retentionDays(value, profile) {
  const name = profile === undefined ? 'standard' : profile;
  if (!Object.hasOwn(PROFILES, name)) {
    throw new TypeError(`profile must be one of ${Object.keys(PROFILES).join(', ')}`);
  }
  const { days: preset, min } = PROFILES[name];
  const days = value === undefined ? preset : value;
  if (!Number.isInteger(days) || days < min || days > RETENTION_MAX) {
    const under = name === 'standard' ? '' : ` with profile ${name}`;
    throw new TypeError(`retentionDays must be a whole number from ${min} to ${RETENTION_MAX}${under}`);
  }
  return days;
}

const metaAt = (ms) => ({ ts: new Date(ms).toISOString(), id: () => ulid(ms) });

/**
 * Whether there is a ledger. Right after a rotation only rotated files exist.
 *
 * This looks without the lock, so writers and retention runs get in between.
 * The current file comes first: if it is renamed after that look, it was seen,
 * and if before, the listing that follows has its new name.
 */
async function hasRows(target) {
  const filled = async (file) => {
    try {
      return (await fs.promises.stat(file)).size > 0;
    } catch (err) {
      if (err.code !== 'ENOENT') throw err;
      return false; // renamed, or deleted by a retention run
    }
  };
  if (await filled(target)) return true;
  let rotated;
  try {
    rotated = await listRotated(target);
  } catch (err) {
    if (err.code !== 'ENOENT') throw err;
    return false; // no such directory
  }
  for (const f of rotated) if (await filled(f.path)) return true;
  // A retention run that deletes the last of them has written its record here.
  return filled(target);
}

/** Run one of the two implementations, alone on the ledger. */
async function change(target, onNdjson, onSqlite) {
  if (!await isSqlite(target)) return withFileLock(target, onNdjson);
  const db = await sqlite.openLedger(target);
  try {
    const result = await withTransaction(db, () => onSqlite(db));
    // In WAL mode the old content is also in the -wal file. No effect otherwise.
    await execWaiting(db, 'PRAGMA wal_checkpoint(TRUNCATE)');
    return result;
  } finally {
    db.close();
  }
}

/**
 * Remove rows older than `retentionDays`, or than what `profile` presets.
 * Resolves to { rows, unreadable }.
 */
async function purge(options) {
  const target = path.resolve(options.ledger);
  const days = retentionDays(options.retentionDays, options.profile);
  const now = options.now === undefined ? Date.now() : options.now;
  if (!await hasRows(target)) return { rows: 0, unreadable: 0 };
  const before = new Date(now - days * DAY_MS).toISOString();
  return change(target,
    () => ndjson.purge(target, before, days, metaAt(now)),
    (db) => sqlite.purge(db, before, days, metaAt(now)));
}

// --------------------------------------------------------------------------
// Erasure
// --------------------------------------------------------------------------

const ADDRESS = /^0x[0-9a-fA-F]{40}$/;

/** The network as rows carry it, from a network or from an address in it. */
function network(value) {
  const m = /^(.*?)(?:\/(\d+))?$/.exec(String(value).trim());
  const net = ipNet(m[1]);
  const width = net && net.includes(':') ? '64' : '24';
  if (net === null || (m[2] !== undefined && m[2] !== width)) {
    throw new TypeError('ip-net: expected an address, an IPv4 /24 or an IPv6 /64');
  }
  return net;
}

/**
 * The one selector given, as
 *   by      what goes into the record
 *   match   (row) => whether it is a row of this caller
 *   columns { column: value }, one of which every such row has
 *   text    what to look for in the path of other rows, lower case, or null
 */
function selector(options) {
  const given = ['did', 'ipNet', 'payer'].filter((k) => options[k] !== undefined);
  if (given.length !== 1) throw new TypeError('give one of did, ip-net and payer');
  if (options.did !== undefined) {
    const did = String(options.did).trim();
    if (!/^did:[a-z0-9]+:[\x21-\x7e]+$/.test(did)) throw new TypeError('did: expected a DID');
    const hash = sha256(did);
    return {
      by: 'did',
      text: did.toLowerCase(),
      columns: { did, claimed_did_sha256: hash, signer: did },
      match: (r) => r.did === did || r.claimed_did_sha256 === hash
        || r.signer === did || String(r.signer).startsWith(`${did}#`),
    };
  }
  if (options.payer !== undefined) {
    const payer = String(options.payer).trim();
    if (!ADDRESS.test(payer)) throw new TypeError('payer: expected 0x and 40 hex digits');
    const lower = payer.toLowerCase();
    return {
      by: 'payer', text: lower, columns: { payer: lower }, match: (r) => r.payer === lower,
    };
  }
  const net = network(options.ipNet);
  return { by: 'ip_net', text: null, columns: { ip_net: net }, match: (r) => r.ip_net === net };
}

function decoded(text) {
  try {
    return decodeURIComponent(text);
  } catch (_) {
    return text;
  }
}

/**
 * Erase every row of one caller.
 *
 * The same DID or address can also stand in the `path` of someone else's call
 * (GET /agents/did:...). Those rows are counted in `inPath` and stay, unless
 * `includePath` is set.
 *
 * Resolves to { rows, inPath, unreadable }.
 */
async function erase(options) {
  const target = path.resolve(options.ledger);
  const wanted = selector(options);
  const { match, text } = wanted;
  const now = options.now === undefined ? Date.now() : options.now;
  if (!await hasRows(target)) throw new Error(`no ledger at ${target}`);
  let inPath = 0;
  wanted.match = (row) => {
    if (match(row)) return true;
    if (text === null || !decoded(row.path).toLowerCase().includes(text)) return false;
    if (options.includePath) return true;
    inPath += 1;
    return false;
  };
  const result = await change(target,
    () => ndjson.erase(target, wanted, metaAt(now)),
    (db) => sqlite.erase(db, wanted, metaAt(now)));
  return Object.assign(result, { inPath });
}

// --------------------------------------------------------------------------
// The check
// --------------------------------------------------------------------------

/** Check the chain of a ledger; the result is described at verifyEntries. */
async function verifyChain(options) {
  const target = path.resolve(options.ledger);
  const { expect } = options;
  if (expect !== undefined && !HASH.test(String(expect).toLowerCase())) {
    throw new TypeError('expect: expected 64 hex digits');
  }
  let source;
  if (await isSqlite(target)) source = await sqlite.snapshot(target);
  // A ledger in use has a lock file: open the files while nobody writes. A copy
  // has none, and checking it should not leave one there.
  else if (fs.existsSync(`${target}.lock`)) {
    source = await withFileLock(target, () => ndjson.snapshot(target));
  } else source = await ndjson.snapshot(target);
  try {
    return await verifyEntries(source, { expect });
  } finally {
    await source.close();
  }
}

// --------------------------------------------------------------------------
// The retention run of ledger()
// --------------------------------------------------------------------------

/** `purge` in a worker thread: reading a large ledger must not hold up requests. */
function purgeInWorker(options, onStart) {
  return new Promise((resolve, reject) => {
    const worker = new Worker(path.join(__dirname, 'purge-worker.js'), { workerData: options });
    worker.once('message', (m) => (m.error ? reject(new Error(m.error)) : resolve(m.result)));
    worker.once('error', reject);
    worker.once('exit', (code) => reject(new Error(`retention run ended with ${code}`)));
    onStart(worker);
  });
}

/**
 * Run retention for these files now and once a day. Never throws; what fails
 * is counted and tried again the next day.
 */
function scheduleRetention(targets, days, now) {
  const counts = { purged: 0, retentionErrors: 0 };
  let running = null;
  // The daily run does not keep a process alive that wants to end. Once
  // somebody waits for the run it must, or the process ends during the wait.
  let awaited = false;
  let worker = null;

  async function run() {
    for (const target of targets) {
      try {
        const { rows } = await purgeInWorker(
          { ledger: target, retentionDays: days, now: now() },
          (w) => {
            worker = w;
            if (!awaited) w.unref();
          });
        counts.purged += rows;
      } catch (_) {
        counts.retentionErrors += 1;
      }
    }
  }
  function start() {
    if (!running) {
      running = run().finally(() => {
        running = null;
        worker = null;
        awaited = false;
      });
    }
    return running;
  }
  function wait() {
    if (!running) return null;
    awaited = true;
    if (worker) worker.ref();
    return running;
  }

  if (!targets.length) return { counts, start: async () => {}, stop: async () => {} };
  const first = setImmediate(start);
  const timer = setInterval(start, DAY_MS);
  first.unref();
  timer.unref();
  return {
    counts,
    async start() {
      start();
      await wait();
    },
    async stop() {
      clearImmediate(first);
      clearInterval(timer);
      await wait();
    },
  };
}

module.exports = {
  purge, erase, verifyChain, retentionDays, scheduleRetention, RETENTION_DEFAULT, PROFILES,
};
