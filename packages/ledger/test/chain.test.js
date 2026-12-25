'use strict';
// The hash chain and `erase` (LEDGER-DATENSCHUTZ-1221, criterion 2): an erased
// ledger still verifies, a tampered one does not. Run daily against the
// deployed checkout by the invariant c-ledger-chain-verifiable.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { DatabaseSync } = require('node:sqlite');

const { erase, purge, verifyChain } = require('..');
const { exportCsv } = require('../export');
const { rotatedPath } = require('../rotate');
const {
  CLI, NOW, KINDS, at, row, write, book, stored, bytes, cli,
} = require('./book');

const DID = 'did:web:agent.example';
const OTHER = 'did:web:other.example';
const PAYER = '0xabcdef1111111111111111111111111111111111';
const sha = (s) => crypto.createHash('sha256').update(s, 'utf8').digest('hex');
const codes = (r) => r.problems.map((p) => p.code);

/** Seven rows over three days; three belong to DID. */
const rows = () => [
  row({ ts: at(2), did: OTHER, id_level: 'moltrust' }),
  row({ ts: at(2), did: DID, id_level: 'moltrust', trust_score: 75.5, credential_types: ['A', 'Zürich'] }),
  row({ ts: at(1), claimed_did_sha256: sha(DID), id_level: 'claimed' }),
  row({ ts: at(1), payer: PAYER, amount: '10000', id_level: 'payment' }),
  row({ ts: at(0), ip_net: '2001:db8:1:2::' }),
  row({ ts: at(0), signer: `${DID}#key-1`, id_level: 'signed' }),
  row({ ts: at(0), path: `/agents/${encodeURIComponent(DID)}`, did: OTHER }),
];

for (const kind of KINDS) {
  test(`${kind}: prev is the SHA-256 of the row before, across files and restarts`, async () => {
    const file = await book(kind, rows());
    await write(kind, file, [row()]); // a new process on the same ledger
    const got = await stored(file);
    assert.equal(got.length, 8);
    assert.equal(got[0].prev, null);
    const r = await verifyChain({ ledger: file });
    assert.deepEqual(r.problems, []);
    assert.equal(r.ok, true);
    assert.equal(r.rows, 8);
    if (kind === 'ndjson') {
      assert.equal(fs.readdirSync(path.dirname(file)).filter((n) => n.endsWith('.ndjson')).length, 3);
      const lines = got.map((x) => JSON.stringify(x));
      got.slice(1).forEach((x, i) => assert.equal(x.prev, sha(lines[i])));
    }
  });

  test(`${kind}: erase by DID removes the rows, records it, and the chain verifies`, async () => {
    const file = await book(kind, rows());
    const before = await stored(file);
    const { head } = await verifyChain({ ledger: file });

    const r = cli(['erase', '--did', DID, '--ledger', file]);
    assert.equal(r.code, 0, r.err);
    assert.match(r.out, /^3 rows erased/);
    assert.match(r.err, /1 rows of other callers have it in their path/);

    const after = await stored(file);
    assert.equal(after.length, before.length + 1, 'one record appended');
    for (const i of [1, 2, 5]) {
      const left = Object.entries(after[i]).filter(([, v]) => v !== null).map(([k]) => k);
      assert.deepEqual(left, ['v', 'ts', 'reason', 'prev', 'chain'], 'nothing else of the row is left');
      assert.equal(after[i].reason, 'erased');
      assert.equal(after[i].chain.hash, before[i + 1] ? before[i + 1].prev : undefined);
    }
    for (const i of [0, 3, 4, 6]) assert.deepEqual(after[i], before[i], 'other rows are untouched');

    const record = after.at(-1);
    assert.equal(record.reason, 'erasure');
    assert.equal(record.chain.by, 'did');
    assert.equal(record.chain.erased.length, 3);
    // The record must not say who asked, in clear or as a hash.
    const raw = bytes(file);
    assert.ok(!JSON.stringify(record).includes(DID) && !raw.includes(sha(DID)), 'the hash of the DID is gone');
    assert.ok(!raw.includes(`"did":"${DID}"`) && !raw.includes(`${DID}#key-1`));
    for (const i of [1, 2, 5]) assert.ok(!raw.includes(before[i].id), 'ids are gone from the bytes on disk');

    const v = cli(['verify-chain', '--ledger', file, '--expect', head]);
    assert.equal(v.code, 0, v.out);
    assert.match(v.out, /^OK: 4 rows, 3 erased, 1 erasure and retention rows\nhead [0-9a-f]{64}\n$/);

    await write(kind, file, [row()]);
    assert.equal((await verifyChain({ ledger: file })).ok, true, 'and it goes on after that');
    assert.equal((await erase({ ledger: file, did: DID, now: NOW })).rows, 0, 'a second run finds nothing');
  });

  test(`${kind}: erase by network, by payer, and with --include-path`, async () => {
    const file = await book(kind, rows());
    const run = async (o) => (await erase(Object.assign({ ledger: file, now: NOW }, o))).rows;
    assert.equal(await run({ ipNet: '2001:db8:1:2::/64' }), 1);
    assert.equal(await run({ payer: `0x${PAYER.slice(2).toUpperCase()}` }), 1);
    assert.equal(await run({ did: DID, includePath: true }), 4);
    assert.equal(await run({ ipNet: '203.0.113.77' }), 1, 'an address stands for its network');
    assert.ok(!bytes(file).includes(PAYER));
    const v = await verifyChain({ ledger: file });
    assert.deepEqual([v.ok, v.rows, v.erased, v.controls], [true, 0, 7, 4]);
  });

  test(`${kind}: every kind of tampering turns the check red`, async () => {
    // Each case edits a ledger that holds rows, erased rows and a record.
    const cases = {
      'a field changed': ['broken_link', { set: [0, { status: 500 }] }],
      'a row deleted': ['broken_link', { drop: [3] }],
      'the first row deleted': ['missing_start', { drop: [0] }],
      'two rows swapped': ['broken_link', { swap: [3, 4] }],
      'an erased row filled again': ['broken_link', { set: [1, { did: OTHER, chain: null, reason: 'ok' }] }],
      'an erased row given another time': ['erased_without_record', { set: [1, { ts: at(9) }] }],
      'an erased row given content': ['erased_without_record', { set: [1, { ua: 'x' }] }],
      'a row made to look erased': ['erased_without_record', { fake: 3 }],
      'the record emptied': ['erased_without_record', { set: [7, { chain: { by: 'did', erased: [] } }] }],
      'an unlinked row': ['broken_link', { set: [4, { prev: null }] }],
    };
    for (const [name, [code, how]] of Object.entries(cases)) {
      const file = await book(kind, rows());
      await erase({ ledger: file, did: DID, now: NOW });
      await write(kind, file, [row(), row()]);
      assert.equal((await verifyChain({ ledger: file })).ok, true);
      await tamper(kind, file, how);
      const r = await verifyChain({ ledger: file });
      assert.equal(r.ok, false, `${name}: must be red`);
      assert.ok(codes(r).includes(code), `${name}: ${JSON.stringify(r.problems)}`);
      const c = cli(['verify-chain', '--ledger', file]);
      assert.equal(c.code, 1, name);
      assert.match(c.out, /^NOT OK/);
    }
  });

  test(`${kind}: a cut at the end shows only against a head kept elsewhere`, async () => {
    const file = await book(kind, rows());
    const { head } = await verifyChain({ ledger: file });
    await tamper(kind, file, { drop: [6] });
    assert.equal((await verifyChain({ ledger: file })).ok, true, 'the known limit of the chain');
    const r = await verifyChain({ ledger: file, expect: head });
    assert.deepEqual(codes(r), ['expected_not_found']);
  });
}

