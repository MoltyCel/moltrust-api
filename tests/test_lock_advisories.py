"""requirements.lock against published advisories (ops NACHWEIS-OPENSSF).

No network: OSV answers are recorded below, shortened to the fields that
scripts/lock_advisories.py reads (api.osv.dev, 22.12.2026).
"""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "lock_advisories", ROOT / "scripts" / "lock_advisories.py")
la = importlib.util.module_from_spec(spec)
spec.loader.exec_module(la)

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)


def advisory(id_, published, fixed, severity="MODERATE", package="opentelemetry-api"):
    return {
        "id": id_,
        "published": published,
        "database_specific": {"severity": severity} if severity else {},
        "affected": [{
            "package": {"name": package, "ecosystem": "PyPI"},
            "ranges": [{"type": "ECOSYSTEM",
                        "events": [{"introduced": "0"}, {"fixed": fixed}]}],
        }],
    }


RECORDED = [
    advisory("GHSA-xcq7-p3pf-p88h", "2026-10-22T16:22:07Z", "1.45.1"),
    advisory("GHSA-mf5v-w3w3-f6cg", "2026-11-13T16:43:18Z", "1.45.2"),
]


def numbers(version):
    return tuple(int(part) for part in version.split("."))


def osv(advisories):
    """OSV stand-in: a pin is hit while it is below the fixed release."""
    by_id = {a["id"]: a for a in advisories}

    def get(path, body=None):
        if path != "/querybatch":
            return by_id[path.rsplit("/", 1)[1]]
        results = []
        for query in body["queries"]:
            hit = [{"id": a["id"]} for a in advisories
                   if a["affected"][0]["package"]["name"] == query["package"]["name"]
                   and numbers(query["version"])
                   < numbers(a["affected"][0]["ranges"][0]["events"][1]["fixed"])]
            results.append({"vulns": hit} if hit else {})
        return {"results": results}

    return get


def run(tmp_path, capsys, lock, advisories, *extra):
    path = tmp_path / "requirements.lock"
    path.write_text(lock)
    rc = la.main(["--lock", str(path), *extra], get=osv(advisories), now=NOW)
    return rc, capsys.readouterr().out


def test_the_lock_in_the_repository_is_past_both_recorded_advisories(capsys):
    """Red on be377542, where the lock pinned opentelemetry-api 1.44.0."""
    rc = la.main(["--lock", str(ROOT / "requirements.lock"), "--max-age", "0"],
                 get=osv(RECORDED), now=NOW)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "old=0;" in out


def test_an_old_advisory_is_named_with_its_age_and_fix(tmp_path, capsys):
    rc, out = run(tmp_path, capsys, "opentelemetry-api==1.44.0 \\\n", RECORDED)
    assert rc == 1
    assert "GHSA-xcq7-p3pf-p88h MODERATE, public for 60 days, fixed in 1.45.1" in out
    assert "GHSA-mf5v" not in out  # 38 days, below the limit
    assert "old=1; pins=1" in out


def test_low_severity_and_withdrawn_do_not_count(tmp_path, capsys):
    low = advisory("GHSA-low", "2026-01-01T00:00:00Z", "2.0.0", severity="LOW")
    gone = dict(advisory("GHSA-gone", "2026-01-01T00:00:00Z", "2.0.0"),
                withdrawn="2026-02-01T00:00:00Z")
    rc, out = run(tmp_path, capsys, "opentelemetry-api==1.44.0\n", [low, gone])
    assert rc == 0
    assert "old=0;" in out


def test_unknown_severity_counts(tmp_path, capsys):
    unknown = advisory("PYSEC-1", "2026-01-01T00:00:00Z", "2.0.0", severity=None)
    rc, out = run(tmp_path, capsys, "opentelemetry-api==1.44.0\n", [unknown])
    assert rc == 1
    assert "PYSEC-1 unknown" in out


@pytest.mark.parametrize("answer", [
    OSError("no route"),
    {"results": []},
    {"results": [{"next_page_token": "x"}]},
    {},
])
def test_an_unreadable_source_is_not_a_green_result(tmp_path, capsys, answer):
    def get(path, body=None):
        if isinstance(answer, Exception):
            raise answer
        return answer

    path = tmp_path / "requirements.lock"
    path.write_text("opentelemetry-api==1.44.0\n")
    assert la.main(["--lock", str(path)], get=get, now=NOW) == 2
    out = capsys.readouterr().out
    assert out.startswith("UNREADABLE")
    assert "old=" not in out


def test_an_empty_lock_is_not_a_green_result(tmp_path, capsys):
    rc, out = run(tmp_path, capsys, "# nothing\n", RECORDED)
    assert rc == 2
    assert out.startswith("UNREADABLE")
