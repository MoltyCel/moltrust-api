'use strict';
// Retention (LEDGER-DATENSCHUTZ-1221, criterion 1): rows older than
// retentionDays are gone from every file, younger ones stay, the chain holds.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const { ledger, purge, verifyChain } = require('..');
const { startApp, request, tmpdir, settle } = require('./helpers');
const {
  NOW, DAY, KINDS, at, row, write, book, stored, bytes, cli,
} = require('./book');
const { serveOptions } = require('../serve-cli');
const f = require('./fixtures');

const dataRows = (all) => all.filter((r) => r.id !== null && r.chain === undefined);
const records = (all) => all.filter((r) => r.reason === 'retention');
const ledgerFiles = (file) => fs.readdirSync(path.dirname(file)).filter((n) => /\.(ndjson|db)$/.test(n)).sort();

for (const kind of KINDS) {
  test(`${kind}: rows past the limit go, the row on the limit stays, the chain holds`, async () => {
    const old = [row({ ts: at(120) }), row({ ts: at(91) }), row({ ts: new Date(NOW - 90 * DAY - 1).toISOString() })];
    const kept = [row({ ts: at(90) }), row({ ts: at(1) }), row()];
    const file = await book(kind, [...old, ...kept]);
    assert.deepEqual(await purge({ ledger: file, retentionDays: 90, now: NOW }), { rows: 3, unreadable: 0 });

    const all = await stored(file);
    assert.deepEqual(dataRows(all).map((r) => r.id), kept.map((r) => r.id));
    const raw = bytes(file);
    for (const r of old) assert.ok(!raw.includes(r.id), 'gone from the bytes on disk, not only from the table');
    const [record] = records(all);
    assert.deepEqual([record.chain.retention_days, record.chain.rows, record.chain.last],
      [90, 3, all[0].prev]);
    const r = await verifyChain({ ledger: file });
    assert.deepEqual([r.problems, r.ok], [[], true]);

    // Silence probe: nothing is due, nothing is touched.
    const before = bytes(file);
    assert.equal((await purge({ ledger: file, retentionDays: 90, now: NOW })).rows, 0);
    assert.equal(bytes(file), before);

    await write(kind, file, [row()]);
    assert.equal((await purge({ ledger: file, retentionDays: 7, now: NOW + 3 * DAY })).rows, 1, 'a second cut');
    assert.equal((await purge({ ledger: file, retentionDays: 7, now: NOW + 30 * DAY })).rows, 3, 'down to none');
    await write(kind, file, [row({ ts: at(-30) })]);
    const end = await verifyChain({ ledger: file });
    assert.deepEqual([end.problems, end.rows], [[], 1]);
  });

  test(`${kind}: rows gone without a retention row are reported`, async () => {
    const file = await book(kind, [row({ ts: at(100) }), row({ ts: at(99) }), row({ ts: at(98) }), row()]);
    await purge({ ledger: file, retentionDays: 90, now: NOW });
    if (kind === 'ndjson') {
      const lines = fs.readFileSync(file, 'utf8').split('\n');
      fs.writeFileSync(file, lines.slice(1).join('\n'));
    } else {
      const { DatabaseSync } = require('node:sqlite');
      const db = new DatabaseSync(file);
      db.exec('DELETE FROM ledger WHERE rowid = (SELECT min(rowid) FROM ledger)');
      db.close();
    }
    const r = await verifyChain({ ledger: file });
    assert.deepEqual(r.problems.map((p) => p.code), ['missing_start']);
  });

  test(`${kind}: a wrong clock neither blocks the run nor keeps old rows`, async () => {
    // One row dated years ahead stands before rows that are due.
    const file = await book(kind, [row({ ts: at(100) }), row({ ts: at(-900) }), row({ ts: at(95) }), row()]);
    assert.equal((await purge({ ledger: file, retentionDays: 90, now: NOW })).rows, 2);
    const all = await stored(file);
    assert.equal(dataRows(all).length, 2);
    assert.equal(all.filter((r) => r.reason === 'erased').length, 1);
    assert.equal((await verifyChain({ ledger: file })).ok, true);
  });
}

test('ndjson: whole days are deleted as files, files that stay are not rewritten', async () => {
  const file = await book('ndjson', [row({ ts: at(100) }), row({ ts: at(95) }), row({ ts: at(3) }), row()]);
  assert.equal(ledgerFiles(file).length, 4);
  const stays = ledgerFiles(file).slice(2);
  const inode = (n) => fs.statSync(path.join(path.dirname(file), n)).ino;
  const before = stays.map(inode);
  await purge({ ledger: file, retentionDays: 90, now: NOW });
  assert.deepEqual(ledgerFiles(file), stays);
  assert.deepEqual(stays.map(inode), before, 'a log shipper does not read them again');
});

