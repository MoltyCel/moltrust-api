'use strict';
/**
 * The NDJSON ledger as a chain: appending with `prev`, and removing rows.
 *
 * Every function here that changes a file expects the caller to hold the lock
 * of the ledger (lock.js).
 */

const fs = require('fs');
const { listRotated } = require('./rotate');
const { lineBlocks, openNdjson } = require('./export');
const { shareOwner } = require('./lock');
const {
  kindOf, parse, lineHash, linkHash, erasedLine, removalRows,
} = require('./chain');

const LF = 0x0a;

/** The files of a ledger, oldest first, the current one last if it exists. */
async function files(target) {
  const out = (await listRotated(target)).map((f) => f.path);
  try {
    await fs.promises.access(target);
    out.push(target);
  } catch (err) {
    if (err.code !== 'ENOENT') throw err;
  }
  return out;
}

// --------------------------------------------------------------------------
// The head: the hash the next row has to carry
// --------------------------------------------------------------------------

/**
 * The last line of a file, or null for an empty one. A line without its line
 * feed was cut off by a crash or a full disk. If it is a whole row it gets the
 * line feed, otherwise it is taken off: appending after it would spoil the
 * next row as well, and it was never part of the chain.
 */
async function lastLine(file) {
  const handle = await fs.promises.open(file, 'r');
  let tail;
  let size;
  try {
    ({ size } = await handle.stat());
    for (let want = 1 << 16; ; want *= 2) {
      const length = Math.min(want, size);
      const { buffer } = await handle.read(Buffer.alloc(length), 0, length, size - length);
      tail = buffer;
      // Two line feeds: one ends the last line, one ends the line before it.
      if (length === size || tail.lastIndexOf(LF, tail.length - 2) !== -1) break;
    }
  } finally {
    await handle.close();
  }
  if (size === 0) return null;
  if (tail[tail.length - 1] !== LF) {
    const start = tail.lastIndexOf(LF) + 1;
    const line = tail.toString('utf8', start);
    if (kindOf(parse(line)) !== null) {
      await fs.promises.appendFile(file, '\n');
      return line;
    }
    await fs.promises.truncate(file, size - (tail.length - start));
    return lastLine(file);
  }
  const end = tail.length - 1;
  return tail.toString('utf8', tail.lastIndexOf(LF, end - 1) + 1, end);
}

async function readHead(target) {
  for (const file of (await files(target)).reverse()) {
    const line = await lastLine(file);
    if (line !== null) return linkHash(line, parse(line));
  }
  return null;
}

/**
 * Remembers the head between batches. Another process may have written or
 * replaced the file in the meantime; inode, size and time tell, and then the head is
 * read again.
 */
function headKeeper(target) {
  let known = null;
  const identity = async () => {
    try {
      const st = await fs.promises.stat(target);
      return `${st.dev}:${st.ino}:${st.size}:${st.mtimeMs}`;
    } catch (_) {
      return null;
    }
  };
  return {
    async get() {
      const id = await identity();
      if (known && id !== null && known.id === id) return known.head;
      return readHead(target);
    },
    async set(head) { known = { id: await identity(), head }; },
    forget() { known = null; },
  };
}

/** Rows with `prev` filled in, as lines without line feed, and the new head. */
function link(rows, head) {
  let previous = head;
  const lines = rows.map((row) => {
    // A copy: the same row object goes to every sink, each with its own chain.
    // The loop takes half the time of a spread here.
    const linked = {};
    for (const key in row) linked[key] = row[key];
    linked.prev = previous;
    const line = JSON.stringify(linked);
    previous = lineHash(line);
    return line;
  });
  return { lines, head: previous };
}

// --------------------------------------------------------------------------
// Reading
// --------------------------------------------------------------------------

/** All lines of one file, in arrays. */
async function* linesOf(file) {
  const handle = await fs.promises.open(file, 'r');
  try {
    yield* lineBlocks(handle, (await handle.stat()).size);
  } finally {
    await handle.close();
  }
}

/** The source for verifyEntries, on the files as they are now. */
async function snapshot(target) {
  const { files: opened, close } = await openNdjson(target);
  async function* rows() {
    for (const f of opened) {
      let number = 0;
      for await (const lines of lineBlocks(f.handle, Number(f.stat.size))) {
        yield lines.map((line) => {
          number += 1;
          return { line, at: `${f.path}:${number}` };
        });
      }
    }
  }
  return { rows, controls: rows, close };
}

// --------------------------------------------------------------------------
// Removing
// --------------------------------------------------------------------------

/**
 * Replace a file by its lines run through `change`, which returns a line or
 * null to leave it out. The new file is complete on disk before it takes the
 * name, with the owner and mode of the old one: a command run as root must not
 * lock the service out of its own ledger.
 */
