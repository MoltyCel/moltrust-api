"""The npm publish workflow for @moltrust/mpp follows the one for @moltrust/x402.

Origin (ops NPM-HYG, 16.11.2026): the npm page of @moltrust/mpp linked
MoltyCel/moltrust-mpp, a repository that does not exist, and the published
1.0.3 carried an option (failBehavior) this repo did not have. 1.0.4 names
this repository with its directory, restores the option, and goes out over
Trusted Publishing from .github/workflows/npm-publish-mpp.yml. npm trusts that
file by name.
"""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows" / "npm-publish-mpp.yml"
PKG = ROOT / "packages" / "mpp" / "package.json"


def wf():
    return WF.read_text(encoding="utf-8")


def test_workflow_file_name_is_the_one_npm_trusts():
    assert WF.is_file()
    assert "gh workflow run npm-publish-mpp.yml" in wf()


def test_only_the_publish_job_gets_an_oidc_token():
    src = wf()
    assert src.count("id-token: write") == 1
    publish = src.split("\n  publish:\n", 1)[1].split("\n  tag:\n", 1)[0]
    assert "id-token: write" in publish
    assert "environment: npm-publish" in publish
    assert "--provenance" in publish
    assert "npm publish ./dist/*.tgz" in publish


def test_no_stored_token_is_read():
    src = wf()
    assert "secrets." not in src
    assert "NODE_AUTH_TOKEN:" not in src
    assert "_authToken" not in src
    assert "registry-url:" not in src


def test_checks():
    src = wf()
    assert "path: packages/mpp\n" in src
    assert 'grep -niE "generated with|claude code|co-authored-by"' in src
    assert "node --test test/*.test.js" in src
    assert "uses: ./.github/actions/release-verify" in src


def test_a_tag_publishes_nothing():
    # Until 01.01.2027 the tag mpp-v<version> published without an approval.
    head = wf().split("\njobs:", 1)[0]
    assert "push:" not in head
    assert "uses: ./.github/actions/release-check" in wf()
    assert "tag-prefix: mpp-v" in wf()


def test_actions_pinned_by_full_sha():
    for line in wf().splitlines():
        m = re.search(r"uses:\s*(\S+)", line)
        if m and not m.group(1).startswith("./"):
            assert re.search(r"@[0-9a-f]{40}$", m.group(1)), line


def test_package_names_this_repository_and_a_newer_version():
    pkg = json.loads(PKG.read_text(encoding="utf-8"))
    repo = pkg.get("repository") or {}
    assert repo.get("url") == "git+https://github.com/MoltyCel/moltrust-api.git"
    assert repo.get("directory") == "packages/mpp"
    # 1.0.3 is on npm and cannot be republished.
    major, minor, patch = (int(x) for x in pkg["version"].split("."))
    assert (major, minor, patch) > (1, 0, 3)


def test_fail_behavior_is_back_in_code_and_types():
    js = (ROOT / "packages" / "mpp" / "index.js").read_text(encoding="utf-8")
    dts = (ROOT / "packages" / "mpp" / "index.d.ts").read_text(encoding="utf-8")
    assert "failBehavior = 'open'" in js and "failBehavior === 'closed'" in js
    assert "failBehavior?: 'open' | 'closed';" in dts
