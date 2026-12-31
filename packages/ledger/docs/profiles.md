# Retention profiles

A profile names how long the ledger keeps rows.

| Profile | Rows are kept | Shorter `retentionDays` | Longer `retentionDays` |
|---|---|---|---|
| `standard` (default) | 90 days | down to 7 | up to 730 |
| `regulated` | 184 days | refused | up to 730 |

```js
ledger({ sink, site, jwks, profile: 'regulated' });
```

```sh
moltrust-ledger serve --profile regulated --site shop-eu-1 --jwks jwks.json --ledger ledger.ndjson
moltrust-ledger purge --profile regulated --ledger ledger.ndjson
```

## What differs from 90 days

**Time.** 184 days is the longest that six calendar months can be, so every row
is kept for at least six months. With the default, a row is gone after three.

**Refusal.** `profile: 'regulated'` with `retentionDays: 90` is an error at
start. A setting copied from another installation cannot shorten the period
unnoticed.

**Disk.** At steady traffic the ledger holds about twice as many rows. One row
takes about 600 bytes as NDJSON. At 100,000 calls a day that is about 5 GB for
90 days and 11 GB for 184.

**Data protection.** You keep personal data longer (IP network, User-Agent,
payer address), so your records of processing and your privacy notice have to
say 184 days and why. `erase` works in both profiles.

## Why six months

Some rules ask for it. The EU AI Act requires providers (Article 19) and
deployers (Article 26(6)) of high-risk AI systems to keep automatically
generated logs for at least six months. Other rules ask for longer; raise
`retentionDays` then. Whether the ledger's rows are logs in the sense of a rule
that applies to you, and which period it needs, is for you to check.

## Where the profile does not protect

- Every process and every `purge` that works on the same ledger needs the
  profile. A second `ledger()` or `serve` without it deletes at 90 days.
- `moltrust-ledger purge --retention-days 30` without `--profile` does what it
  says.
- Rows you send to your own sink or to a SIEM are kept by that system.
- The period is a minimum inside the ledger. It does not replace a backup.
