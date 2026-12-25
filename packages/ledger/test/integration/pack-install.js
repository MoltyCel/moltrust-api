'use strict';
/**
 * What a stranger gets from npm: the packed tarball, installed into an empty
 * directory, with everything it depends on from the registry. Then the steps of
 * docs/quickstart.md: an app with the ledger, three calls, three rows, export
 * and verify-chain. (LEDGER-START-1222)
 *
 *   node test/integration/pack-install.js
 *
 * Needs the network for the registry, none for MolTrust: the key set is the
 * one of the test fixtures.
 */

const assert = require('node:assert/strict');
const { execFileSync, spawn } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');

const PKG = path.join(__dirname, '..', '..');
const { JWKS } = require('../fixtures');

const APP = `
const express = require('express');
const { ledger } = require('@moltrust/ledger');

const app = express();
app.use(ledger({ sink: 'ledger.ndjson', site: 'trial', jwks: 'jwks.json' }));
app.get('/', (req, res) => res.send('ok\\n'));
const server = app.listen(0, '127.0.0.1', () => console.log(server.address().port));
`;

const npm = (cwd, args) => execFileSync('npm', args, {
  cwd, encoding: 'utf8', env: Object.assign({}, process.env, { npm_config_userconfig: '/dev/null' }),
});

function get(port, url, headers) {
  return new Promise((resolve, reject) => {
    http.get({ host: '127.0.0.1', port, path: url, headers }, (res) => {
      res.resume();
      res.on('end', () => resolve(res.statusCode));
    }).on('error', reject);
  });
}

async function main() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'ledger-pack-'));
  const dir = path.join(tmp, 'trial');
  fs.mkdirSync(dir);
  const [packed] = JSON.parse(npm(PKG, ['pack', '--json', '--pack-destination', tmp]));
  npm(dir, ['init', '-y']);
  npm(dir, ['install', path.join(tmp, packed.filename), 'express', '--no-audit', '--no-fund']);

  const installed = path.join(dir, 'node_modules', '@moltrust');
  assert.ok(!fs.lstatSync(path.join(installed, 'x402')).isSymbolicLink(), 'x402 from the registry');
  // Every module of the package loads from the installed copy.
  execFileSync(process.execPath, ['-e', `for (const m of ['', '/siem', '/export', '/gateway', '/serve-cli'])
    require('@moltrust/ledger' + m);`], { cwd: dir });

  fs.writeFileSync(path.join(dir, 'app.js'), APP);
  fs.writeFileSync(path.join(dir, 'jwks.json'), JSON.stringify(JWKS));
  const app = spawn(process.execPath, ['app.js'], { cwd: dir, stdio: ['ignore', 'pipe', 'inherit'] });
  try {
    const port = Number(await new Promise((resolve, reject) => {
      app.stdout.once('data', resolve);
      app.once('exit', (code) => reject(new Error(`app ended with ${code}`)));
    }));
    assert.equal(await get(port, '/', {}), 200);
    assert.equal(await get(port, '/orders', {
      'user-agent': 'my-agent/1.0', 'x-agent-did': 'did:web:agent.example',
    }), 404);
    assert.equal(await get(port, '/', {
      'user-agent': 'signed-agent/1.0',
      'signature-agent': '"https://agent.example"',
      'signature-input': 'sig1=();keyid="k1"',
      signature: 'sig1=:AA==:',
    }), 200);

    const file = path.join(dir, 'ledger.ndjson');
    const rows = () => (fs.existsSync(file)
      ? fs.readFileSync(file, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l)) : []);
    for (let i = 0; i < 500 && rows().length < 3; i += 1) {
      await new Promise((r) => { setTimeout(r, 20); });
    }
    assert.deepEqual(rows().map((r) => r.id_level), ['anonymous', 'claimed', 'signed']);
  } finally {
    app.kill();
  }

  const bin = path.join(dir, 'node_modules', '.bin', 'moltrust-ledger');
  const cli = (...args) => execFileSync(bin, args, { cwd: dir, encoding: 'utf8' });
  const csv = cli('export', '--from', '2020-01-01', '--to', '2999-12-31', '--ledger', 'ledger.ndjson');
  assert.equal(csv.trim().split('\r\n').length, 4);
  assert.match(cli('verify-chain', '--ledger', 'ledger.ndjson'), /^OK: 3 rows/);

  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`${packed.name}@${packed.version}: packed, installed, three rows, export and chain ok`);
  console.log(`${packed.entryCount} files, ${packed.size} bytes packed`);
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
