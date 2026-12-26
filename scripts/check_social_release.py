#!/usr/bin/env python3
"""Does every function that can publish to a social channel ask for the release?

    python3 scripts/check_social_release.py          # list and verdict
    python3 scripts/check_social_release.py --list   # one line per writer

Ops SOCIAL-FREIGABE-1226 (Lars 26.12.2026): nothing goes to X, Bluesky,
LinkedIn, Moltbook, dev.to or GitHub Discussions without his release of that
text. app/social_release.py holds the rule; this script reads the source (AST,
nothing is imported or run) and finds the functions that send a request to a
publishing endpoint. Each has to call `social_release.refusal` before that
request. Endpoints we do not use today (Reddit, Farcaster, Discord webhooks,
Mastodon) are on the list too, so a new writer is found on its first day.
A release may be opened only where Lars's decision arrives (RELEASERS); a call
of `social_release.released` anywhere else counts as a finding as well. So does a
button handler that opens one without its check first (BUTTONS): until
26.12.2026 the button under an old version of a LinkedIn draft posted the new one.

The last line is what the invariant c-social-post-needs-release reads:
`social writers <n>, without release <m>`. Exit 0 when m is 0, 1 on a finding,
2 when a writer we know (KNOWN) is not found any more: then the search is
broken or the writer moved, and a zero would prove nothing.
"""
from __future__ import annotations

import argparse
import ast
import os
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", "dist", "build",
             "tests", "sdk", "packages", "examples"}

# A request whose resolved URL matches one of these publishes something.
PUBLISHES = {
    "x": re.compile(r"/2/tweets$"),
    "bluesky": re.compile(r"com\.atproto\.repo\.createRecord"),
    "linkedin": re.compile(r"linkedin\.com/(v2/ugcPosts|rest/posts|v2/shares)"),
    # Every Moltbook write but the answer to its arithmetic question. A helper
    # that takes the path as an argument resolves to the bare base URL.
    "moltbook": re.compile(r"moltbook\.com/api/v1(?!/verify)"),
    "devto": re.compile(r"dev\.to/api/articles"),
    "reddit": re.compile(r"reddit\.com/api/(submit|comment)"),
    "farcaster": re.compile(r"(neynar|warpcast|farcaster)\S*/cast"),
    "discord": re.compile(r"discord(app)?\.com/api/(webhooks|channels)"),
    "mastodon": re.compile(r"/api/v1/statuses"),
}
# Only files that name one of these are parsed: the whole repository takes 15 s,
# these take one.
HINT = re.compile(r"twitter\.com|api\.x\.com|createRecord|linkedin\.com|moltbook\.com|dev\.to|"
                  r"createDiscussion|addDiscussionComment|reddit\.com|neynar|warpcast|farcaster|"
                  r"discord|/api/v1/statuses|create_tweet|released\(")
WRITE_METHODS ={"post", "put", "patch", "request"}

# The writers of 26.12.2026. One that disappears is moved here by hand.
KNOWN = {
    "agents/x_post.py:post", "agents/herald_v3.py:post_tweet",
    "agents/herald_v3.py:post_to_devto", "agents/herald_v3.py:post_to_github_discussions",
    "agents/herald.py:run", "agents/x_thread_followup.py:main",
    "agents/x_wallet_binding.py:main", "scripts/x_longpost_probe.py:main",
    "agents/syndicate.py:bluesky_mirror", "scripts/post_video.py:bsky_create_video_post",
    "scripts/post_video.py:bsky_create_link_reply", "agents/linkedin_post.py:post_share",
    "agents/ambassador.py:moltbook_post", "agents/moltguard.py:moltbook_post_req",
    "agents/moltbook_poster.py:create_post", "agents/auditor.py:moltbook_post",
    "agents/trustscout.py:create_post", "lib/moltbook_duo.py:run_duo",
    "moltbook/heartbeat.py:moltbook_post", "scripts/devto_publish.sh",
}