/** Edit stored rows directly, the way someone with write access would. */
async function tamper(kind, file, { set, drop, swap, fake }) {
  let all = await stored(file);
  if (set) Object.assign(all[set[0]], set[1]);
  if (fake !== undefined) {
    const old = all[fake];
    const hash = all[fake + 1].prev;
    for (const k of Object.keys(old)) if (!['v', 'ts', 'prev'].includes(k)) old[k] = null;
    Object.assign(old, { reason: 'erased', chain: { hash } });
  }
  if (swap) [all[swap[0]], all[swap[1]]] = [all[swap[1]], all[swap[0]]];
  if (drop) all = all.filter((_, i) => !drop.includes(i));
  for (const r of all) if (r.chain === null) delete r.chain;
  if (kind === 'ndjson') {
    for (const n of fs.readdirSync(path.dirname(file))) {
      if (n.endsWith('.ndjson')) fs.unlinkSync(path.join(path.dirname(file), n));
    }
    fs.writeFileSync(file, all.map((r) => `${JSON.stringify(r)}\n`).join(''));
    return;
  }
  const db = new DatabaseSync(file);
  db.exec('DELETE FROM ledger');
  for (const r of all) {
    const o = Object.assign({}, r, { chain: r.chain ? JSON.stringify(r.chain) : null });
    const names = Object.keys(o);
    db.prepare(`INSERT INTO ledger (${names.join(', ')}) VALUES (${names.map(() => '?').join(', ')})`)
      .run(...Object.values(o));
  }
  db.close();
}

test('a line that is not a row, and an empty ledger, are red', async () => {
  const file = await book('ndjson', [row(), row()]);
  fs.appendFileSync(file, 'garbage\n');
  await write('ndjson', file, [row()]);
  assert.deepEqual(codes(await verifyChain({ ledger: file })), ['unreadable', 'broken_link']);
  fs.writeFileSync(file, '');
  assert.deepEqual(codes(await verifyChain({ ledger: file })), ['empty']);
  assert.equal(cli(['verify-chain', '--ledger', `${file}.none`]).code, 1);
});

