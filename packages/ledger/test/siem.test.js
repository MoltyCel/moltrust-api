'use strict';
// LEDGER-SIEM-1221: the CEF and OCSF mappings.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const { ledger, FIELDS } = require('..');
const { toCef, toOcsf, formatOf, siemFileSink, syslogSink, MAPPING, OCSF_VERSION } = require('../siem');
const { row, FULL, allRows, HOSTILE_UA, HOSTILE_PATH } = require('./siem-rows');
const { startApp, request, tmpdir, readNdjson, settle } = require('./helpers');
const f = require('./fixtures');

/** A strict CEF reader: header split on unescaped pipes, then key=value. */
function parseCef(line) {
  const parts = [];
  let cur = '';
  let i = 0;
  for (; i < line.length && parts.length < 7; i += 1) {
    if (line[i] === '\\') { cur += line[i + 1]; i += 1; } else if (line[i] === '|') { parts.push(cur); cur = ''; } else cur += line[i];
  }
  const text = line.slice(i);
  const ext = {};
  const keys = [...text.matchAll(/(?:^| )([A-Za-z0-9]+)=/g)]
    .filter((m) => text[m.index + m[0].length - 2] !== '\\');
  keys.forEach((m, n) => {
    const end = n + 1 < keys.length ? keys[n + 1].index : text.length;
    assert.ok(!Object.hasOwn(ext, m[1]), `CEF key ${m[1]} appears once`);
    ext[m[1]] = text.slice(m.index + m[0].length, end)
      .replace(/\\([\\=nr])/g, (_, c) => ({ n: '\n', r: '\r' }[c] || c));
  });
  return { header: parts, ext };
}

const get = (obj, dotted) => dotted.split('.').reduce((o, k) => (o === undefined ? o : o[k]), obj);

test('the mapping covers every row field once, in schema order', () => {
  assert.deepEqual(MAPPING.map((m) => m.field), FIELDS);
});

test('a row with every field set fills every mapped CEF key and OCSF attribute', () => {
  const r = FULL();
  const { ext } = parseCef(toCef(r));
  const event = toOcsf(r);
  for (const m of MAPPING) {
    if (m.cef) assert.ok(ext[m.cef] !== undefined, `${m.field} -> CEF ${m.cef}`);
    assert.ok(get(event, m.ocsf) !== undefined, `${m.field} -> OCSF ${m.ocsf}`);
  }
  assert.equal(ext.rt, String(Date.parse(r.ts)));
  assert.equal(ext.suser, r.did);
  assert.equal(ext.outcome, '200');
  assert.equal(ext.cs1Label, 'reason');
  assert.equal(ext.cs1, 'ok');
  assert.equal(ext.cs2Label, 'idLevel');
  assert.equal(ext.cs2, 'moltrust');
  assert.equal(ext.flexString2, `${r.amount} ${r.asset}`);
  assert.equal(ext.cs6, 'AgentTrustCredential,SecondCredential');
  assert.equal(parseCef(toCef(row({ amount: null, asset: r.asset }))).ext.flexString2, `- ${r.asset}`);
  assert.equal(parseCef(toCef(row({ amount: '1', asset: null }))).ext.flexString2, '1 -');
  assert.equal(parseCef(toCef(row({}))).ext.flexString2, undefined);
  assert.equal(event.metadata.version, OCSF_VERSION);
  assert.equal(event.class_uid, 4002);
  assert.equal(event.type_uid, 400203);
  assert.equal(event.time, Date.parse(r.ts));
});

test('severity: 1 verified or allowed, 3 logged without identity, 5 denied', () => {
  const cases = [
    [{ decision: 'allow', id_level: 'moltrust' }, 1, 1],
    [{ decision: 'pass', id_level: 'moltrust' }, 1, 1],
    [{ decision: 'pass', id_level: 'signed' }, 3, 2],
    [{ decision: 'pass', id_level: 'payment' }, 3, 2],
    [{ decision: 'pass', id_level: 'claimed' }, 3, 2],
    [{ decision: 'pass', id_level: 'anonymous' }, 3, 2],
    [{ decision: 'deny', id_level: 'moltrust' }, 5, 3],
    [{ decision: 'deny', id_level: 'anonymous' }, 5, 3],
  ];
  for (const [o, cef, ocsf] of cases) {
    assert.equal(parseCef(toCef(row(o))).header[6], String(cef), JSON.stringify(o));
    assert.equal(toOcsf(row(o)).severity_id, ocsf, JSON.stringify(o));
  }
});

test('a caller cannot break the line or forge a field', () => {
  const r = row({ ua: HOSTILE_UA, path: HOSTILE_PATH });
  const line = toCef(r);
  assert.doesNotMatch(line, /[\r\n\u0085\u2028]/);
  const { header, ext } = parseCef(line);
  assert.equal(header.length, 7);
  assert.equal(header[4], 'pass');
  assert.equal(ext.suser, undefined);
  assert.equal(ext.cs2, 'anonymous');
  assert.equal(ext.request, HOSTILE_PATH);
  assert.equal(ext.requestClientApplication, HOSTILE_UA.replace(/[\u0085\u2028]/g, ' '));
  const json = formatOf('ocsf').line(r);
  assert.doesNotMatch(json, /[\r\n\u0085\u2028]/);
  assert.deepEqual(JSON.parse(json), toOcsf(r));
  const breaks = parseCef(toCef(row({ ua: 'a\r\nb' })));
  assert.equal(breaks.ext.requestClientApplication, 'a\r\nb');
});

