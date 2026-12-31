# Quickstart: see your first agent calls

About fifteen minutes. You need Node 22.13 or newer (`node -v`) and `curl`. No
account, no key, and nothing is sent to MolTrust.

## 1. Install

```sh
mkdir ledger-trial && cd ledger-trial
npm init -y
npm install @moltrust/ledger express
curl -o jwks.json https://api.moltrust.ch/.well-known/jwks.json
```

`jwks.json` holds the public keys of MolTrust. The ledger uses them to verify
MolTrust identities on your machine. This download is the only contact with
MolTrust.

## 2. A small app with the ledger

Save as `app.js`:

```js
const express = require('express');
const { ledger } = require('@moltrust/ledger');

const app = express();
app.use(ledger({ sink: 'ledger.ndjson', site: 'trial', jwks: 'jwks.json' }));
app.get('/', (req, res) => res.send('ok\n'));
app.listen(3000, () => console.log('http://127.0.0.1:3000'));
```

```sh
node app.js
```

## 3. Three calls

In a second terminal, in the same folder:

```sh
curl http://127.0.0.1:3000/
curl http://127.0.0.1:3000/orders -A 'my-agent/1.0' -H 'X-Agent-DID: did:web:agent.example'
curl http://127.0.0.1:3000/ -A 'signed-agent/1.0' \
  -H 'Signature-Agent: "https://agent.example"' \
  -H 'Signature-Input: sig1=();keyid="k1"' -H 'Signature: sig1=:AA==:'
```

The second call is answered with 404, your app has no `/orders`. It is recorded
all the same.

## 4. Read the rows

```sh
node -e "for (const l of require('fs').readFileSync('ledger.ndjson','utf8').trim().split('\n')) { const r = JSON.parse(l); console.log(r.ts, r.method, r.path, r.status, r.id_level, r.ua) }"
```

You should see three rows with `id_level` `anonymous`, `claimed` and `signed`.
The signature in the third call is made up: `signed` means the request carried
the headers, and the ledger does not verify them. Only `moltrust` rows rest on a
signature check, see "Identity levels" in the README.

The same rows as CSV, and the check that none was changed:

```sh
npx moltrust-ledger export --from 2026-01-01 --to 2030-12-31 --ledger ledger.ndjson
npx moltrust-ledger verify-chain --ledger ledger.ndjson
```

## 5. In your own service

Add the `require` and the `app.use` line as the first middleware. Give `sink` a
path that survives a restart, name the installation in `site`, and refresh
`jwks.json` once a day with cron. The default mode `log` lets every call through
to your app.

- Behind a reverse proxy, set Express `trust proxy`, or every row shows the
  proxy's network.
- Rows are kept 90 days. For at least six months see [profiles.md](profiles.md).
- `book.stats()` shows `sinkErrors` and `dropped`, the only places a lost row
  appears.
- No Express, or an API gateway in front? [gateway.md](gateway.md).

To remove it again, delete the two lines and the ledger files.
