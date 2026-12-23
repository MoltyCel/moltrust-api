# Contributing to moltrust-api

This repository holds the code behind `https://api.moltrust.ch`. Bug reports,
questions and pull requests are welcome.

## Reporting a bug or asking for a feature

Open an issue at <https://github.com/MoltyCel/moltrust-api/issues>. A report we
can act on names the endpoint or file, the request or command you ran, what you
got, and what you expected. The issue form "Defect report" asks for exactly
that.

All issues and their discussion stay public and searchable in the issue
tracker. A maintainer answers new reports, normally within 14 days.

## Reporting a security vulnerability

Do not open a public issue for anything exploitable. Send it privately to the
contact in <https://moltrust.ch/.well-known/security.txt>
(`hello@moltrust.ch`). Please include the steps to reproduce it. We confirm
receipt and keep the report private until a fix is deployed.

## Pull requests

1. Fork the repository and branch from `main`.
2. Keep one change per pull request. Small pull requests are reviewed faster.
3. Write the commit message as a conventional commit:
   `type(scope): description`, for example
   `fix(identity): refuse an empty DID`.
4. Open the pull request against `main` and describe what changes for a caller
   of the API, if anything.
5. A maintainer reviews it. The pull request is merged once the required
   checks are green and the review is done; we squash on merge.

## Requirements for a change

- **Tests.** New functionality comes with tests under `tests/`. A bug fix comes
  with a test that fails before the fix and passes after it.
- **Checks.** Every push runs `.github/workflows/fork-ci.yml` and
  `.github/workflows/lint-errors.yml`. A pull request is merged with these
  green: the pytest jobs, `bandit SAST (gating)` (no new Medium or High
  finding) and `ruff (error class, gating)` (syntax errors and undefined
  names). The broad `ruff` job is informational.
- **Changes to the public HTTP contract** get an entry in `CHANGELOG.md`.
- **Style.** Python 3.12. Follow the style of the file you change.
- **No secrets.** Never commit keys, tokens or passwords. `.env.example` lists
  the variable names; values stay out of the repository.

## Running the tests

```sh
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest pytest-asyncio pytest-timeout httpx
```

Suites that need no database run on their own, for example:

```sh
pytest -q --noconftest tests/test_did_derivation.py
```

The whole suite (`pytest tests/`) needs a PostgreSQL 16 database and the
placeholder environment used in the `pytest (whole suite)` job of
`.github/workflows/fork-ci.yml`; the schema comes from
`.github/scripts/ci_init_db.sh`.

## License

By contributing you agree that your contribution is licensed under the
Apache License 2.0, the license of this repository (see `LICENSE`).
