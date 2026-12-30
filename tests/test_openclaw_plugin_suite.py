"""Run the @moltrust/openclaw-plugin suite (moltrust-openclaw-v2) under pytest.

Origin: external report 19.12.2026 (ops DEFEKT-OPENCLAW-1219). The plugin's
trust gate read `.score`, /skill/trust-score returns `trust_score`, and every
DID passed the gate in 2.0.0-alpha.2. Its vitest suite existed but no CI job
ran it; only `npm publish` (prepublishOnly) did. This file puts the suite into
the "pytest (whole suite)" job, which runs everything under tests/.

`npm run build` is tsc, so a type that drifts from src/ fails here too.
moltrust-openclaw-v2/tests/trust-score-api-shape.test.ts holds the cases from
the report, with the endpoint's own bodies.

In CI a missing node/npm is a failure, not a skip: a suite that silently does
not run is the defect this file exists to close.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parent.parent / "moltrust-openclaw-v2"
NPM = shutil.which("npm")
IN_CI = os.environ.get("CI") == "true" or os.environ.get("GITHUB_ACTIONS") == "true"


def _npm(*args: str, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        [NPM, *args],
        cwd=PKG,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "npm_config_update_notifier": "false"},
    )


@pytest.fixture(scope="module")
def installed():
    if not NPM:
        if IN_CI:
            pytest.fail("npm not found on the CI runner; the openclaw plugin suite would not run")
        pytest.skip("npm not available")
    r = _npm("ci", "--ignore-scripts", "--no-audit", "--no-fund", timeout=240)
    assert r.returncode == 0, f"npm ci failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}"
    return True


def test_openclaw_plugin_builds(installed):
    r = _npm("run", "build", timeout=180)
    assert r.returncode == 0, f"tsc failed:\n{r.stdout[-3000:]}\n{r.stderr[-2000:]}"


def test_openclaw_plugin_vitest(installed):
    r = _npm("test", timeout=240)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"vitest failed:\n{out[-6000:]}"
    # The suite from the report has to be among the files that ran.
    assert "trust-score-api-shape.test.ts" in out, out[-3000:]


# --- scripts/check_openclaw_host_contract.mjs, the check behind the invariant
# e-openclaw-host-loads-gate (ops DEFEKT-OPENCLAW-HOST-1223, 23.12.2026)

CHECK = PKG.parent / "scripts" / "check_openclaw_host_contract.mjs"


def _verdict(pkg_dir: Path, check: Path = CHECK) -> str:
    r = subprocess.run(["node", str(check), str(pkg_dir)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.strip()


@pytest.fixture
def package(installed, tmp_path):
    """The package as npm would ship it, to be changed by a test."""
    r = _npm("run", "build", timeout=180)
    assert r.returncode == 0, r.stdout[-3000:]
    shutil.copytree(PKG / "dist", tmp_path / "dist")
    for name in ("package.json", "openclaw.plugin.json"):
        shutil.copy(PKG / name, tmp_path / name)
    return tmp_path


def _edit_manifest(package: Path, change) -> None:
    file = package / "openclaw.plugin.json"
    manifest = json.loads(file.read_text())
    change(manifest)
    file.write_text(json.dumps(manifest))


def _edit_entry(package: Path, old: str, new: str) -> None:
    file = package / "dist" / "index.js"
    text = file.read_text()
    assert old in text, old
    file.write_text(text.replace(old, new))


def test_host_contract_holds_for_this_checkout(package):
    version = json.loads((PKG / "package.json").read_text())["version"]
    assert _verdict(package) == f"openclaw-host=gates; 3 tools, calls, messages and installs, {version}"


def test_host_contract_without_startup_is_open(package):
    """The state of 2.0.0-alpha.3 that let payments through."""
    _edit_manifest(package, lambda m: m.pop("activation"))
    assert _verdict(package).startswith("openclaw-host=OPEN the host does not start it")


def test_host_contract_undeclared_tool_is_open(package):
    _edit_manifest(package, lambda m: m["contracts"]["tools"].remove("moltrust_endorse"))
    assert "the host drops moltrust_endorse (" in _verdict(package)


def test_host_contract_tool_without_execute_is_open(package):
    _edit_entry(package, "execute: async", "handler: async")
    assert "the host drops moltrust_verify, moltrust_trust_score, moltrust_endorse (" in _verdict(package)


def test_host_contract_inbound_claim_is_no_gate(package):
    _edit_entry(package, 'api.on("before_dispatch"', 'api.on("inbound_claim"')
    assert "no before_dispatch hook" in _verdict(package)


def test_host_contract_open_gate_is_open(package):
    """A gate that compares nothing: the defect of 2.0.0-alpha.2."""
    client = package / "dist" / "client.js"
    text = client.read_text()
    assert "r.trust_score" in text
    client.write_text(text.replace("r.trust_score", "99"))
    out = _verdict(package)
    assert "; pay_send passes at score 10" in "; " + out.removeprefix("openclaw-host=OPEN ")
    assert "a message passes at score 10" in out


def test_host_contract_ungated_mcp_payment_tool_is_open(package):
    hook = package / "dist" / "hooks" / "before-tool-call.js"
    text = hook.read_text()
    assert 'const MCP_SEPARATOR = "__"' in text
    hook.write_text(text.replace('const MCP_SEPARATOR = "__"', 'const MCP_SEPARATOR = "~"'))
    out = _verdict(package)
    assert out.startswith("openclaw-host=OPEN wallet__pay_send passes at score 10; "
                          "wallet__pay_send passes at a withheld score;"), out


def _edit_install_hook(package: Path, old: str, new: str) -> None:
    hook = package / "dist" / "hooks" / "before-install.js"
    text = hook.read_text()
    assert old in text, old
    hook.write_text(text.replace(old, new))


def test_host_contract_install_lists_of_alpha_3_are_open(package):
    """2.0.0-alpha.3 read `plugin.id` and `requestedSpecifier`, fields no host
    fills in (external report 24.12.2026, ops DEFEKT-OPENCLAW-1224)."""
    hook = package / "dist" / "hooks" / "before-install.js"
    hook.write_text("""
