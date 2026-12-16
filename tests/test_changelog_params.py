"""scripts/check_changelog_params.py: a parameter a changelog names exists in the signature.

Origin: external report of 16.12.2026 (ops X402-RESOURCE-HOOK-1216). Invariant
docs/invariants/c-changelog-params-exist.yaml runs the same script daily.
"""
import importlib.util
import pathlib
import shutil

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_changelog_params",
                                              ROOT / "scripts" / "check_changelog_params.py")
ccp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ccp)


def _copy(tmp_path):
    for log, (paths, _, _) in ccp.CHANGELOGS.items():
        for rel in [log, *paths]:
            src, dst = ROOT / rel, tmp_path / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("node_modules", "__pycache__"))
            else:
                shutil.copy2(src, dst)
    return tmp_path


def test_repo_changelogs_hold(capsys):
    assert ccp.main(["x", str(ROOT)]) == 0
    out = capsys.readouterr().out
    assert "expected_resource on require_moltrust_verdict: ok" in out
    assert "expectedResource on requireMoltrustVerdict: ok" in out
    assert out.strip().splitlines()[-1].startswith("geschlossen ")


def test_the_0_10_0_case_is_caught(tmp_path, capsys):
    """The changelog names a parameter the hook does not have: OFFEN, exit 1."""
    root = _copy(tmp_path)
    gate = root / "sdk/python/src/moltrust_enforce/x402_gate.py"
    src = gate.read_text(encoding="utf-8")
    head = src.index("def require_moltrust_verdict(")
    end = src.index(") -> Callable[[Any], Any]:", head)
    sig = src[head:end]
    gate.write_text(src[:head] + sig.replace("expected_resource", "served_resource")
                    + src[end:], encoding="utf-8")
    assert ccp.main(["x", str(root)]) == 1
    out = capsys.readouterr().out
    assert "expected_resource on require_moltrust_verdict: FEHLT (not in signature)" in out
    assert out.strip().splitlines()[-1].startswith("OFFEN ")


def test_a_function_the_package_does_not_define_is_caught(tmp_path, capsys):
    root = _copy(tmp_path)
    log = root / "packages/x402/CHANGELOG.md"
    text = log.read_text(encoding="utf-8")
    first = text.index("\n## ")
    log.write_text(text[:first] + "\n## [Unreleased]\n\n- `strict` on `requireNothing`.\n"
                   + text[first:], encoding="utf-8")
    assert ccp.main(["x", str(root)]) == 1
    assert "strict on requireNothing: FEHLT (function not found)" in capsys.readouterr().out


def test_no_claim_found_is_not_green(tmp_path, capsys):
    root = _copy(tmp_path)
    for log in ccp.CHANGELOGS:
        (root / log).write_text("# Changelog\n\n## [Unreleased]\n\n- nothing\n", encoding="utf-8")
    assert ccp.main(["x", str(root)]) == 1
    assert "no claim found" in capsys.readouterr().out


def test_claim_forms():
    found = [m.group("param") + ">" + m.group("funcs") for m in ccp.CLAIM.finditer(
        "- **`expected_resource`** on `require_moltrust_verdict` and `check_payment`: x. "
        "passes `accept_legacy_v1=True` to `a` or `b`. `x`: unrelated `y`.")]
    assert found == ["expected_resource>`require_moltrust_verdict` and `check_payment`",
                     "accept_legacy_v1>`a` or `b`"]
