#!/usr/bin/env python3
"""Checks before a package release, and the release tag after it.

Used by the publish workflows of every MolTrust package through the composite
action next to this file. Standard library and git only.

  release_check.py check   all checks; writes name, version, commit, tag, publish to GITHUB_OUTPUT
  release_check.py tag     creates the release tag (job with contents: write), nothing else

The Go is Lars' approval of the run: the publish job names an environment in
which he is the required reviewer, and the title of the run names package,
version and commit. What he approves is what this check has compared with the
repository before he is asked. npm and PyPI trust the workflow in that
environment only, so a workflow that leaves it out cannot publish.

The approval needs "deployments: write" on GitHub, and changing the environment
needs "administration: write". The access tokens of the workers and the GitHub
App of the chat have neither (measured 01.01.2027). A token that gets one of
them could approve in Lars' name.

An environment without these rules lets every job through. This check therefore
reads them and refuses when they are missing.

One approval publishes once: a version exists once on npm and PyPI, and a
version that is already there ends the run.

The package is built from the commit the run started on (GITHUB_SHA on main),
because the provenance statement names that one. The package directory there
must be identical to the approved commit. The tag names the approved commit.

Exit 0 all checks passed, 1 refused, 2 could not be determined. 2 refuses too.
"""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

REVIEWER_ID = 262346350  # MoltyCel, the account of Lars; an id survives a rename
API = "https://api.github.com"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-.]?[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?")
SHA = re.compile(r"[0-9a-f]{40}")


class Refused(Exception):
    """A check says no."""


class Unknown(Exception):
    """A check could not be made. Never treated as a yes."""


def request(url, token=None, data=None):
    """(status, parsed JSON or None)."""
    headers = {"Accept": "application/json", "User-Agent": "release-check", "Cache-Control": "no-cache"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None
    except (OSError, ValueError) as e:
        raise Unknown("%s: %s" % (url.split("?")[0], e))


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    if r.returncode:
        raise Refused("git %s: %s" % (" ".join(args[:2]), r.stderr.strip()[-200:]))
    return r.stdout


# --- the package ----------------------------------------------------------------

def package_at(commit, path, registry):
    """(name, version) of the package file at a commit."""
    name = "package.json" if registry == "npm" else "pyproject.toml"
    text = git("show", "%s:%s" % (commit, name if path == "." else "%s/%s" % (path, name)))
    try:
        if registry == "npm":
            d = json.loads(text)
        else:
            import tomllib  # Python 3.11; npm packages do without it
            d = tomllib.loads(text)["project"]
        return d["name"], d["version"]
    except (ValueError, KeyError) as e:
        raise Refused("%s at %s is not readable: %r" % (name, commit[:12], e))


def same_package(commit, run_sha, path):
    """The package directory is unchanged between the approved commit and the run."""
    changed = git("diff", "--name-only", commit, run_sha, "--", path, ":(exclude).github").split()
    if changed:
        raise Refused("main has moved on in this package since %s (%s%s); name a newer commit"
                      % (commit[:12], ", ".join(changed[:5]), " ..." if len(changed) > 5 else ""))


def on_registry(registry, name, version):
    if registry == "npm":
        status, doc = request("https://registry.npmjs.org/" + name.replace("/", "%2f"))
        if status == 404:
            return False
        if status != 200 or not isinstance((doc or {}).get("versions"), dict):
            raise Unknown("npm registry answered %s for %s" % (status, name))
        # A version that was unpublished stays in "time" and cannot be used again.
        return version in doc["versions"] or version in (doc.get("time") or {})
    status, _ = request("https://pypi.org/pypi/%s/%s/json" % (name, version))
    if status not in (200, 404):
        raise Unknown("PyPI answered %s for %s" % (status, name))
    return status == 200


# --- the environment that holds the approval ----------------------------------------

def environment_problems(env, branches):
    """What is missing so that only Lars lets a job from main through."""
    rules = {r.get("type"): r for r in env.get("protection_rules") or []}
    found = []
    review = rules.get("required_reviewers") or {}
    reviewers = [(r.get("type"), (r.get("reviewer") or {}).get("id")) for r in review.get("reviewers") or []]
    if reviewers != [("User", REVIEWER_ID)]:
        found.append("Lars is not the only required reviewer")
    if review.get("prevent_self_review"):
        found.append("self-review is prevented, and runs start under his own account")
    policy = env.get("deployment_branch_policy") or {}
    if not policy.get("custom_branch_policies") or [(b.get("type", "branch"), b.get("name")) for b in branches] != [("branch", "main")]:
        found.append("it is open to other branches than main")
    return found


def check_environment(repo, name, token):
    url = "%s/repos/%s/environments/%s" % (API, repo, urllib.parse.quote(name, safe=""))
    status, env = request(url, token)
    if status == 404:
        raise Refused("environment %s does not exist in %s" % (name, repo))
    if status != 200:
        raise Unknown("GitHub answered %s for environment %s" % (status, name))
    branches = []
    if (env.get("deployment_branch_policy") or {}).get("custom_branch_policies"):
        status, doc = request(url + "/deployment-branch-policies?per_page=100", token)
        if status != 200 or len(doc["branch_policies"]) != doc["total_count"]:
            raise Unknown("GitHub answered %s for the branches of environment %s" % (status, name))
        branches = doc["branch_policies"]
    found = environment_problems(env, branches)
    if found:
        raise Refused("environment %s does not hold the approval: %s" % (name, "; ".join(found)))


# --- the tag ----------------------------------------------------------------------

def tag_commit(repo, tag, token):
    """Commit the tag points to on GitHub, or None."""
    status, ref = request("%s/repos/%s/git/ref/tags/%s" % (API, repo, urllib.parse.quote(tag)), token)
    if status == 404:
        return None
    if status != 200:
        raise Unknown("GitHub answered %s for tag %s" % (status, tag))
    obj = ref["object"]
    while obj["type"] == "tag":
        status, t = request("%s/repos/%s/git/tags/%s" % (API, repo, obj["sha"]), token)
        if status != 200:
            raise Unknown("GitHub answered %s for tag object %s" % (status, obj["sha"]))
        obj = t["object"]
    return obj["sha"]


def check_tag(repo, tag, commit, token):
    """True if the tag is there already, and on the right commit."""
    there = tag_commit(repo, tag, token)
    if there not in (None, commit):
        raise Refused("tag %s already exists and points to %s" % (tag, there))
    return there is not None


def make_tag(repo, tag, commit, message, token):
    if check_tag(repo, tag, commit, token):
        print("tag %s is there already, on %s" % (tag, commit))
        return
    status, obj = request("%s/repos/%s/git/tags" % (API, repo), token, {
        "tag": tag, "message": message, "object": commit, "type": "commit",
        "tagger": {"name": "Lars Kroehl", "email": "lars@moltrust.ch"}})
    if status != 201:
        raise Unknown("GitHub answered %s when creating the tag object" % status)
    status, _ = request("%s/repos/%s/git/refs" % (API, repo), token,
                        {"ref": "refs/tags/" + tag, "sha": obj["sha"]})
    if status != 201 and not check_tag(repo, tag, commit, token):
        raise Unknown("GitHub answered %s when creating tag %s" % (status, tag))
    print("tag %s set on %s" % (tag, commit))


# --- entry points -----------------------------------------------------------------

def check(env):
    package, registry, path = env["PACKAGE"], env["REGISTRY"], env["PACKAGE_PATH"]
    run_sha, event = env["GITHUB_SHA"], env["GITHUB_EVENT_NAME"]
    if registry not in ("npm", "pypi"):
        raise Refused("registry must be npm or pypi")
    dispatch = event == "workflow_dispatch"
    publish = dispatch and env.get("DRY_RUN") == "false"
    if not dispatch and event != "pull_request":
        raise Refused("this workflow publishes from workflow_dispatch only, not from " + event)

    name, here = package_at(run_sha, path, registry)
    if name != package:
        raise Refused("the package file names %s, this workflow publishes %s" % (name, package))
    version, commit = env.get("VERSION", ""), env.get("COMMIT", "")
    if not publish:
        # Dry run: version and commit are optional, but wrong ones still fail.
        version, commit = version or here, commit or run_sha
    if not VERSION.fullmatch(version):
        raise Refused("version %r is not a version" % version)
    if not SHA.fullmatch(commit):
        raise Refused("commit must be the full 40-character SHA")
    if dispatch:
        if env["GITHUB_REF"] != "refs/heads/main":
            raise Refused("start this workflow from main, not from " + env["GITHUB_REF"])
        if subprocess.run(["git", "merge-base", "--is-ancestor", commit, run_sha]).returncode:
            raise Refused("commit %s is not on main" % commit)
    at_commit = package_at(commit, path, registry)
    if at_commit != (package, version):
        raise Refused("commit %s holds %s %s, not %s %s" % (commit[:12], *at_commit, package, version))
    same_package(commit, run_sha, path)

    exists = on_registry(registry, package, version)
    tag = env["TAG_PREFIX"] + version
    if publish:
        if exists:
            raise Refused("%s %s is already on %s; one approval publishes once" % (package, version, registry))
        check_tag(env["GITHUB_REPOSITORY"], tag, commit, env["GH_TOKEN"])
        check_environment(env["GITHUB_REPOSITORY"], env["ENVIRONMENT"], env["GH_TOKEN"])
    else:
        # A dry run says what a release would meet, and passes either way.
        try:
            check_environment(env["GITHUB_REPOSITORY"], env["ENVIRONMENT"], env["GH_TOKEN"])
            print("environment %s holds the approval" % env["ENVIRONMENT"])
        except (Refused, Unknown) as e:
            print("::notice::a release would be refused now: %s" % e)
    print("%s %s at %s, tag %s, on %s: %s, publishes after approval: %s"
          % (package, version, commit, tag, registry, exists, publish))
    return {"name": package, "version": version, "commit": commit, "tag": tag,
            "exists": str(exists).lower(), "publish": str(publish).lower()}


def main(argv, env):
    try:
        if argv == ["check"]:
            out = check(env)
            with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
                fh.writelines("%s=%s\n" % x for x in out.items())
        elif argv == ["tag"]:
            make_tag(env["GITHUB_REPOSITORY"], env["TAG"], env["COMMIT"],
                     "%s %s\n\nApproved and published in %s/%s/actions/runs/%s"
                     % (env["PACKAGE"], env["VERSION"], env["GITHUB_SERVER_URL"], env["GITHUB_REPOSITORY"],
                        env["GITHUB_RUN_ID"]), env["GH_TOKEN"])
        else:
            print(__doc__)
            return 2
    except Refused as e:
        print("::error::refused: %s" % e)
        return 1
    except Unknown as e:
        print("::error::not determined, so refused: %s" % e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
