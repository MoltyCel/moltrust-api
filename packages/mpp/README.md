# @moltrust/mpp

Trust score middleware for MPP (Machine Payments Protocol) endpoints.
Works alongside `mppx` — one line of code.

## Install
```
npm install @moltrust/mpp
```

## Usage
```javascript
const { requireScore } = require('@moltrust/mpp');
const { Mppx, tempo } = require('mppx/server');

// Add MolTrust trust check before MPP payment middleware
app.use(requireScore({ minScore: 60 }));
app.use(mppx.charge({ amount: '0.01' }));
```

## How it works
1. Reads the paying wallet from the `source` of the MPP credential in the
   Authorization header (`did:pkh:eip155:<chainId>:0x…`)
2. Looks up the MolTrust score for that wallet (5-min cache): `trust_score`
   when the wallet has one, otherwise `shadow_score`
3. Allows or denies based on configurable minScore threshold
4. Attaches `req.moltrust = { wallet, score, protocol: 'mpp' }` for downstream use

## Which wallet is scored
Only the credential `source` names a wallet. It is the field mppx binds to
the payment: a Tempo charge with a `source` settles only if that address paid.
A credential without a `source` is answered with 403
`no_wallet_in_mpp_credential` (or passed on with `allowUnregistered: true`).
Other fields of the credential are not read, because mppx does not verify
them against the payer.

`requireScore` runs before `mppx.charge`, so the score is checked before the
payment is verified, and the payment check is what ties `source` to the
payer. Keep `mppx.charge` on every route that `requireScore` guards. With a
payment method that does not verify `source`, the scored wallet is the one
the client claims. The mppx Express middleware does not pass the verified
payer on to the next handler, so this package does not offer a check after
the charge.

## Companion packages
- [@moltrust/x402](https://www.npmjs.com/package/@moltrust/x402) — for x402
  endpoints, with an API of its own: `requireMolTrust({ minScore, jwks })`
  checks offline an attestation and a signature that the calling agent sends.
  It does not look up a wallet.

## Links
- MolTrust: https://moltrust.ch
- MPP Protocol: https://mpp.dev
- Wallet profile: https://moltrust.ch/wallet/{address}

## License
MIT — Copyright (c) 2026 CryptoKRI GmbH, Zurich (MolTrust)
