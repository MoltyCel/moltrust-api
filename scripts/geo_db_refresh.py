#!/usr/bin/env python3
"""geo-db-refresh — the monthly copies of two DB-IP databases (ops UC-VID, FIX-IP-DRITTANBIETER-1223).

  dbip-country-lite.mmdb  country of a network: GET /geo/lang and the request log
  dbip-asn-lite.mmdb      operator of a network: the request log

Downloads each "Lite" database (MMDB, CC BY 4.0, no account) for the current
month, or the previous month while the current one is not out yet, checks that it
opens and places 8.8.8.8 at Google in the US, and puts it into data/geo/ in one
rename. app/geo_lang.py and app/network_geo.py reopen a file on their next
lookup.

A file that fails the check never replaces the one in place: the readers keep
answering from the last good copy. Without any copy /geo/lang answers English
and the request log stores no operator and no country; neither asks anyone else.
Every run writes a heartbeat {timestamp, status, detail}; it is ok only when both
files were replaced.

--check downloads nothing. It prints one line per file that is missing,
unreadable, wrong or older than MAX_AGE_DAYS, and the number of such files last,
which is what scripts/selftest.py reads (c-geo-files-current).

IP geolocation by DB-IP (https://db-ip.com).

  python scripts/geo_db_refresh.py [--check]
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import io
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEO_DIR = ROOT / "data" / "geo"
HEARTBEAT = ROOT / "data" / "geo_db_refresh_heartbeat.json"
URL = "https://download.db-ip.com/free/{name}-{month}.mmdb.gz"
UA = "moltrust-geo-db-refresh/1 (+https://moltrust.ch)"
#: Both files are under 10 MB unpacked; anything far larger is neither.
MAX_BYTES = 200 * 1024 * 1024
#: The run is on the 3rd and may take the previous month's file: that one is up
#: to 33 days old then and stays for another 31.
MAX_AGE_DAYS = 70
PROBE_IP = "8.8.8.8"
#: name -> (what the probe address must resolve to, how to read it)
DATABASES = {
    "dbip-country-lite": ("US", lambda r: (r.get("country") or {}).get("iso_code")),
    "dbip-asn-lite": (15169, lambda r: r.get("autonomous_system_number")),
}


def target(name: str) -> Path:
    return GEO_DIR / f"{name}.mmdb"


def months(now: dt.datetime) -> list[str]:
    first = now.replace(day=1)
    previous = (first - dt.timedelta(days=1)).replace(day=1)
    return [f"{first:%Y-%m}", f"{previous:%Y-%m}"]


def download(name: str, month: str, dest: Path) -> None:
    req = urllib.request.Request(URL.format(name=name, month=month), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:  # nosec B310 - fixed https URL
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("download larger than expected")
    with gzip.open(io.BytesIO(data)) as gz, dest.open("wb") as out:
        copied = 0
        while chunk := gz.read(1 << 20):
            copied += len(chunk)
            if copied > MAX_BYTES:
                raise ValueError("database larger than expected")
            out.write(chunk)


def check(name: str, path: Path) -> dt.datetime:
    """Raises unless the file opens and places the probe address right; returns
    the time the database was built."""
    import maxminddb
    expected, read = DATABASES[name]
    with maxminddb.open_database(str(path)) as reader:
        found = read(reader.get(PROBE_IP) or {})
        built = reader.metadata().build_epoch
    if found != expected:
        raise ValueError(f"{PROBE_IP} resolves to {found!r}, expected {expected}")
    return dt.datetime.fromtimestamp(built, dt.timezone.utc)


def heartbeat(status: str, detail: str, now: dt.datetime) -> None:
    HEARTBEAT.parent.mkdir(parents=True, exist_ok=True)
    tmp = HEARTBEAT.with_suffix(".tmp")
    tmp.write_text(json.dumps({"timestamp": now.isoformat(timespec="seconds"),
                               "status": status, "detail": detail}, indent=2))
    os.replace(tmp, HEARTBEAT)
    print(f"geo db refresh: {status}: {detail}")


def refresh(name: str, now: dt.datetime, fetch) -> tuple[bool, str]:
    """Replace one database. (replaced, what happened)."""
    path = target(name)
    tmp = path.with_name(path.name + ".new")
    problems = []
    for month in months(now):
        try:
            fetch(name, month, tmp)
            check(name, tmp)
            size = tmp.stat().st_size
        except Exception as exc:  # noqa: BLE001 - try the previous month, then report
            problems.append(f"{month}: {type(exc).__name__}: {str(exc)[:120]}")
            tmp.unlink(missing_ok=True)
            continue
        os.replace(tmp, path)
        return True, f"{name} {month}, {size} bytes"
    kept = "kept the previous file" if path.exists() else "no file in place"
    return False, f"{name} " + "; ".join(problems) + f"; {kept}"


def status(now: dt.datetime) -> list[str]:
    """One finding per database that is not in place, not right or too old."""
    found = []
    for name in DATABASES:
        path = target(name)
        if not path.is_file():
            found.append(f"{name}: no file at {path}")
            continue
        try:
            built = check(name, path)
        except Exception as exc:  # noqa: BLE001 - any unreadable file is a finding
            found.append(f"{name}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        age = (now - built).days
        if age > MAX_AGE_DAYS:
            found.append(f"{name}: built {built:%Y-%m-%d}, {age} days ago, limit {MAX_AGE_DAYS}")
    return found


def main(argv=None, now: dt.datetime | None = None, fetch=download) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    if "--check" in (argv or []):
        found = status(now)
        for line in found:
            print(f"  {line}")
        print(len(found))
        return 1 if found else 0
    GEO_DIR.mkdir(parents=True, exist_ok=True)
    results = [refresh(name, now, fetch) for name in DATABASES]
    ok = all(replaced for replaced, _ in results)
    heartbeat("ok" if ok else "error", "DB-IP " + " | ".join(text for _, text in results), now)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
