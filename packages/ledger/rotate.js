'use strict';
/**
 * Rotation of the NDJSON ledger file, by size and by day (UTC).
 *
 *   ledger.ndjson                    the file being written, always this name
 *   ledger.2026-12-21.0001.ndjson    rotated: day of its first row, number
 *   ledger.2026-12-21.0002.ndjson
 *
 * Two rules shape the code. Rotation never costs a row: if the rename fails,
 * writing goes on in the current file and the failure is counted. And rotation
 * never overwrites a file, also when several processes (Node cluster) write to
 * the same path: the rotated name is reserved with an exclusive create before
 * the rename. Without the reservation two processes could pick the same free
 * number, and the second rename would replace a full file with a small one.
 */

const fs = require('fs');
const path = require('path');

const DEFAULT_MAX_BYTES = 100 * 1024 * 1024;
const DAY = /^\d{4}-\d{2}-\d{2}$/;

/** The `rotate` option of the NDJSON sink, checked. null means: no rotation. */
function rotationOptions(spec) {
  if (spec === false) return null;
  if (spec !== undefined && (spec === null || typeof spec !== 'object')) {
    throw new TypeError('rotate must be false or { maxBytes, daily }');
  }
  const o = Object.assign({ maxBytes: DEFAULT_MAX_BYTES, daily: true }, spec);
  for (const k of Object.keys(o)) {
    if (k !== 'maxBytes' && k !== 'daily') throw new TypeError(`rotate: unknown option ${k}`);
  }
  if (!Number.isSafeInteger(o.maxBytes) || o.maxBytes < 1) {
    throw new TypeError('rotate.maxBytes must be a positive integer');
  }
  if (typeof o.daily !== 'boolean') throw new TypeError('rotate.daily must be true or false');
  return o;
}

function parts(target) {
  const ext = path.extname(target);
  return { dir: path.dirname(target), stem: path.basename(target, ext), ext };
}

function rotatedPath(target, day, seq) {
  const { dir, stem, ext } = parts(target);
  return path.join(dir, `${stem}.${day}.${String(seq).padStart(4, '0')}${ext}`);
}

/** Rotated files of a ledger, oldest first: [{ path, day, seq }]. */
async function listRotated(target) {
  const { dir, stem, ext } = parts(target);
  const out = [];
  for (const name of await fs.promises.readdir(dir)) {
    if (!name.startsWith(`${stem}.`) || !name.endsWith(ext)) continue;
    const middle = name.slice(stem.length + 1, name.length - ext.length);
    const m = /^(\d{4}-\d{2}-\d{2})\.(\d{4,})$/.exec(middle);
    if (m) out.push({ path: path.join(dir, name), day: m[1], seq: Number(m[2]) });
  }
  return out.sort((a, b) => (a.day === b.day ? a.seq - b.seq : (a.day < b.day ? -1 : 1)));
}

function dayOf(ts) {
  const day = String(ts).slice(0, 10);
  return DAY.test(day) ? day : null;
}

/**
 * Size and day of the current file. The day is that of its first row, read
 * from the file, so a restart does not forget it. Only a regular file is ever
 * rotated: size 0 is reported for a missing path, a directory or a device.
 */
async function probe(target) {
  let st;
  try {
    st = await fs.promises.stat(target);
  } catch (_) {
    return { size: 0, day: null };
  }
  if (!st.isFile() || st.size === 0) return { size: 0, day: null };
  let day = null;
  try {
    const fh = await fs.promises.open(target, 'r');
    try {
      const { buffer, bytesRead } = await fh.read(Buffer.alloc(256), 0, 256, 0);
      const m = /"ts":"(\d{4}-\d{2}-\d{2})T/.exec(buffer.toString('utf8', 0, bytesRead));
      if (m) day = m[1];
    } finally {
      await fh.close();
    }
  } catch (_) { /* not readable: the modification time below */ }
  return { size: st.size, day: day || st.mtime.toISOString().slice(0, 10) };
}

/** Move the current file to the next free rotated name. */
async function rotate(target, day) {
  const taken = (await listRotated(target)).filter((f) => f.day === day);
  let seq = taken.length ? taken[taken.length - 1].seq + 1 : 1;
  let name;
  for (;;) {
    name = rotatedPath(target, day, seq);
    try {
      await (await fs.promises.open(name, 'wx', 0o640)).close();
      break;
    } catch (err) {
      if (err.code !== 'EEXIST') throw err;
      seq += 1;
    }
  }
  try {
    await fs.promises.rename(target, name);
  } catch (err) {
    await fs.promises.unlink(name).catch(() => {});
    // Another process rotated first; the file it left behind is the new one.
    if (err.code !== 'ENOENT') throw err;
  }
}

module.exports = {
  rotationOptions, listRotated, rotatedPath, probe, rotate, dayOf, DEFAULT_MAX_BYTES,
};