def _text(node: ast.AST | None, names: dict[str, str]) -> str:
    """The string an expression stands for, as far as the source says."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return names.get(node.id, "")
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(v.value if isinstance(v, ast.FormattedValue) else v, names)
                       for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left, names) + _text(node.right, names)
    return ""


def _assigned(body: ast.AST, names: dict[str, str]) -> dict[str, str]:
    """`names` plus every string assigned to a plain name inside `body`."""
    out = dict(names)
    for n in ast.walk(body):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            value = _text(n.value, out)
            if value:
                out[n.targets[0].id] = value
    return out


def _publishing_line(fn: ast.AST, names: dict[str, str]) -> tuple[str, int] | None:
    """(channel, line) of the first publishing request in the function."""
    found = []
    for call in ast.walk(fn):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
            continue
        if call.func.attr == "create_tweet":
            found.append((call.lineno, "x"))
            continue
        if call.func.attr not in WRITE_METHODS:
            continue
        urls = [_text(a, names) for a in call.args[:2]]
        urls += [_text(k.value, names) for k in call.keywords if k.arg == "url"]
        for url in urls:
            if "api.github.com/graphql" in url:
                query = "".join(_text(v, names) for k in call.keywords if k.arg == "json"
                                and isinstance(k.value, ast.Dict) for v in k.value.values)
                if re.search(r"createDiscussion|addDiscussionComment", query):
                    found.append((call.lineno, "github_discussions"))
            for channel, pattern in PUBLISHES.items():
                if pattern.search(url):
                    found.append((call.lineno, channel))
    if not found:
        return None
    line, channel = min(found)
    return channel, line


def _asks_before(fn: ast.AST, line: int) -> bool:
    return any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
               and c.func.attr == "refusal" and isinstance(c.func.value, ast.Name)
               and c.func.value.id == "social_release" and c.lineno < line
               for c in ast.walk(fn))


def python_writers(path: pathlib.Path, rel: str) -> list[tuple[str, str, bool]]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    module = ast.Module(body=[n for n in tree.body if isinstance(n, ast.Assign)], type_ignores=[])
    names = _assigned(module, {})
    out = []
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    inner = {id(m) for f in functions for m in ast.walk(f)
             if m is not f and isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for fn in functions:
        if id(fn) in inner:
            continue   # counted with the function around it
        hit = _publishing_line(fn, _assigned(fn, names))
        if hit:
            out.append((f"{rel}:{fn.name}", hit[0], _asks_before(fn, hit[1])))
    loose = ast.Module(body=[n for n in tree.body if not isinstance(
        n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))], type_ignores=[])
    hit = _publishing_line(loose, names)
    if hit:
        out.append((f"{rel}:<module>", hit[0], False))
    return out


# Where a decision by Lars arrives. Only these may open a release; anywhere else
# `social_release.released(...)` would be a program releasing its own text.
RELEASERS = {"app/social_drafts.py", "agents/reply_radar.py", "agents/moltbook_drafts.py"}


# The handlers of a button, and what each has to ask before it opens a release. A
# draft that can be rewritten needs button_refusal (who pressed it, and is it the
# version above the button); the X reply needs from_lars. A handler that is not
# listed here is a finding until it is.
BUTTONS = {
    "agents/reply_radar.py:handle_linkedin": "button_refusal",
    "agents/reply_radar.py:handle_decision": "from_lars",
    "agents/moltbook_drafts.py:handle": "button_refusal",
}


def unchecked_buttons(path: pathlib.Path, rel: str) -> list[tuple[str, str, bool]]:
    """Handlers that open a release without the check named in BUTTONS."""
    if rel not in RELEASERS or rel == "app/social_drafts.py":
        return []   # social_drafts answers to why_not(), not to a button
    out = []
    for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8", errors="replace"))):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call)
                 and isinstance(c.func, ast.Attribute)]
        opens = [c.lineno for c in calls if c.func.attr == "released"]
        if not opens:
            continue
        need = BUTTONS.get(f"{rel}:{fn.name}")
        if not any(c.func.attr == need and c.lineno < min(opens) for c in calls):
            out.append((f"{rel}:{fn.name}", "button unchecked", False))
    return out


def self_released(path: pathlib.Path, rel: str) -> list[tuple[str, str, bool]]:
    """Calls of `released` outside the files that handle Lars's decision."""
    if rel in RELEASERS:
        return []
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    return [(f"{rel}:{c.lineno}", "opens a release", False) for c in ast.walk(tree)
            if isinstance(c, ast.Call)
            and getattr(c.func, "attr", getattr(c.func, "id", "")) == "released"]


SHELL_HOSTS = re.compile(r"dev\.to/api|api\.(twitter|x)\.com/2/tweets|moltbook\.com/api|"
                         r"createRecord|ugcPosts")


def writers(root: pathlib.Path = REPO) -> list[tuple[str, str, bool]]:
    out = []
    files = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        files += [pathlib.Path(folder, n) for n in names if n.endswith((".py", ".sh"))]
    for path in sorted(files):
        rel = path.relative_to(root)
        if path.suffix == ".py":
            if not HINT.search(path.read_text(encoding="utf-8", errors="replace")):
                continue
            out += (python_writers(path, str(rel)) + self_released(path, str(rel))
                    + unchecked_buttons(path, str(rel)))
        elif path.suffix == ".sh":
            text = path.read_text(encoding="utf-8", errors="replace")
            code = "\n".join(line for line in text.splitlines()
                             if not line.lstrip().startswith("#"))
            m = SHELL_HOSTS.search(code)
            sends = re.search(r"\bcurl\b[^\n]*(\\\n[^\n]*)*(--data|--request|-X\s*(POST|PUT)|-d\s)", code)
            if m and sends:
                asked = code.find("social_release_missing")
                out.append((str(rel), "shell", 0 <= asked < sends.start()))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--root", type=pathlib.Path, default=REPO)
    a = ap.parse_args(argv)
    rows = writers(a.root)
    bad = [r for r in rows if not r[2]]
    for name, channel, ok in (rows if a.list else bad):
        print(f"{'ok     ' if ok else 'MISSING'} {channel:<18} {name}")
    lost = sorted(KNOWN - {r[0] for r in rows}) if a.root == REPO else []
    if lost:
        print("UNREADABLE: known writers not found: " + ", ".join(lost))
        return 2
    print(f"social writers {len(rows)}, without release {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
