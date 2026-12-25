"""ops DEFEKT-RESTIC-AUFBEWAHRUNG-1223: the guard c-offsite-retention.

The off-site repository may hold 7 daily, 4 weekly and 6 monthly snapshots per
host and tag. Until 23.12.2026 it held every day since the first run. Each way to hold
more turns the guard red, a year of normal days keeps it silent.

restic is a stub that prints a list; the real one runs in
tests/test_backup_db.py::test_old_snapshots_leave_under_the_policy.
"""
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
GUARD = ROOT / "scripts" / "check_offsite_retention.py"
OFFSITE = ROOT / "scripts" / "offsite_backup.sh"
REPO = "sftp:u987654@u987654.your-storagebox.de:/moltrust"
TODAY = dt.datetime.now(dt.timezone.utc).date()


def promised(days) -> set:
    """What 7 daily, 4 weekly and 6 monthly keep of these days, as restic counts:
    the newest of each period, and the oldest day while a count is not used up."""
    keep = set()
    for n, period in ((7, lambda d: d), (4, lambda d: d.isocalendar()[:2]),
                      (6, lambda d: (d.year, d.month))):
        newest = {}
        for d in sorted(days, reverse=True):
            newest.setdefault(period(d), d)
        keep |= set(list(newest.values())[:n])
        if len(newest) < n:
            keep.add(min(days))
    return keep


def snap(day: dt.date, tags=("daily",), host="moltstack") -> dict:
    return {"time": f"{day}T03:30:05.053967077Z", "hostname": host, "tags": list(tags),
            "paths": ["/x"], "short_id": "1a2b3c4d"}


def back(n: int) -> dt.date:
    return TODAY - dt.timedelta(days=n)


@pytest.fixture
def guard(tmp_path):
    stub = tmp_path / "restic"
    stub.write_text('#!/usr/bin/env bash\necho "$*" >> "$0.calls"\n'
                    '[ -e "$0.fail" ] && { echo "Fatal: unable to open $RESTIC_REPOSITORY" >&2; exit 1; }\n'
                    'cat "$0.json"\n')
    stub.chmod(0o755)
    (tmp_path / "offsite.env").write_text(f"RESTIC_REPOSITORY={REPO}\n")

    def run(snaps):
        if isinstance(snaps, Exception):
            (tmp_path / "restic.fail").touch()
        else:
            (tmp_path / "restic.json").write_text(
                snaps if isinstance(snaps, str) else json.dumps(snaps))
        p = subprocess.run([sys.executable, "-I", str(GUARD)], capture_output=True, text=True,
                           timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                                            "RESTIC_BIN": str(stub),
                                            "OFFSITE_ENV": str(tmp_path / "offsite.env")})
        assert "u987654" not in p.stdout + p.stderr
        return p.returncode, p.stdout.strip().splitlines()

    run.calls = lambda: (tmp_path / "restic.calls").read_text()
    return run


def test_every_day_since_october_is_a_finding(guard):
    """The state of 23.12.2026: 59 snapshots of tag daily, nothing ever left."""
    rc, out = guard([snap(back(i)) for i in range(58)] + [snap(back(0))])
    assert rc == 1 and out[-1] == "1"
    assert "59 Staende" in out[0] and "hoechstens 17" in out[0]


def test_a_snapshot_older_than_the_promise_is_a_finding(guard):
    """A few old ones that no rule reaches do not raise the count, only the age."""
    rc, out = guard([snap(back(0)), snap(back(187))])
    assert rc == 1 and out[-1] == "1" and "187 Tage" in out[0]
    assert guard([snap(back(0)), snap(back(186))]) == (0, ["0"])


@pytest.mark.parametrize("host,tags", [("laptop", ["notes"]), ("moltstack", ["manual"]),
                                       ("moltstack", []), ("moltstack", None)])
def test_a_second_writer_is_held_to_the_same_numbers(guard, host, tags):
    """23.12.2026: 36 snapshots of another host lay in the repository, and the
    retention named only the tag of the server."""
    other = [dict(snap(back(i), host=host), tags=tags) for i in range(36)]
    rc, out = guard([snap(back(0))] + other)
    assert rc == 1 and out[-1] == "1" and "36 Staende" in out[0] and host in out[0]
    assert guard([snap(back(0))] + other[:17]) == (0, ["0"])


def test_a_new_kind_of_snapshot_every_day_is_a_finding(guard):
    """The defect in its other shape: a tag with a date in it. Every group is
    small and young, only their number grows."""
    kinds = [snap(back(i), tags=(f"daily-{back(i)}",)) for i in range(4)]
    rc, out = guard([snap(back(0))] + kinds)
    assert rc == 1 and out[-1] == "1" and "5 Arten" in out[0]
    assert guard([snap(back(0))] + kinds[:2]) == (0, ["0"])


def test_the_tags_are_counted_apart(guard):
    days = [back(i) for i in range(17)]
    both = [snap(d) for d in days] + [snap(d, tags=("daily-db",)) for d in days]
    assert guard(both) == (0, ["0"])
    assert guard(both + [snap(back(17), tags=("daily-db",))])[0] == 1


def test_the_normal_year_is_silent():
    """Silence probe over 400 days: one snapshot more each day, then the policy.
    Neither the state after the run nor the one before forget is a finding."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_offsite_retention as g
    held, most, oldest = set(), 0, 0
    start = dt.date(2026, 10, 27)
    for i in range(400):
        day = start + dt.timedelta(days=i)
        held.add(day)
        assert g.findings([snap(d) for d in held], day) == []
        held = promised(held)
        assert g.findings([snap(d) for d in held], day) == []
        most, oldest = max(most, len(held)), max(oldest, (day - min(held)).days)
    # the bounds are close to what a year reaches, not far above it
    assert 13 <= most <= g.MAX_COUNT and 150 <= oldest <= g.MAX_AGE_DAYS


@pytest.mark.parametrize("answer", [RuntimeError(), "", "not json", "[]", '[{"hostname": "moltstack"}]'])
def test_without_a_readable_list_it_is_not_green(guard, answer):
    rc, out = guard(answer)
    assert rc == 2 and out[0].startswith("UNREADABLE")


def test_only_newer_tag_present_is_not_green(guard):
    """The tag daily has to be there: an empty group is no kept promise."""
    rc, out = guard([snap(back(0), tags=("daily-db",))])
    assert rc == 2 and out[0].startswith("UNREADABLE")


def test_it_only_reads(guard):
    guard([snap(back(0))])
    assert guard.calls().split() == ["snapshots", "--no-lock", "--json"]


def test_the_backup_script_applies_the_same_numbers_to_everything():
    """One policy, two places: what offsite_backup.sh keeps is what the guard
    expects. One forget for the whole repository, without a filter that leaves
    a writer out, and not grouped by paths: a changed list would never leave."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_offsite_retention as g
    code = "\n".join(z for z in OFFSITE.read_text().splitlines() if not z.lstrip().startswith("#"))
    forgets = re.findall(r'"\$RESTIC" forget .*', code.replace("\\\n", " "))
    assert len(forgets) == 1
    f = forgets[0]
    assert {k: int(v) for k, v in re.findall(r"--keep-(\w+) (\d+)", f)} == g.KEEP
    assert "--group-by host,tags " in f and "--prune" in f
    assert "--tag" not in f and "--host" not in f and "--path" not in f


def test_the_invariant_runs_this_guard_and_expects_zero():
    inv = yaml.safe_load((ROOT / "docs/invariants/c-offsite-retention.yaml").read_text())
    assert "scripts/check_offsite_retention.py" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "eq", "wert": 0}
    assert inv["autofix"] == "none"
