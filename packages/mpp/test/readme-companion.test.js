// The README names a function of @moltrust/x402 that the package exports (ops
// FIX-MPP-README-X402-1225). Up to 1.0.5 it said "same API for x402
// endpoints", while @moltrust/x402 has had no requireScore since 2.0.0:
// calling it there throws a TypeError.
//
// The exports are read from the source, because loading @moltrust/x402 may
// register an operator DID in the background.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const read = (...p) => fs.readFileSync(path.join(__dirname, '..', ...p), 'utf8');

function x402Exports() {
  const block = /^module\.exports = \{([^}]*)\};/m.exec(read('..', 'x402', 'index.js'));
  assert.ok(block, 'packages/x402/index.js: module.exports not found');
  return block[1].split(',').map((n) => n.trim()).filter(Boolean);
}

// Problems of one README, given what @moltrust/x402 exports.
function problems(readme, exported) {
  const entry = /^- \[@moltrust\/x402\]\([^)]*\)[^\n]*(?:\n {2}[^\n]*)*/m.exec(readme);
  if (!entry) return ['no entry for @moltrust/x402'];
  const text = entry[0].replace(/\s+/g, ' ');
  const found = [];
  if (/\bsame API\b/i.test(text) && !exported.includes('requireScore')) found.push('says "same API"');
  const named = [...text.matchAll(/`([A-Za-z_$][\w$]*)\(/g)].map((m) => m[1]);
  if (!named.length) found.push('names no function');
  for (const n of named) if (!exported.includes(n)) found.push(`names ${n}, which is not exported`);
  return found;
}

test('the README entry for @moltrust/x402 names what that package exports', () => {
  assert.deepStrictEqual(problems(read('README.md'), x402Exports()), []);
});

test('the entry of 1.0.5 and a function that is gone are found', () => {
  const link = '- [@moltrust/x402](https://www.npmjs.com/package/@moltrust/x402)';
  const exported = ['requireMolTrust'];
  assert.deepStrictEqual(problems(`${link} — same API for x402 endpoints\n`, exported),
    ['says "same API"', 'names no function']);
  assert.deepStrictEqual(problems(`${link} — use\n  \`requireScore({ minScore })\`\n`, exported),
    ['names requireScore, which is not exported']);
  assert.deepStrictEqual(problems(`${link} — use\n  \`requireMolTrust({ minScore })\`\n`, exported), []);
});
