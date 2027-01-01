"""Nothing is published without Lars' approval of package, version and commit.

Origin (ops RELEASE-OHNE-HANDGRIFF-0101, 01.01.2027): after one approval from
Lars the workflow publishes and sets the tag by itself. The environment of the
publish job holds the approval, and .github/actions/release-check refuses when
it does not, so every way around it has a case here. No network: git runs on a
repository in tmp_path, the registry and GitHub answer from a table.
"""
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rc = _load(ROOT / ".github" / "actions" / "release-check" / "release_check.py")
guard = _load(ROOT / "scripts" / "check_release_needs_go.py")

PKG = "@moltrust/demo"


def _git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                          cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo, files):
    for name, text in files.items():
        f = repo / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    """Built once; every test works on its own copy."""
    repo = tmp_path_factory.mktemp("template") / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    return repo, _commit(repo, {"pkg/package.json": json.dumps({"name": PKG, "version": "1.2.3"}),
                                "pkg/index.js": "1"})


class World:
    """A release commit, the registry, and an environment that asks Lars."""

    def __init__(self, repo, commit):
        self.repo, self.sha = repo, commit
        self.published, self.burned, self.tag, self.posted = [], {}, None, []
        self.registry_status = self.environment_status = self.branches_status = 200
        # As GitHub answers for a required reviewer and the branch main.
        self.review = {"type": "required_reviewers", "prevent_self_review": False,
                       "reviewers": [{"type": "User", "reviewer": {"id": rc.REVIEWER_ID, "login": "MoltyCel"}}]}
        self.environment = {"name": "npm-publish", "protection_rules": [self.review, {"type": "branch_policy"}],
                            "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}}
        self.branches = [{"name": "main", "type": "branch"}]
        self.env = {"PACKAGE": PKG, "REGISTRY": "npm", "PACKAGE_PATH": "pkg", "TAG_PREFIX": "demo-v",
                    "VERSION": "1.2.3", "COMMIT": commit, "ENVIRONMENT": "npm-publish", "DRY_RUN": "false",
                    "GH_TOKEN": "t", "GITHUB_SHA": commit, "GITHUB_REF": "refs/heads/main",
                    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": "MoltyCel/demo",
                    "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "5"}

    def request(self, url, token=None, data=None):
        if url == "https://registry.npmjs.org/@moltrust%2fdemo":
            return self.registry_status, {"versions": dict.fromkeys(self.published, {}), "time": self.burned}
        if url.endswith("/MoltyCel/demo/environments/npm-publish"):
            return self.environment_status, self.environment
        if "/environments/npm-publish/deployment-branch-policies" in url:
            return self.branches_status, {"total_count": len(self.branches), "branch_policies": self.branches}
        if "/git/ref/tags/demo-v1.2.3" in url:
            return (200, {"object": {"type": "commit", "sha": self.tag}}) if self.tag else (404, None)
        if data is not None:
            self.posted.append((url, data))
            return 201, {"sha": "0" * 40}
        raise AssertionError("unexpected request " + url)


@pytest.fixture
def world(template, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    shutil.copytree(template[0], repo)
    monkeypatch.chdir(repo)
    w = World(repo, template[1])
    monkeypatch.setattr(rc, "request", w.request)
    return w


def refused(world, text):
    with pytest.raises(rc.Refused, match=text):
        rc.check(world.env)


def test_a_complete_release_goes_to_the_approval(world):
    assert rc.check(world.env) == {"name": PKG, "version": "1.2.3", "commit": world.sha,
                                   "tag": "demo-v1.2.3", "exists": "false", "publish": "true"}


# --- the environment -----------------------------------------------------------

def test_environment_without_rules(world):
    # How npm-publish stood until 01.01.2027: every job went through.
    world.environment.update(protection_rules=[], deployment_branch_policy=None)
    refused(world, "Lars is not the only required reviewer; it is open to other branches")


def test_environment_is_missing(world):
    world.environment_status = 404
    refused(world, "does not exist")


@pytest.mark.parametrize("reviewers", [
    [],
    [{"type": "User", "reviewer": {"id": 1, "login": "MoltyCel"}}],
    [{"type": "Team", "reviewer": {"id": rc.REVIEWER_ID}}],
    [{"type": "User", "reviewer": {"id": rc.REVIEWER_ID}}, {"type": "User", "reviewer": {"id": 1}}],
])
def test_somebody_else_could_approve(world, reviewers):
    world.review["reviewers"] = reviewers
    refused(world, "not the only required reviewer")


def test_lars_could_not_approve_a_run_under_his_own_account(world):
    world.review["prevent_self_review"] = True
    refused(world, "self-review is prevented")


@pytest.mark.parametrize("policy,branches", [
    (None, []),
    ({"protected_branches": True, "custom_branch_policies": False}, []),
    ({"protected_branches": False, "custom_branch_policies": True}, []),
    ({"protected_branches": False, "custom_branch_policies": True}, [{"name": "main"}, {"name": "ops/*"}]),
    ({"protected_branches": False, "custom_branch_policies": True}, [{"name": "main", "type": "tag"}]),
])
def test_another_branch_could_publish(world, policy, branches):
    world.environment["deployment_branch_policy"], world.branches = policy, branches
    refused(world, "open to other branches than main")


# --- package, version, commit ----------------------------------------------------

@pytest.mark.parametrize("where", ["published", "burned"])
def test_one_approval_publishes_once(world, where):
    if where == "published":
        world.published.append("1.2.3")
    else:
        world.burned["1.2.3"] = "2026-01-01"  # unpublished later; npm never takes it again
    refused(world, "already on npm")


def test_version_differs_from_the_package(world):
    world.env["VERSION"] = "1.2.4"
    refused(world, "holds @moltrust/demo 1.2.3")


@pytest.mark.parametrize("version", ["", "latest", "1.2", "1.2.3\npublish=true"])
def test_version_has_to_be_one(world, version):
    world.env["VERSION"] = version
    refused(world, "is not a version")


def test_commit_not_on_main(world):
    _git(world.repo, "checkout", "-qb", "side")
    world.env["COMMIT"] = _commit(world.repo, {"pkg/index.js": "evil"})
    _git(world.repo, "checkout", "-q", "main")
    refused(world, "not on main")


@pytest.mark.parametrize("commit", ["", "main", "abc1234"])
def test_commit_has_to_be_the_full_sha(world, commit):
    world.env["COMMIT"] = commit
    refused(world, "40-character")


def test_run_from_a_branch(world):
    world.env["GITHUB_REF"] = "refs/heads/side"
    refused(world, "start this workflow from main")


@pytest.mark.parametrize("event", ["push", "release", "schedule"])
def test_no_other_trigger_publishes(world, event):
    world.env["GITHUB_EVENT_NAME"] = event
    refused(world, "workflow_dispatch only")


def test_main_moved_on_elsewhere(world):
    world.env["GITHUB_SHA"] = _commit(world.repo, {"app/main.py": "x", ".github/workflows/a.yml": "x"})
    assert rc.check(world.env)["commit"] == world.sha


def test_main_moved_on_in_the_package(world):
    # Otherwise the run would publish code that the approval does not cover.
    world.env["GITHUB_SHA"] = _commit(world.repo, {"pkg/index.js": "2"})
    refused(world, "main has moved on in this package")


@pytest.mark.parametrize("field", ["registry_status", "environment_status", "branches_status"])
def test_no_answer_is_not_a_yes(world, field, capsys):
    setattr(world, field, 503)
    assert rc.main(["check"], world.env) == 2
    assert "not determined, so refused" in capsys.readouterr().out


@pytest.mark.parametrize("dry", ["true", "", None, "False"])
def test_only_the_word_false_ends_the_dry_run(world, dry):
    world.env["DRY_RUN"] = dry
    assert rc.check(world.env)["publish"] == "false"


@pytest.mark.parametrize("status,says", [
    (200, "environment npm-publish holds the approval"),
    (404, "::notice::a release would be refused now: environment npm-publish does not exist"),
    (403, "::notice::a release would be refused now: GitHub answered 403"),
])
def test_a_dry_run_tells_how_the_environment_stands(world, capsys, status, says):
    world.env["DRY_RUN"], world.environment_status = "true", status
    assert rc.check(world.env)["publish"] == "false"
    assert says in capsys.readouterr().out


def test_pull_request_never_publishes(world):
    world.env.update(GITHUB_EVENT_NAME="pull_request", GITHUB_REF="refs/pull/1/merge", VERSION="", COMMIT="")
    world.published.append("1.2.3")
    out = rc.check(world.env)
    assert (out["publish"], out["exists"]) == ("false", "true")


def test_refusal_reaches_the_exit_code(world, capsys):
    world.review["reviewers"] = []
    assert rc.main(["check"], world.env) == 1
    assert "::error::refused" in capsys.readouterr().out


def test_pypi_reads_pyproject(world, monkeypatch):
    pytest.importorskip("tomllib")
    sha = _commit(world.repo, {"py/pyproject.toml": '[project]\nname = "demo"\nversion = "0.4.0"\n'})
    asked = []
    monkeypatch.setattr(rc, "request", lambda url, *a: asked.append(url) or (404, None))
    world.env.update(PACKAGE="demo", REGISTRY="pypi", PACKAGE_PATH="py", VERSION="", COMMIT="", GITHUB_SHA=sha,
                     DRY_RUN="true")
    assert rc.check(world.env)["version"] == "0.4.0"
    assert asked[0] == "https://pypi.org/pypi/demo/0.4.0/json"


# --- the tag ---------------------------------------------------------------------

def test_tag_on_another_commit(world):
    world.tag = "c" * 40
    refused(world, "already exists and points to")


def test_tag_from_an_earlier_attempt_is_fine(world):
    world.tag = world.sha
    assert rc.check(world.env)["publish"] == "true"


def test_tag_is_set_on_the_approved_commit(world):
    world.env["TAG"] = "demo-v1.2.3"
    assert rc.main(["tag"], world.env) == 0
    obj, ref = world.posted
    assert obj[1]["object"] == world.sha
    assert "https://github.com/MoltyCel/demo/actions/runs/5" in obj[1]["message"]
    assert ref[1]["ref"] == "refs/tags/demo-v1.2.3"


def test_an_existing_tag_is_left_alone(world):
    world.env["TAG"], world.tag = "demo-v1.2.3", world.sha
    assert rc.main(["tag"], world.env) == 0
    assert world.posted == []


# --- the workflows -------------------------------------------------------------

WORKFLOWS = ROOT / ".github" / "workflows"
NEW = ["npm-publish-openclaw-plugin.yml", "pypi-publish-enforce.yml", "pypi-publish-x402.yml",
       "npm-publish-mpp.yml", "npm-publish-x402.yml", "npm-publish-ledger.yml"]


def test_every_publishing_workflow_asks_for_the_approval():
    assert guard.check(WORKFLOWS) == []


FROM_A_TAG = """
on:
  push:
    tags: ["x402-v*"]
jobs:
  publish:
    environment: npm-publish
    permissions:
      id-token: write
    steps:
      - run: npm publish --access public --provenance
"""


def test_the_guard_finds_a_workflow_that_publishes_from_a_tag():
    # Finding probe: how mpp, x402 and ledger published until 01.01.2027.
    found = guard.findings(FROM_A_TAG)
    assert "publishes without the release-check action" in found
    assert "starts from something other than workflow_dispatch" in found


@pytest.mark.parametrize("name", NEW)
@pytest.mark.parametrize("old,new,what", [
    ("uses: ./.github/actions/release-check", "uses: ./.github/actions/other", "without the release-check action"),
    ("    if: needs.check.outputs.publish == 'true'\n", "", "does not depend on the answer"),
    ("\n    environment: ", "\n    # environment: ", "outside the environment"),
    ("\n    environment: ", "\n    environment: other-", "outside the environment"),
    ("on:\n", "on:\n  push:\n    tags: ['v*']\n", "other than workflow_dispatch"),
    ("    steps:\n", "    env:\n      NODE_AUTH_TOKEN: x\n    steps:\n", "stored registry token"),
])
def test_the_guard_finds_a_weakened_workflow(name, old, new, what):
    src = (WORKFLOWS / name).read_text(encoding="utf-8")
    assert guard.findings(src) == []
    assert old in src
    assert any(what in f for f in guard.findings(src.replace(old, new)))


@pytest.mark.parametrize("name", NEW)
def test_token_scope_and_pins(name):
    src = (WORKFLOWS / name).read_text(encoding="utf-8")
    jobs = {j.split(":")[0]: j for j in re.split(r"(?m)^  (?=[\w-]+:\s*$)", src.split("\njobs:", 1)[1])}
    assert [n for n, j in jobs.items() if "id-token: write" in j] == ["publish"]
    assert [n for n, j in jobs.items() if "contents: write" in j] == ["tag"]
    # The tag comes after the approval, and nothing is built next to the publishing token.
    assert "needs: [check, publish]" in jobs["tag"]
    assert not re.search(r"npm (ci|install)|pip install|checkout@", jobs["publish"])
    # The title is what Lars reads before he approves.
    assert "from commit {1}', inputs.version, inputs.commit)" in src
    for ref in re.findall(r"uses:\s*(\S+)", src):
        assert ref.startswith("./.github/actions/release-") or re.search(r"@[0-9a-f]{40}$", ref), ref
