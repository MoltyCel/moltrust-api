# Security policy

## Reporting a vulnerability

Report security problems privately, through either of these routes:

- **GitHub private vulnerability reporting:** on the Security tab of this
  repository, choose "Report a vulnerability", or open
  https://github.com/MoltyCel/moltrust-api/security/advisories/new.
- **Email:** hello@moltrust.ch. This is the contact published in
  https://moltrust.ch/.well-known/security.txt.

Please keep security problems out of public issues, pull requests and
discussions.

A report we can act on names the affected file, endpoint or package version,
the steps to reproduce, and the result you observed. English or German.

## Response times

- We acknowledge receipt within 5 working days (Monday to Friday, public
  holidays in Zurich excluded).
- We send a first assessment within 14 calendar days of receipt: whether we
  could reproduce the problem, how we rate its severity, and the next step.
- After that we keep you informed until the fix is released or the report is
  closed.

## Disclosure

Disclosure is coordinated with the reporter. Public disclosure follows the
release of a fix and takes place no later than 90 days after we received the
report, also when no fix is available by then. The reporter and MolTrust can
agree on a different date in writing. We publish a GitHub security advisory
for this repository and credit the reporter by name, unless they ask us not
to.

## Scope

This policy covers the code in this repository and the MolTrust API service
built from it at https://api.moltrust.ch. Security fixes go into the latest released
version.

Out of scope:

- vulnerabilities in third-party dependencies without a demonstrated effect on
  this code (please report those to the upstream project),
- denial of service by request volume,
- social engineering, physical attacks, and findings that require an already
  compromised user device.

If you are not sure which MolTrust repository or service is affected, report
it here or by email; we forward it internally.
