#!/usr/bin/env python3
"""Do both gate packages refuse a used proof in every spelling of it.

    python3 scripts/check_gate_replay_spelling.py [repo root]

Ops DEFEKT-SEEN-1222, 2026-12-22. A host that passes `seen` to the gate of
moltrust-enforce or @moltrust/x402 wants a proof to count once. The proof is a
64-byte signature sent as base64url text, and the decoders read several texts
as the same bytes. `seen` was asked about the text, so a used proof passed
again when it was written differently.

This runs the replay vectors of packages/x402/test/parity-vectors.json against
the code in the checkout, in Python and in Node: first request, second request,
and the keys the store was asked about. Offline, no DID is registered.

Output: one line per broken vector, then a last line "geschlossen <n> von <n>"
(both packages counted), "OFFEN <k> von <n>", or "UNREADABLE <why>" when a
package or the vectors cannot be loaded. Exit 0 / 1. Invariant
c-gate-replay-one-key.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

VECTORS = "packages/x402/test/parity-vectors.json"
PYTHON_SRC = "sdk/python/src"
JS_PACKAGE = "packages/x402"

_NODE = r"""
const [file, pkg] = process.argv.slice(1);
const fx = JSON.parse(require('fs').readFileSync(file, 'utf8'));
const { gateFor } = require(pkg);
process.stdout.write(JSON.stringify(fx.replay_vectors.map((v) => {
  const asked = [];
  const seen = (key) => { asked.push(key); return asked.indexOf(key) === asked.length - 1; };
  const decide = gateFor(Object.assign({ jwks: fx.jwks, seen }, v.options));
  const first = decide(v.method, v.path, v.first, fx.now_ms).reason;
  const second = decide(v.method, v.path, v.second, fx.now_ms).reason;
  return { first, second, seen: asked };
})));
"""


def run_python(fixture: dict, require_moltrust) -> list[dict]:
    """What the Python gate answers to each replay vector."""
    out = []
    now = fixture["now_ms"] / 1000.0
    for v in fixture["replay_vectors"]:
        asked: list[str] = []

        def seen(key: str, asked=asked) -> bool:
            asked.append(key)
            return asked.count(key) == 1

        opts = v["options"]
        gate = require_moltrust(min_score=opts.get("minScore"), jwks=fixture["jwks"],
                                allow_withheld=bool(opts.get("allowWithheld", False)),
                                allow_track_record=bool(opts.get("allowTrackRecord", False)),
                                seen=seen)
        first = gate(v["method"], v["path"], v["first"], now=now).reason
        second = gate(v["method"], v["path"], v["second"], now=now).reason
        out.append({"first": first, "second": second, "seen": asked})
    return out


def run_node(vectors: pathlib.Path, package: pathlib.Path) -> list[dict]:
    """What the JavaScript gate answers to each replay vector."""
    env = dict(os.environ, MOLTRUST_NO_AUTO_REGISTER="1")
    done = subprocess.run(["node", "-e", _NODE, str(vectors), str(package)], env=env,
                          capture_output=True, text=True, timeout=60, check=True)
    return json.loads(done.stdout)


def broken(fixture: dict, answers: list[dict]) -> list[str]:
    """The vectors whose answer is not the expected one."""
    vectors = fixture["replay_vectors"]
    if len(answers) != len(vectors):
        raise LookupError(f"{len(answers)} answers for {len(vectors)} vectors")
    return [f"{v['name']}: {a['first']}, {a['second']}"
            for v, a in zip(vectors, answers) if a != v["expected"]]


def main(argv: list[str]) -> int:
    root = pathlib.Path(argv[1] if len(argv) > 1 else ".").resolve()
    vectors = root / VECTORS
    try:
        fixture = json.loads(vectors.read_text(encoding="utf-8"))
        if not fixture["replay_vectors"]:
            raise LookupError("no replay vectors")
        sys.path.insert(0, str(root / PYTHON_SRC))
        from moltrust_enforce.gate import require_moltrust

        answers = {"moltrust-enforce": run_python(fixture, require_moltrust),
                   "@moltrust/x402": run_node(vectors, root / JS_PACKAGE)}
    except Exception as exc:
        print(f"UNREADABLE {type(exc).__name__}: {str(exc)[:120]}")
        return 1
    total = bad = 0
    for package, got in answers.items():
        total += len(got)
        for line in broken(fixture, got):
            bad += 1
            print(f"{package}: {line}")
    print(f"OFFEN {bad} von {total}" if bad else f"geschlossen {total} von {total}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
