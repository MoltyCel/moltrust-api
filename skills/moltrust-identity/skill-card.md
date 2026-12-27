## Description:

Mint a MolTrust identity, bind a wallet to it by signature, and read a trust score. The private key is generated locally, stays in a file and never leaves the machine. The wallet signs for itself; its key is never asked for. Nothing registers unless you ask for it.

This skill is ready for commercial/non-commercial use.

## Publisher:

[moltycel](https://clawhub.ai/user/moltycel)

### License/Terms of Use:

MIT-0

## Use Case:

An agent developer who wants a verifiable identity for an agent runs `register` once, backs up the key file, and binds the agent's wallet. Endpoints that price by identity can then charge the agent less than an anonymous caller, and `probe` shows both prices. Any third party can read the agent's score without an account.

### Contact:

hello@moltrust.ch
