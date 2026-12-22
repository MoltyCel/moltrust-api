'use strict';
// LEDGER-SIEM-1221: docs/siem.md against the mapping in the code.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const { MAPPING } = require('../siem');

test('the table in docs/siem.md is the mapping in the code', () => {
  const md = fs.readFileSync(path.join(__dirname, '..', 'docs', 'siem.md'), 'utf8');
  const section = md.split('## Field mapping')[1].split('\n## ')[0];
  const cell = (s) => { const m = /`([^`]+)`/.exec(s); return m ? m[1] : null; };
  const rows = section.split('\n').filter((l) => l.startsWith('| `')).map((l) => {
    const c = l.split('|').map((s) => s.trim());
    return { field: cell(c[1]), cef: cell(c[2]), ocsf: cell(c[3]) };
  });
  assert.deepEqual(rows, MAPPING);
});

test('docs/siem.md is part of a packed copy', () => {
  assert.ok(require('../package.json').files.includes('docs/siem.md'));
});
