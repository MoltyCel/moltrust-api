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