test('a row cut off by a crash is taken off, and the chain goes on', async () => {
  const file = await book('ndjson', [row(), row()]);
  fs.appendFileSync(file, '{"v":1,"ts":"2026-12-22T1');
  await write('ndjson', file, [row()]);
  // Complete but for its line feed: kept.
  fs.truncateSync(file, fs.statSync(file).size - 1);
  await write('ndjson', file, [row()]);
  const r = await verifyChain({ ledger: file });
  assert.deepEqual([r.ok, r.rows], [true, 4]);
});

test('an erasure interrupted after its record is reported and can be repeated', async () => {
  const file = await book('ndjson', rows());
  const day = fs.readdirSync(path.dirname(file)).find((n) => /ledger\.2026-12-20\./.test(n));
  const old = fs.readFileSync(path.join(path.dirname(file), day));
  await erase({ ledger: file, did: DID, now: NOW });
  fs.writeFileSync(path.join(path.dirname(file), day), old); // as if never replaced
  assert.deepEqual(codes(await verifyChain({ ledger: file })), ['unfinished_removal']);
  assert.equal((await erase({ ledger: file, did: DID, now: NOW })).rows, 1);
  assert.equal((await verifyChain({ ledger: file })).ok, true);
});

test('an erasure of more rows than one record holds', async () => {
  const many = Array.from({ length: 1201 }, () => row({ did: DID }));
  for (const kind of KINDS) {
    const file = await book(kind, [row(), ...many, row()]);
    assert.equal((await erase({ ledger: file, did: DID, now: NOW })).rows, 1201);
    const r = await verifyChain({ ledger: file });
    assert.deepEqual([r.ok, r.rows, r.erased, r.controls], [true, 2, 1201, 3]);
  }
});

test('processes write while others erase and purge: no row lost, the chain holds', async () => {
  for (const kind of KINDS) {
    const file = await book(kind, [row({ ts: at(100) }), row({ did: DID })]);
    const writer = `
      const s = require(${JSON.stringify(path.join(__dirname, '..', 'sinks.js'))})
        .${kind}Sink(${JSON.stringify(file)});
      const { row } = require(${JSON.stringify(path.join(__dirname, 'book.js'))});
      (async () => {
        for (let i = 0; i < 150; i += 1) {
          s.write(row({ id: process.argv[1] + i, did: i % 10 ? null : ${JSON.stringify(DID)} }));
          await s.flush();
        }
        if (s.stats().errors) process.exit(1);
      })();`;
    const run = (args) => new Promise((resolve) => {
      spawn(process.execPath, ['--no-warnings', ...args], { stdio: ['ignore', 'ignore', 'inherit'] }).on('exit', resolve);
    });
    const exits = await Promise.all([
      run(['-e', writer, 'p']), run(['-e', writer, 'q']), run(['-e', writer, 'r']),
      run([CLI, 'erase', '--did', DID, '--ledger', file]),
      run([CLI, 'erase', '--did', DID, '--ledger', file]),
      purge({ ledger: file, now: NOW }).then(() => 0),
      // A check in between sees one consistent state, never half an erasure.
      ...Array.from({ length: 4 }, () => run([CLI, 'verify-chain', '--ledger', file])),
    ]);
    assert.deepEqual(exits, Array(10).fill(0), kind);
    const r = await verifyChain({ ledger: file });
    assert.deepEqual(r.problems, [], kind);
    assert.equal(r.rows + r.erased, 451, `${kind}: 450 written, 1 kept, 1 past its time`);
    assert.equal((await stored(file)).filter((x) => x.id && /^[pqr]\d/.test(x.id) && !x.did).length, 405);
  }
});

/**
 * Run `fn` and call `hook(n)` after its n-th look at a file or directory, the
 * moments at which another process can get in between.
 */
async function interrupted(fn, hook) {
  const names = ['stat', 'access', 'open', 'readdir'];
  const real = names.map((name) => fs.promises[name]);
  let n = 0;
  let busy = false;
  names.forEach((name, i) => {
    fs.promises[name] = async (...args) => {
      const settled = await real[i].apply(fs.promises, args).then((value) => ({ value }), (err) => ({ err }));
      if (!busy) {
        busy = true;
        n += 1;
        await hook(n, name);
        busy = false;
      }
      if (settled.err) throw settled.err;
      return settled.value;
    };
  });
  try {
    return await fn();
  } finally {
    names.forEach((name, i) => { fs.promises[name] = real[i]; });
  }
}

