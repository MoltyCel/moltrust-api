'use strict';
/**
 * One writer at a time, across processes.
 *
 * A chain breaks when two writers append after the same row, and a row is lost
 * when one process appends to a file that another is replacing. Node has no
 * file lock. SQLite brings one, taken from the operating system, which ends
 * with the process that holds it; a lock file with a process number in it would
 * be left behind by a crash. The NDJSON ledger therefore uses a small SQLite
 * file next to it (`<ledger>.lock`) for its lock only, and the SQLite ledger
 * locks itself.
 *
 * SQLite would wait for a lock by blocking the thread. These functions ask and
 * come back later instead, so waiting never holds up a request.
 */

const fs = require('fs');
const path = require('path');

// Long enough for an erasure in a large ledger. Rows that arrive meanwhile wait
// in the sink's queue.
const WAIT_MS = 300000;
const RETRY_MS = 20;

const SQLITE_BUSY = 5;
const SQLITE_CANTOPEN = 14;
const failedWith = (err, code) => Boolean(err) && (err.errcode & 0xff) === code;

/** Run a statement; while another connection is in the way, try again. */
async function execWaiting(db, sql) {
  const deadline = Date.now() + WAIT_MS;
  for (;;) {
    try {
      db.exec(sql);
      return;
    } catch (err) {
      if (!failedWith(err, SQLITE_BUSY) || Date.now() >= deadline) throw err;
    }
    await new Promise((resolve) => setTimeout(resolve, RETRY_MS));
  }
}

/**
 * A command run as root leaves files the service cannot write. Give a file the
 * owner of `like`, or of the directory if that does not exist.
 */
async function shareOwner(file, like) {
  if (typeof process.getuid !== 'function' || process.getuid() !== 0) return;
  const st = await fs.promises.stat(like).catch(() => fs.promises.stat(path.dirname(like)));
  await fs.promises.chown(file, st.uid, st.gid);
}

/**
 * Run `fn` as the only holder of the lock of the ledger file `target`.
 *
 * `orWithout`: where the lock file cannot be created, run `fn` all the same.
 * Only for appending. In a directory this process may not write to it cannot
 * replace or rotate the ledger either, and a row without a lock is better than
 * no row. Two processes that append there at once fork the chain, and the
 * check then says so.
 */
async function withFileLock(target, fn, { orWithout = false } = {}) {
  const { DatabaseSync } = require('node:sqlite');
  const lock = `${target}.lock`;
  let db;
  try {
    db = new DatabaseSync(lock);
  } catch (err) {
    if (orWithout && failedWith(err, SQLITE_CANTOPEN)) return fn();
    throw err;
  }
  try {
    // Nothing is ever stored in it, so it needs no journal file next to it.
    await execWaiting(db, 'PRAGMA journal_mode = MEMORY');
    await execWaiting(db, 'BEGIN EXCLUSIVE');
    await shareOwner(lock, target);
    return await fn();
  } finally {
    db.close();
  }
}

/** Run `fn` in a write transaction of an open SQLite ledger. */
async function withTransaction(db, fn) {
  await execWaiting(db, 'BEGIN IMMEDIATE');
  try {
    const result = await fn();
    await execWaiting(db, 'COMMIT');
    return result;
  } catch (err) {
    try { db.exec('ROLLBACK'); } catch (_) { /* SQLite has rolled back already */ }
    throw err;
  }
}

module.exports = { execWaiting, shareOwner, withFileLock, withTransaction };
