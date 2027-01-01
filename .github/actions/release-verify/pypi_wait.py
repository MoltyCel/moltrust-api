#!/usr/bin/env python3
"""Wait until PyPI serves a version with an attestation for every file.

  pypi_wait.py NAME VERSION

Asks /pypi/<name>/<version>/json, which answers for that version and knows no
stale "latest", then the integrity API for each file. PYPI_WAIT_TRIES (40) and
PYPI_WAIT_PAUSE (15 seconds) set the bound, ten minutes. Exit 1 when it is reached.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def get(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "Cache-Control": "no-cache",
                                               "User-Agent": "release-verify"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except (OSError, ValueError):  # HTTPError included: not there yet, or try again
        return None


def missing(name, version):
    """What is still missing, as text; empty when everything is there."""
    doc = get("https://pypi.org/pypi/%s/%s/json?_cb=%d" % (name, version, time.time()))
    files = [f["filename"] for f in (doc or {}).get("urls", [])]
    if not files:
        return "version not on PyPI"
    for f in files:
        bundle = get("https://pypi.org/integrity/%s/%s/%s/provenance" % (name, version, urllib.parse.quote(f)))
        if not (bundle or {}).get("attestation_bundles"):
            return "no attestation for " + f
        pub = bundle["attestation_bundles"][0]["publisher"]
        print("%s: %s, %s" % (f, pub.get("repository"), pub.get("workflow")))
    return ""


def main(name, version):
    tries, pause = int(os.environ.get("PYPI_WAIT_TRIES", 40)), float(os.environ.get("PYPI_WAIT_PAUSE", 15))
    for i in range(1, tries + 1):
        what = missing(name, version)
        if not what:
            print("%s %s is on PyPI (attempt %d of %d)" % (name, version, i, tries))
            return 0
        print("%s %s: %s (attempt %d of %d)" % (name, version, what, i, tries))
        if i < tries:
            time.sleep(pause)
    print("::error::%s %s: %s after %d attempts" % (name, version, what, tries))
    return 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
