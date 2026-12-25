'use strict';
// Retention profiles (LEDGER-START-1222, criterion 2): `regulated` keeps rows
// for at least six months, the default stays 90 days, and nothing shorter than
// the profile gets past it.

process.env.MOLTRUST_NO_AUTO_REGISTER = '1';

const assert = require('node:assert/strict');
const test = require('node:test');

const { ledger, purge, verifyChain } = require('..');
const { PROFILES } = require('../privacy');
const { serveOptions } = require('../serve-cli');
const {
  NOW, DAY, KINDS, at, row, book, stored, cli,
} = require('./book');
const f = require('./fixtures');

const AGES = [1, 89, 100, 183, 185, 400];
const rows = () => AGES.map((age) => row({ ts: at(age) }));
const agesLeft = async (file) => (await stored(file))
  .filter((r) => r.chain === undefined)
  .map((r) => Math.round((NOW - Date.parse(r.ts)) / DAY));

test('the preset is 90 days, and 184 for regulated', () => {
  assert.deepEqual([PROFILES.standard.days, PROFILES.regulated.days], [90, 184]);
});

test('no six calendar months are longer than the regulated preset', () => {
  let longest = 0;
  // Every start day of eight years, one leap day in each four.
  for (let t = Date.UTC(2026, 0, 1); t < Date.UTC(2034, 0, 1); t += DAY) {
    const end = new Date(t);
    end.setUTCMonth(end.getUTCMonth() + 6);
    longest = Math.max(longest, Math.round((end.getTime() - t) / DAY));
  }
  assert.ok(longest <= PROFILES.regulated.days, `${longest} days`);
  assert.equal(longest, 184);
});

for (const kind of KINDS) {
  test(`${kind}: ledger() with profile regulated keeps what the default removes`, async () => {
    for (const [profile, left, days] of [
      [undefined, [89, 1], 90],
      ['standard', [89, 1], 90],
      ['regulated', [183, 100, 89, 1], 184],
    ]) {
      const file = await book(kind, rows().reverse());
      const mw = ledger({ sink: file, site: 's', jwks: f.JWKS, profile, now: () => NOW });
      await mw.purge();
      await mw.close();
      assert.deepEqual((await agesLeft(file)).sort((a, b) => b - a), left, `profile ${profile}`);
      const record = (await stored(file)).find((r) => r.reason === 'retention');
      assert.equal(record.chain.retention_days, days);
      assert.equal((await verifyChain({ ledger: file })).ok, true);
    }
  });
}

test('purge() takes the profile too', async () => {
  const file = await book('ndjson', rows().reverse());
  assert.equal((await purge({ ledger: file, profile: 'regulated', now: NOW })).rows, 2);
});

test('a shorter retention than the profile allows is refused everywhere', async () => {
  const base = { sink: { write() {} }, site: 's', jwks: f.JWKS };
  for (const retentionDays of [7, 90, 183]) {
    assert.throws(() => ledger(Object.assign({ profile: 'regulated', retentionDays }, base)),
      /from 184 to 730 with profile regulated/);
    await assert.rejects(purge({ ledger: 'x.ndjson', profile: 'regulated', retentionDays }), /from 184/);
  }
  for (const retentionDays of [184, 365, 730, undefined]) {
    ledger(Object.assign({ profile: 'regulated', retentionDays }, base));
  }
  for (const profile of ['Regulated', 'bank', '', null, 'toString']) {
    assert.throws(() => ledger(Object.assign({ profile }, base)), /profile must be one of/);
  }
});

test('serve takes --profile and refuses a shorter --retention-days with it', () => {
  const serve = (...more) => serveOptions(['--site', 's', '--jwks', 'j', '--ledger', 'l', ...more], {});
  assert.equal(serve('--profile', 'regulated').service.profile, 'regulated');
  assert.equal(serve('--profile', 'regulated', '--retention-days', '365').service.retentionDays, 365);
  assert.throws(() => serve('--profile', 'regulated', '--retention-days', '90'), /from 184/);
  assert.throws(() => serve('--profile', 'bank'), /profile must be one of/);
  // Without the option the service is what it was.
  assert.equal(serve().service.profile, undefined);
});

test('the gateway service removes by the profile', async () => {
  const { gateway } = require('../gateway');
  const old = (days) => row({ ts: new Date(Date.now() - days * DAY).toISOString() });
  const file = await book('ndjson', [old(200), old(100)]);
  const g = gateway({ sink: file, site: 's', jwks: f.JWKS, profile: 'regulated' });
  await g.listen(0);
  await g.close();
  const left = (await stored(file)).filter((r) => r.chain === undefined);
  assert.equal(left.length, 1);
});

test('moltrust-ledger purge --profile regulated', async () => {
  const day = (n) => new Date(Date.now() - n * DAY).toISOString();
  const file = await book('ndjson', [row({ ts: day(200) }), row({ ts: day(100) }), row({ ts: day(0) })]);
  assert.equal(cli(['purge', '--ledger', file, '--profile', 'regulated', '--retention-days', '90']).code, 2);
  assert.equal(cli(['purge', '--ledger', file, '--profile', 'bank']).code, 2);
  const r = cli(['purge', '--ledger', file, '--profile', 'regulated']);
  assert.deepEqual([r.code, r.out], [0, '1 rows removed\n']);
});
