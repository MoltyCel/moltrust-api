# Test accounts for catalog reviewers

Teams that review MCP servers for a catalog get a test account without anybody at
MolTrust sending them a key. Code: `app/reviewer_access.py`, list:
`config/reviewer_domains.json`, tests: `tests/test_reviewer_access.py`, invariant:
`docs/invariants/c-reviewer-access-limits.yaml`.

## Steps

1. The reviewer sends an address at the catalog's own mail domain:

   ```bash
   curl -X POST https://api.moltrust.ch/auth/reviewer-access \
     -H 'Content-Type: application/json' -d '{"email": "name@catalog.example"}'
   ```

   A one-time code goes to that mailbox. The answer is `202` and does not contain it.
2. The mail contains the second call, `POST /auth/reviewer-access/claim` with the code.
   It returns a DID, an API key and the credits. The key is shown once.
3. The reviewer sends the key as `X-API-Key` to `https://api.moltrust.ch/mcp`.

## What the account holds

| | Free key (`POST /auth/signup`) | Reviewer account |
|---|---|---|
| Credits | 100 after registering an agent | 2,000, agent already registered |
| Validity | no end | 30 days |
| Credit transfer | yes | refused (402) |
| On-chain anchoring | yes | skipped, platform `test` |

Every other limit applies as to any key: 60 free read and verify calls an hour, 10
free calls a month on the priced MoltGuard reads.

## Limits against abuse

| Limit | Value | Answer |
|---|---|---|
| Mail domain on the list, compared as a whole | `config/reviewer_domains.json` | 403 `domain_not_listed` |
| Mails per address in 24 hours | 1 | 429 |
| Mails per domain in 24 hours | 5 | 429 |
| Accounts per domain at a time | 3 | 429 |
| Validity of the code | 24 hours, works once | 404 |
| Validity of the key | 30 days | 403 `Invalid API key` |
| Calls per client address | 5 a minute | 429 |

The most one domain can hold is 3 accounts with 6,000 credits. An ended key is
switched off within ten minutes. Requests that were never claimed are deleted after
two days.

Anybody can use up the five mails a domain gets in a day, since the request carries no
proof. The reviewer then writes to info@moltrust.ch. An address that asked for a test
account can still sign up for its own free key.

## Adding a catalog

Add the mail domain and the catalog's name to `config/reviewer_domains.json` in a pull
request. Free mail providers do not belong on the list: the domain is the proof that the
person works for the catalog.
