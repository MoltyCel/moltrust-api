'use strict';
/**
 * The three ledger files, read by a Splunk Enterprise container through file
 * monitors, against the search results.
 *
 *   node test/integration/splunk.js <container> <directory with the files>
 *
 * The container is started by .github/workflows/ledger-siem.yml with
 * test/integration/splunk-app as an app; SPLUNK_PASSWORD is the password it
 * was started with. Searches run inside the container against its own
 * management port. A row counts as read when Splunk returns it with the event
 * time and the field values of the file.
 */

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const [container, dir] = process.argv.slice(2);
const password = process.env.SPLUNK_PASSWORD;
if (!container || !dir || !password) {
  console.error('usage: SPLUNK_PASSWORD=... splunk.js <container> <directory>');
  process.exit(2);
}

/** Run a search over everything up to now and return its result rows. */
function raw(spl) {
  // The password goes in through stdin (curl -K -), not through the process list.
  const config = [
    'url = "https://127.0.0.1:8089/services/search/jobs/export"',
    `user = "admin:${password}"`, 'insecure', 'silent', 'show-error', 'fail-with-body',
  ].join('\n');
  const run = () => execFileSync('docker', ['exec', '-i', container, 'curl', '-K', '-',
    '--data-urlencode', `search=search ${spl}`,
    '-d', 'output_mode=json', '-d', 'earliest_time=0', '-d', 'latest_time=now'], {
    input: config, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024,
  });
  let text;
  try {
    text = run();
  } catch (err) {
    throw new Error(`search failed: ${spl}\n${err.stdout}${err.stderr}`);
  }
  return text;
}

function search(spl) {
  return raw(spl).split('\n').filter(Boolean).map((l) => JSON.parse(l))
    .filter((o) => o.result && !o.preview).map((o) => o.result);
}

const read = (name) => fs.readFileSync(path.join(dir, name), 'utf8').split('\n').filter(Boolean);
const text = (v) => (v === null || v === undefined || v === 'null' ? '' : String(v));

function table(title, rows) {
  const keys = Object.keys(rows[0] || {});
  console.log(`\n${title}\n${keys.join(' | ')}`);
  rows.forEach((r) => console.log(keys.map((k) => r[k]).join(' | ')));
}

async function main() {
  const ndjson = read('ledger.ndjson').map((l) => JSON.parse(l));
  const ocsf = read('ledger.ocsf.ndjson').map((l) => JSON.parse(l));
  const cef = read('ledger.cef');
  const want = {
    'moltrust:ledger': ndjson.length, 'moltrust:ledger:ocsf': ocsf.length, 'moltrust:ledger:cef': cef.length,
  };

  const end = Date.now() + 180000;
  let counts = {};
  for (;;) {
    const rows = search('index=main sourcetype="moltrust:ledger*" | stats count by sourcetype');
    counts = Object.fromEntries(rows.map((r) => [r.sourcetype, Number(r.count)]));
    if (Object.entries(want).every(([k, n]) => (counts[k] || 0) >= n)) break;
    if (Date.now() > end) break;
    await new Promise((r) => setTimeout(r, 5000));
  }
  if (JSON.stringify(counts) !== JSON.stringify(want)) {
    console.error('raw answer:', raw('index=main sourcetype="moltrust:ledger*" | stats count by sourcetype'));
    console.error('all of main:', raw('index=main | stats count min(_time) max(_time) by sourcetype'));
  }
  assert.deepEqual(counts, want, 'events per sourcetype');

  // NDJSON: every row with its values.
  const fields = ['id', 'method', 'path', 'status', 'ip_net', 'ua', 'id_level', 'did', 'payer',
    'claimed_did_sha256', 'decision', 'reason', 'mode', 'site'];
  const byId = new Map(search(`index=main sourcetype="moltrust:ledger" | eval t=round(_time*1000) | table t ${fields.join(' ')}`)
    .map((r) => [r.id, r]));
  const wrong = [];
  for (const row of ndjson) {
    const got = byId.get(row.id);
    if (!got) {
      wrong.push(`${row.id}: not found; the row is ${JSON.stringify(row).slice(0, 400)}`);
      continue;
    }
    if (Number(got.t) !== Date.parse(row.ts)) wrong.push(`${row.id}: event time ${got.t}`);
    for (const f of fields) {
      if (text(got[f]) !== text(row[f])) {
        wrong.push(`${row.id} ${f}: ${JSON.stringify(got[f]).slice(0, 200)} for ${JSON.stringify(row[f]).slice(0, 200)}`);
      }
    }
  }
  if (wrong.length) {
    console.error('without an id:', raw('index=main sourcetype="moltrust:ledger" NOT id=* | eval n=len(_raw) | table n linecount _raw').slice(0, 3000));
  }
  assert.deepEqual(wrong, []);

  // OCSF: nested attributes are fields.
  const events = new Map(search('index=main sourcetype="moltrust:ledger:ocsf" | eval t=round(_time*1000)'
    + ' | table t metadata.uid class_uid http_request.url.path actor.user.uid unmapped.id_level action severity')
    .map((r) => [r['metadata.uid'], r]));
  assert.equal(events.size, ocsf.length);
  for (const e of ocsf) {
    const got = events.get(e.metadata.uid);
    assert.ok(got, `event ${e.metadata.uid}`);
    assert.deepEqual(
      [Number(got.t), got.class_uid, got['http_request.url.path'], text(got['actor.user.uid']), got['unmapped.id_level'], got.action, got.severity],
      [e.time, '4002', e.http_request.url.path, text(e.actor && e.actor.user.uid), e.unmapped.id_level, e.action, e.severity],
    );
  }

  // CEF: the lines as written, and the event time from rt.
  const lines = search('index=main sourcetype="moltrust:ledger:cef" | eval t=round(_time*1000) | table t _raw');
  assert.deepEqual(lines.map((r) => r._raw).sort(), cef.slice().sort());
  for (const r of lines) assert.equal(Number(r.t), Number(/\|rt=(\d+)/.exec(r._raw)[1]), 'event time');

  console.log(`rows compared: NDJSON ${byId.size}, OCSF ${events.size}, CEF ${lines.length}`);
  table('index=main sourcetype="moltrust:ledger*" | stats count by sourcetype',
    search('index=main sourcetype="moltrust:ledger*" | stats count by sourcetype'));
  table('index=main sourcetype="moltrust:ledger" | stats count by id_level, decision',
    search('index=main sourcetype="moltrust:ledger" | stats count by id_level, decision'));
  table('index=main sourcetype="moltrust:ledger:ocsf" | stats count by action, severity',
    search('index=main sourcetype="moltrust:ledger:ocsf" | stats count by action, severity'));
}

main().then(() => console.log('\nsplunk=ok'), (err) => { console.error(err); process.exitCode = 1; });