export function makeBeforeInstallHandler({ cfg }) {
  return (event) => {
    const name = event.plugin?.packageName ?? event.plugin?.id ?? event.requestedSpecifier;
    if (!name) return undefined;
    if (cfg.installBlocklist.includes(name)) return { block: true };
    if (cfg.installAllowlist.length > 0 && !cfg.installAllowlist.includes(name)) return { block: true };
    return undefined;
  };
}
""")
    out = _verdict(package)
    assert out.startswith("openclaw-host=OPEN a package passes the blocklist by probe-plugin; "), out
    for what in ("a bundle or a package without a name", "a bundle from npm", "a skill"):
        assert f"{what} passes the allowlist" in out, out
    assert "a skill passes the blocklist by probe-skill" in out, out


def test_host_contract_blocklist_without_the_plugin_id_is_open(package):
    _edit_install_hook(package, "event.plugin?.pluginId", "undefined")
    _edit_install_hook(package, "event.targetName", "undefined")
    assert "a package passes the blocklist by probe-plugin" in _verdict(package)


def test_host_contract_blocking_every_install_is_open(package):
    """A gate that blocks everything must not count as a working one."""
    _edit_entry(package, 'api.on("before_install", makeBeforeInstallHandler({ cfg, logger })',
                'api.on("before_install", () => ({ block: true })')
    out = _verdict(package)
    assert "a package is blocked while on the allowlist" in out, out
    assert "a skill is blocked without lists" in out, out


def test_host_contract_missing_package_is_unreadable(tmp_path):
    assert _verdict(tmp_path / "nothing").startswith("UNREADABLE")


# --- scripts/check_openclaw_full_did.mjs, the check behind the invariant
# e-openclaw-full-did (ops DEFEKT-OPENCLAW-DID-1230, 30.12.2026)

FULL_DID = PKG.parent / "scripts" / "check_openclaw_full_did.mjs"


def test_full_did_holds_for_this_checkout(package):
    version = json.loads((PKG / "package.json").read_text())["version"]
    assert _verdict(package, FULL_DID) == f"openclaw-did=full; 32 cases, {version}"


def test_full_did_three_part_pattern_is_open(package):
    """The patterns of 2.0.0-alpha.4."""
    (package / "dist" / "utils.js").write_text("""
const ANY = /\\bdid:[a-z0-9]+:[a-zA-Z0-9._%-]+/g;
const FULL = /^did:[a-z0-9]+:[a-zA-Z0-9._%-]+$/;
export const extractDids = (input) => [...new Set(JSON.stringify(input).match(ANY) ?? [])];
export const claimsDid = (value) => FULL.test(value);
export const isCompleteDid = () => true;
export const shown = (value) => value;
""")
    out = _verdict(package, FULL_DID)
    assert out.startswith("openclaw-did=OPEN "), out
    assert "message from did:web:example.com:agents:bob (failOpen false) passes" in out, out


def test_full_did_refusing_everybody_is_open(package):
    _edit_entry(package, 'api.on("before_dispatch", makeBeforeDispatchHandler({ cfg, client, logger })',
                'api.on("before_dispatch", () => ({ handled: true })')
    out = _verdict(package, FULL_DID)
    assert "message from did:moltrust:d34ed796a4dc4698 (failOpen false) is blocked" in out, out
    assert "message from +41000000000 (failOpen false) is blocked" in out, out


def test_full_did_missing_package_is_unreadable(tmp_path):
    assert _verdict(tmp_path / "nothing", FULL_DID).startswith("UNREADABLE")