test('a retention run that stopped halfway is reported and finished by the next', async () => {
  const file = await book('ndjson', [row({ ts: at(100) }), row({ ts: at(95) }), row()]);
  const dir = path.dirname(file);
  const second = ledgerFiles(file)[1];
  const content = fs.readFileSync(path.join(dir, second));
  await purge({ ledger: file, retentionDays: 90, now: NOW });
  fs.writeFileSync(path.join(dir, second), content);
  const r = await verifyChain({ ledger: file });
  assert.deepEqual(r.problems.map((p) => p.code), ['unfinished_removal']);
  assert.equal((await purge({ ledger: file, retentionDays: 90, now: NOW })).rows, 1);
  assert.equal((await verifyChain({ ledger: file })).ok, true);
});

test('ledger() removes old rows by itself, 90 days by default, and requests go on', async () => {
  for (const kind of KINDS) {
    const file = await book(kind, [row({ ts: at(91) }), row({ ts: at(89) })]);
    const mw = ledger({ sink: file, site: 's', jwks: f.JWKS, now: () => NOW });
    const app = await startApp(mw);
    try {
      assert.equal((await request(app.port, 'GET', '/', {})).status, 200);
      await settle();
      await mw.flush();
      // Nobody calls purge here: ledger() has to do it.
      for (let i = 0; i < 500 && !mw.stats().purged; i += 1) await new Promise((r) => { setTimeout(r, 20); });
      assert.deepEqual([mw.stats().purged, mw.stats().retentionErrors], [1, 0], kind);
    } finally {
      await app.close();
      await mw.close();
    }
    const all = await stored(file);
    assert.equal(dataRows(all).length, 2);
    assert.equal(records(all)[0].chain.retention_days, 90);
    assert.equal((await verifyChain({ ledger: file })).ok, true);
  }
});

test('moltrust-ledger serve removes old rows too, and its rows are in the chain', async () => {
  const { gateway } = require('../gateway');
  const file = await book('ndjson', [
    row({ ts: new Date(Date.now() - 31 * DAY).toISOString() }), row({ ts: new Date(Date.now() - 29 * DAY).toISOString() }),
  ]);
  const g = gateway({ sink: file, site: 's', jwks: f.JWKS, retentionDays: 30 });
  const { port } = await g.listen(0);
  assert.equal((await request(port, 'GET', '/ext-authz/api/orders', {})).status, 200);
  await g.close();
  const r = await verifyChain({ ledger: file });
  assert.deepEqual([r.problems, r.rows, r.controls], [[], 2, 1]);
  assert.throws(() => serveOptions(['--site', 's', '--jwks', 'j', '--ledger', 'l', '--retention-days', '3'], {}),
    /from 7 to 730/);
});

test('a process that ends waits in close() for the run, and otherwise does not', async () => {
  const run = async (last) => {
    const file = await book('ndjson', [row({ ts: at(91) }), row()]);
    const r = spawnSync(process.execPath, ['--no-warnings', '-e', `
      const { ledger } = require(${JSON.stringify(path.join(__dirname, '..'))});
      const mw = ledger({ sink: ${JSON.stringify(file)}, site: 's', jwks: ${JSON.stringify(f.JWKS)},
        now: () => ${NOW} });
      setImmediate(async () => { ${last} });`], { encoding: 'utf8', timeout: 60000 });
    assert.equal(r.status, 0, r.stderr);
    return r.stdout;
  };
  assert.equal(await run('await mw.close(); console.log(mw.stats().purged);'), '1\n');
  assert.equal(await run('await mw.purge(); console.log(mw.stats().purged);'), '1\n');
  assert.equal(await run('console.log("end");'), 'end\n');
});

test('a retention run that fails is counted and never reaches a request', async () => {
  const dir = tmpdir();
  const file = path.join(dir, 'ledger.ndjson');
  fs.mkdirSync(`${file}.lock`); // no lock to be had
  fs.writeFileSync(file, `${JSON.stringify(row({ ts: at(200) }))}\n`);
  const mw = ledger({ sink: file, site: 's', jwks: f.JWKS, now: () => NOW });
  const app = await startApp(mw);
  try {
    await mw.purge();
    assert.equal((await request(app.port, 'GET', '/', {})).status, 200);
  } finally {
    await app.close();
    await mw.close();
  }
  assert.equal(mw.stats().retentionErrors, 1);
});

test('retentionDays: 7 to 730, whole days; the command wants it spelled out', async () => {
  const base = { sink: { write() {} }, site: 's', jwks: f.JWKS };
  for (const retentionDays of [6, 731, 30.5, '30', null, 0, NaN]) {
    assert.throws(() => ledger(Object.assign({ retentionDays }, base)), /retentionDays must be/);
  }
  for (const retentionDays of [7, 730, undefined]) ledger(Object.assign({ retentionDays }, base));

  // The command works with the clock of the machine.
  const file = await book('ndjson', [row({ ts: '2020-01-01T00:00:00.000Z' }), row({ ts: new Date().toISOString() })]);
  assert.equal(cli(['purge', '--ledger', file]).code, 2);
  assert.equal(cli(['purge', '--ledger', file, '--retention-days', '3']).code, 2);
  const r = cli(['purge', '--ledger', file, '--retention-days', '30']);
  assert.deepEqual([r.code, r.out], [0, '1 rows removed\n']);
});
