#!/usr/bin/env python3
"""Every workflow that can publish a package waits for Lars' approval first.

  check_release_needs_go.py [workflow directory]

Prints one line per finding on stderr and the number of findings on stdout.
Used by tests/test_release_go.py and by the invariant c-release-needs-go.

A workflow can publish when it runs npm publish or the PyPI publish action, or
when it reads a registry token. It then must
  - run the release-check action before, and publish only on its answer
  - publish in the environment that release-check looked at
  - start from workflow_dispatch only, never from a tag or a push
  - read no stored token
"""
import pathlib
import re
import sys

# These published from a tag before the approval existed. They move to
# release-check in the follow-up (RELEASE-OHNE-HANDGRIFF-0101); then this set is empty.
OPEN = {"npm-publish-mpp.yml", "npm-publish-x402.yml", "npm-publish-ledger.yml"}

PUBLISHES = re.compile(r"(?m)^(?!.*--dry-run).*\bnpm (?:stage )?publish\b|gh-action-pypi-publish|\btwine upload\b|\buv publish\b")
TOKEN = re.compile(r"secrets\.\w*(?:NPM|PYPI|TWINE)\w*|_authToken|^\s*(?:NODE_AUTH_TOKEN|TWINE_PASSWORD):", re.I | re.M)


def findings(text):
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    found = []
    if TOKEN.search(code):
        found.append("reads a stored registry token")
    if not PUBLISHES.search(re.sub(r"(?m)^\s*(?:- )?(?:name|description):.*$", "", code)):
        return found
    head, _, body = code.partition("\njobs:")
    jobs = re.split(r"(?m)^  (?=[\w-]+:\s*$)", body)
    publishing = [j for j in jobs if re.search(r"id-token:\s*write", j)]
    if not re.search(r"(?m)uses: \S*/release-check(?:@[0-9a-f]{40})?\s*(?:#.*)?$", code):
        found.append("publishes without the release-check action")
    if not publishing or not all("needs.check.outputs.publish == 'true'" in j for j in publishing):
        found.append("publish job does not depend on the answer of release-check")
    checked = re.findall(r"(?m)^ {10}environment: (\S+)$", code)
    used = [re.findall(r"(?m)^ {4}environment: (\S+)$", j) for j in publishing]
    if len(checked) != 1 or any(u != checked for u in used):
        found.append("publishes outside the environment that holds the approval")
    if re.search(r"(?m)^  (?:push|release|schedule|workflow_run|issue_comment|pull_request_target):", head):
        found.append("starts from something other than workflow_dispatch")
    return found


def check(folder, skip=OPEN):
    files = sorted(p for p in pathlib.Path(folder).iterdir() if p.suffix in (".yml", ".yaml"))
    if not files:
        raise SystemExit("no workflows in %s" % folder)
    return [(p.name, f) for p in files if p.name not in skip for f in findings(p.read_text(encoding="utf-8"))]


if __name__ == "__main__":
    here = pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows"
    result = check(sys.argv[1] if len(sys.argv) > 1 else here)
    for name, what in result:
        print("%s: %s" % (name, what), file=sys.stderr)
    print(len(result))