/** Rename the current file as a writer does: only while the lock is free. */
function rotateIfFree(file) {
  const db = new DatabaseSync(`${file}.lock`);
  try {
    db.exec('BEGIN EXCLUSIVE');
    fs.renameSync(file, rotatedPath(file, '2026-12-22', 9));
    return true;
  } catch (err) {
    if ((err.errcode & 0xff) !== 5) throw err; // SQLITE_BUSY
    return false;
  } finally {
    db.close();
  }
}

test('a rotation at any moment before the lock hides the ledger from neither erase nor purge', async () => {
  const runs = {
    erase: (file) => erase({ ledger: file, did: DID, now: NOW }),
    purge: (file) => purge({ ledger: file, now: NOW }),
  };
  for (const [name, run] of Object.entries(runs)) {
    let moments = 0;
    for (let rotated = true; rotated;) {
      const file = await book('ndjson', [row({ ts: at(name === 'purge' ? 100 : 0), did: DID })]);
      rotated = false;
      const { rows: gone } = await interrupted(() => run(file), (n) => {
        if (n === moments + 1) rotated = rotateIfFree(file);
      });
      assert.equal(gone, 1, `${name}, rotation after look ${moments + 1}`);
      assert.equal((await verifyChain({ ledger: file })).ok, true);
      if (rotated) moments += 1;
    }
    assert.ok(moments >= 2, `${name}: ${moments} moments tried`);
  }
});

/** Run `fn` with a whole retention run right after it has listed the directory. */
function duringPurge(file, fn) {
  let done = false;
  return interrupted(fn, async (n, name) => {
    if (done || name !== 'readdir') return;
    done = true;
    assert.equal((await purge({ ledger: file, now: NOW })).rows, 1);
  });
}

test('a file that a retention run deletes meanwhile does not hide the ledger from erase', async () => {
  // Right after a rotation: two rotated files, no current one.
  const file = await book('ndjson', [row({ ts: at(100) }), row({ did: DID })]);
  assert.equal(rotateIfFree(file), true);
  assert.equal((await duringPurge(file, () => erase({ ledger: file, did: DID, now: NOW }))).rows, 1);
  assert.equal((await verifyChain({ ledger: file })).ok, true);

  // Nothing but the record of the retention run is left.
  const last = await book('ndjson', [row({ ts: at(100), did: DID })]);
  assert.equal(rotateIfFree(last), true);
  assert.equal((await duringPurge(last, () => erase({ ledger: last, did: DID, now: NOW }))).rows, 0);
  assert.equal((await verifyChain({ ledger: last })).ok, true);
});

test('a file that a retention run deletes meanwhile does not stop an export', async () => {
  const old = row({ ts: at(100) });
  const file = await book('ndjson', [old, row({ did: DID })]);
  let csv = '';
  const out = { write: (text, _, done) => { csv += text; done(); } };
  const report = await duringPurge(file,
    () => exportCsv({ ledger: file, from: '2026-01-01', to: '2026-12-31', out }));
  assert.deepEqual([report.rows, report.unreadable], [1, 0]);
  assert.ok(csv.includes(DID) && !csv.includes(old.id));
});

test('a DID with characters that JSON or a pattern would change is found', async () => {
  for (const kind of KINDS) {
    for (const did of ['did:web:a.example"\\x', 'did:web:a+b(c)[d]*', 'did:web:localhost%3A8443']) {
      const near = did.replace('.', 'x').replace('+', '');
      const file = await book(kind, [row({ did }), row({ claimed_did_sha256: sha(did) }), row({ did: `${near}z` })]);
      assert.equal((await erase({ ledger: file, did, now: NOW })).rows, 2, `${kind} ${did}`);
      assert.equal((await verifyChain({ ledger: file })).ok, true);
    }
  }
});

test('sqlite: a check that meets a writer waits for it', async () => {
  const file = await book('sqlite', rows());
  const db = new DatabaseSync(file);
  db.exec('BEGIN EXCLUSIVE');
  setTimeout(() => { db.exec('COMMIT'); db.close(); }, 200);
  assert.equal((await verifyChain({ ledger: file })).ok, true);
});

test('selectors are checked before anything is erased', async () => {
  const file = await book('ndjson', rows());
  const before = bytes(file);
  for (const args of [[], ['--did', 'agent.example'], ['--payer', '0x12'], ['--ip-net', 'example.org'],
    ['--ip-net', '203.0.113.0/16'], ['--ip-net', '2001:db8::/24'], ['--did', DID, '--payer', PAYER]]) {
    const r = cli(['erase', '--ledger', file, ...args]);
    assert.equal(r.code, 2, `${args}: ${r.err}`);
  }
  assert.equal(cli(['verify-chain', '--ledger', file, '--expect', 'abc']).code, 2);
  assert.equal(cli(['erase', '--did', DID, '--ledger', `${file}.none`]).code, 1);
  assert.equal(bytes(file), before);
});