async function rewrite(file, change) {
  const temp = `${file}.tmp`;
  const st = await fs.promises.stat(file);
  await fs.promises.rm(temp, { force: true });
  const out = await fs.promises.open(temp, 'wx', 0o600);
  try {
    for await (const lines of linesOf(file)) {
      let text = '';
      for (const line of lines) {
        const next = change(line);
        if (next !== null) text += `${next}\n`;
      }
      if (text) await out.writeFile(text);
    }
    await out.chmod(st.mode & 0o7777);
    const mine = await out.stat();
    if (mine.uid !== st.uid || mine.gid !== st.gid) await out.chown(st.uid, st.gid);
    await out.sync();
    await out.close();
    await fs.promises.rename(temp, file);
  } catch (err) {
    await out.close().catch(() => {});
    await fs.promises.rm(temp, { force: true });
    throw err;
  }
}

async function appendRemoval(target, reason, chain, erased, meta) {
  const like = (await files(target)).pop();
  const { lines } = link(removalRows(reason, chain, erased, meta), await readHead(target));
  const handle = await fs.promises.open(target, 'a', 0o640);
  try {
    await handle.writeFile(lines.map((l) => `${l}\n`).join(''));
    await handle.sync();
    await shareOwner(target, like);
  } finally {
    await handle.close();
  }
}

/** A crash during `rewrite` leaves a copy of the rows behind. */
async function dropLeftovers(target) {
  for (const file of [...await files(target), target]) {
    await fs.promises.rm(`${file}.tmp`, { force: true });
  }
}

/** Swaps the lines whose hash is in `erased` for their erased form. */
function eraser(erased) {
  const hashes = new Set(erased.map(([hash]) => hash));
  return (line) => {
    const hash = lineHash(line);
    if (!hashes.has(hash)) return line;
    const row = parse(line);
    return erasedLine(row.ts, row.prev, hash);
  };
}

// `ts` stands second in every row, so its age is readable without parsing.
const TS = /^\{"v":1,"ts":"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)",.*\}$/s;

const escaped = (text) => text.replace(/[\\^$.*+?()[\]{}|]/g, '\\$&');

/**
 * Erase the rows of `wanted` (privacy.js). Only lines that contain one of its
 * values are parsed, or that contain a percent sign and may hide it.
 */
async function erase(target, wanted, meta) {
  const texts = Object.values(wanted.columns);
  if (wanted.text !== null) texts.push(wanted.text, '%');
  // As they stand in a JSON line.
  const candidate = new RegExp(
    texts.map((t) => escaped(JSON.stringify(t).slice(1, -1))).join('|'), 'i');
  await dropLeftovers(target);
  const erased = [];
  const affected = [];
  let unreadable = 0;
  for (const file of await files(target)) {
    const before = erased.length;
    for await (const lines of linesOf(file)) {
      for (const line of lines) {
        if (!TS.test(line)) unreadable += 1;
        if (!candidate.test(line)) continue;
        const row = parse(line);
        if (kindOf(row) === 'row' && wanted.match(row)) erased.push([lineHash(line), row.ts]);
      }
    }
    if (erased.length > before) affected.push(file);
  }
  if (erased.length) {
    await appendRemoval(target, 'erasure', { by: wanted.by }, erased, meta);
    const change = eraser(erased);
    for (const file of affected) await rewrite(file, change);
  }
  return { rows: erased.length, unreadable };
}

/**
 * Remove the rows older than `before` (a timestamp as in `ts`).
 *
 * They normally form the start of the ledger, which is cut off. A row further
 * back can be older than the ones before it when the clock was set; such a row
 * is erased in place. A line without a readable `ts` goes with its successor.
 */
async function purge(target, before, retentionDays, meta) {
  await dropLeftovers(target);
  const all = await files(target);
  const counts = new Map(); // file -> lines
  let position = 0;
  let cut = 0; // lines to take off the front
  let last = null; // hash of the last of them
  let candidate = null;
  let open = true; // still in the expired start
  let rows = 0;
  let unreadable = 0;
  const erased = [];
  for (const file of all) {
    const start = position;
    for await (const lines of linesOf(file)) {
      for (const line of lines) {
        position += 1;
        const m = TS.exec(line);
        if (!m) {
          unreadable += 1;
          continue;
        }
        const expired = m[1] < before;
        if (!expired) {
          open = false;
        } else if (open) {
          cut = position;
          candidate = line;
          if (!line.includes('"chain":{')) rows += 1;
        } else if (kindOf(parse(line)) === 'row') {
          erased.push([lineHash(line), m[1]]);
        }
      }
    }
    counts.set(file, position - start);
  }
  // Control rows hold nothing personal. Alone they are no reason to rewrite.
  if (rows + erased.length === 0) return { rows: 0, unreadable };
  if (rows === 0) cut = 0;
  if (cut) last = linkHash(candidate, parse(candidate));

  await appendRemoval(target, 'retention',
    { retention_days: retentionDays, before, rows: rows + erased.length, last }, erased, meta);

  const change = eraser(erased);
  let left = cut;
  for (const file of all) {
    const drop = Math.min(left, counts.get(file));
    left -= drop;
    if (drop === counts.get(file) && file !== target) {
      await fs.promises.unlink(file);
    } else if (drop || erased.length) {
      let number = 0;
      await rewrite(file, (line) => {
        number += 1;
        return number <= drop ? null : change(line);
      });
    }
  }
  return { rows: rows + erased.length, unreadable };
}

module.exports = {
  files, headKeeper, link, snapshot, erase, purge,
};
