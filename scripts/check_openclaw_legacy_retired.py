#!/usr/bin/env python3
"""npm steers nobody to the @moltrust/openclaw package that enforces nothing.

@moltrust/openclaw takes `minTrustScore` in its config and blocks nothing: 1.x
registers no hook, 2.0.0-alpha.0 compares a field the API does not return. The
package with a working gate is @moltrust/openclaw-plugin. On 23.12.2026 the only
deprecation notice pointed the other way (ops DEFEKT-OPENCLAW-ALT-1223).

Read from the npm registry, field `deprecated` per version
(https://github.com/npm/registry/blob/main/docs/responses/package-metadata.md):

  1. every published version of @moltrust/openclaw is deprecated, and the
     notice names @moltrust/openclaw-plugin;
  2. the `latest` version of @moltrust/openclaw-plugin is not deprecated;
  3. no notice on @moltrust/openclaw-plugin sends a reader to
     @moltrust/openclaw.

Prints `openclaw-legacy=retired; ...` or `openclaw-legacy=OPEN ...`, and
UNREADABLE when the registry did not answer with a package document.
"""
import json
import re
import sys
import urllib.request

LEGACY = "@moltrust/openclaw"
SUCCESSOR = "@moltrust/openclaw-plugin"
NAMES_LEGACY = re.compile(re.escape(LEGACY) + r"(?![\w-])")


def notice(version: dict) -> str:
    """The deprecation text of one version, "" if it carries none.

    `npm undeprecate` leaves an empty string behind, which is not a notice.
    """
    text = version.get("deprecated")
    return text if isinstance(text, str) else ""


def findings(legacy: dict, successor: dict) -> list[str]:
    out = []
    for number, version in legacy["versions"].items():
        text = notice(version)
        if not text:
            out.append(f"{LEGACY}@{number} not deprecated")
        elif SUCCESSOR not in text:
            out.append(f"{LEGACY}@{number} notice does not name {SUCCESSOR}")
    latest = successor["dist-tags"]["latest"]
    if notice(successor["versions"][latest]):
        out.append(f"{SUCCESSOR}@{latest} (latest) is deprecated")
    for number, version in successor["versions"].items():
        if NAMES_LEGACY.search(notice(version)):
            out.append(f"{SUCCESSOR}@{number} notice points to {LEGACY}")
    return out


def verdict(legacy: dict, successor: dict) -> str:
    try:
        if not legacy["versions"] or not successor["versions"]:
            return "UNREADABLE: package document without versions"
        found = findings(legacy, successor)
        latest = successor["dist-tags"]["latest"]
    except (KeyError, TypeError, AttributeError) as exc:
        return f"UNREADABLE: package document has another shape ({type(exc).__name__})"
    if found:
        return "openclaw-legacy=OPEN " + "; ".join(found)
    return (f"openclaw-legacy=retired; {len(legacy['versions'])} versions deprecated, "
            f"{SUCCESSOR} latest {latest}")


def fetch(name: str) -> dict:
    req = urllib.request.Request(
        "https://registry.npmjs.org/" + name.replace("/", "%2f"),
        headers={"Accept": "application/vnd.npm.install-v1+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310 - literal https host
        return json.load(resp)


def main() -> int:
    try:
        docs = fetch(LEGACY), fetch(SUCCESSOR)
    except (OSError, ValueError) as exc:
        print(f"UNREADABLE: npm registry ({type(exc).__name__})")
        return 0
    print(verdict(*docs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
