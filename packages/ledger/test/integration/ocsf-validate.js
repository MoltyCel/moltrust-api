'use strict';
/**
 * Every OCSF test event through the validator of the OCSF schema server
 * (github.com/ocsf/ocsf-server, POST /api/v2/validate).
 *
 *   node test/integration/ocsf-validate.js <server URL> <expected schema version>
 *
 * CI runs the server itself, on the compiled release of the schema; nothing is
 * sent to schema.ocsf.io. An event passes with zero errors and zero warnings.
 * Three broken events have to fail, so a server that accepts everything does
 * not count as a pass.
 */

const assert = require('node:assert/strict');
const { toOcsf, OCSF_VERSION } = require('../../siem');
const { allRows, FULL } = require('../siem-rows');

const [url, expected] = process.argv.slice(2);
if (!url || !expected) {
  console.error('usage: ocsf-validate.js <server URL> <schema version>');
  process.exit(2);
}

async function call(path, body) {
  const res = await fetch(new URL(path, url), body === undefined ? {} : {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  assert.equal(res.status, 200, `${path}: HTTP ${res.status}`);
  return res.json();
}

async function validate(event) {
  const r = await call('/api/v2/validate', event);
  assert.ok(Number.isInteger(r.error_count) && Number.isInteger(r.warning_count), JSON.stringify(r));
  return r;
}

async function main() {
  const { version } = await call('/api/version');
  assert.equal(version, expected, 'schema version of the server');

  const rows = await allRows();
  let failed = 0;
  for (const row of rows) {
    const event = toOcsf(row);
    // The validator warns when an event names an older schema than its own. The
    // run against a newer release asks whether the same content is valid there.
    if (expected !== OCSF_VERSION) event.metadata.version = expected;
    const r = await validate(event);
    if (r.error_count || r.warning_count) {
      failed += 1;
      console.error(JSON.stringify({ event, errors: r.errors, warnings: r.warnings }, null, 1));
    }
  }
  console.log(`OCSF ${version}: ${rows.length} events, ${rows.length - failed} without error or warning, ${failed} failed`);

  const broken = {
    'missing time': (e) => { delete e.time; },
    'unknown attribute': (e) => { e.trust_score = 75; },
    'type_uid of another activity': (e) => { e.type_uid = 400206; },
  };
  for (const [name, breakIt] of Object.entries(broken)) {
    const event = toOcsf(FULL());
    if (expected !== OCSF_VERSION) event.metadata.version = expected;
    breakIt(event);
    const r = await validate(event);
    assert.ok(r.error_count > 0, `control "${name}" was accepted`);
    console.log(`control, ${name}: rejected (${r.errors.map((e) => e.error).join(', ')})`);
  }
  assert.equal(failed, 0);
}

main().then(() => console.log('ocsf-validate=ok'), (err) => { console.error(err); process.exitCode = 1; });