test('only a verified DID becomes the user', async () => {
  let verified = 0;
  for (const r of await allRows()) {
    const { ext } = parseCef(toCef(r));
    const event = toOcsf(r);
    if (r.id_level === 'moltrust') {
      verified += 1;
      assert.equal(ext.suser, r.did);
      assert.equal(event.actor.user.uid, r.did);
    } else {
      assert.equal(ext.suser, undefined);
      assert.equal(event.actor, undefined);
    }
  }
  assert.ok(verified > 0);
});

test('IPv6, missing address, missing status, other methods', () => {
  const v6 = row({ ip_net: '2001:db8:0:1::' });
  const c6 = parseCef(toCef(v6)).ext;
  assert.equal(c6.src, undefined);
  assert.equal(c6.c6a2, '2001:db8:0:1::');
  assert.equal(c6.c6a2Label, 'Source IPv6 Address');
  assert.equal(toOcsf(v6).src_endpoint.ip, '2001:db8:0:1::');

  assert.deepEqual(toOcsf(row({ ip_net: null })).src_endpoint, { name: 'unknown' });

  const gone = row({ status: null });
  assert.equal(parseCef(toCef(gone)).ext.outcome, undefined);
  assert.equal(toOcsf(gone).status_id, 0);
  assert.equal(toOcsf(gone).http_response.code, 0);
  assert.equal(toOcsf(gone).status_code, undefined);

  const patch = toOcsf(row({ method: 'PATCH' }));
  assert.equal(patch.activity_id, 99);
  assert.equal(patch.activity_name, 'PATCH');
  assert.equal(patch.type_uid, 400299);
  assert.equal(patch.unmapped.method, 'PATCH');
});

test('a row without a valid ts is refused, not dated', () => {
  assert.throws(() => toCef(row({ ts: 'yesterday' })), /ts/);
  assert.throws(() => toOcsf(row({ ts: null })), /ts/);
});

test('a packed copy contains the module and what it requires', () => {
  const files = new Set(require('../package.json').files);
  const seen = new Set();
  const visit = (name) => {
    if (seen.has(name)) return;
    seen.add(name);
    assert.ok(files.has(name) || name === 'package.json', `${name} is in "files"`);
    if (!name.endsWith('.js')) return; // package.json
    const src = fs.readFileSync(path.join(__dirname, '..', name), 'utf8');
    for (const m of src.matchAll(/require\('\.\/([^']+)'\)/g)) {
      visit(/\.js(on)?$/.test(m[1]) ? m[1] : `${m[1]}.js`);
    }
  };
  visit('siem.js');
  assert.ok(seen.has('syslog.js') && seen.has('sinks.js'));
});

test('file sink: one line per row, both formats; a path that cannot be written is counted', async () => {
  const dir = tmpdir();
  const rows = await allRows();
  for (const format of ['cef', 'ocsf']) {
    const s = siemFileSink(path.join(dir, `out.${format}`), { format });
    rows.forEach((r) => s.write(r));
    await s.close();
    const lines = fs.readFileSync(s.path, 'utf8').split('\n');
    assert.equal(lines.pop(), '');
    assert.equal(lines.length, rows.length);
    assert.equal(s.stats().written, rows.length);
  }
  const bad = siemFileSink(path.join(dir, 'missing', 'out.cef'));
  bad.write(row({}));
  await bad.flush();
  assert.equal(bad.stats().errors, 1);
  assert.throws(() => siemFileSink(path.join(dir, 'x'), { format: 'leef' }), /format/);
  assert.equal(typeof syslogSink, 'function');
});

test('next to a ledger file: no prev in the event, and retention leaves the SIEM file alone', async () => {
  const dir = tmpdir();
  const book = path.join(dir, 'ledger.ndjson');
  const events = path.join(dir, 'ocsf.ndjson');
  let now = f.NOW_MS;
  const mw = ledger({
    sink: [book, siemFileSink(events, { format: 'ocsf' })], site: 'shop-eu', jwks: f.JWKS, now: () => now,
  });
  const app = await startApp(mw);
  try {
    await request(app.port, 'GET', '/a');
    await request(app.port, 'GET', '/b');
    await settle();
    await mw.flush();
    const rows = readNdjson(book);
    const before = fs.readFileSync(events, 'utf8');
    assert.equal(rows[0].prev, null);
    assert.match(rows[1].prev, /^[0-9a-f]{64}$/);
    assert.deepEqual(readNdjson(events).map((e) => e.metadata.uid), rows.map((r) => r.id));
    for (const e of readNdjson(events)) assert.equal('prev' in e.unmapped, false);

    now += 100 * 24 * 3600 * 1000;
    await mw.purge(); // may be the run from the start, with the old time
    await mw.purge();
    assert.deepEqual(readNdjson(book).filter((r) => r.chain === undefined), []);
    assert.equal(mw.stats().purged, 2);
    assert.equal(fs.readFileSync(events, 'utf8'), before);
  } finally {
    await app.close();
    await mw.close();
  }
});
