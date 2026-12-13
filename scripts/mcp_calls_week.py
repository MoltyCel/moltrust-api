#!/usr/bin/env python3
"""MCP tool calls per client and tool, apart from initialize, ping and tools/list.

Ops ADOPT-7-MEASURE (13.12.2026). Reads logs/mcp_calls.log and its rotated
copies (written by services/mcp_call_log.py, one line per JSON-RPC message, no
arguments) for the last N days and answers the question the nginx count could
not: how many of the requests at /mcp were tool calls, by whom, and to which
tool.

Callers are classed by the deployed rule, app.usage.TRAFFIC_CLASS_SQL, evaluated
here in Python over the same fields (network /24, User-Agent, endpoint /mcp),
and grouped as in the ADOPT-DATA README (ops/analysen/adopt-2026-12 in
moltrust-security): scanner (scanner, bulk), agent-crawler (crawler), monitor,
self, and integration-candidate for the rest. Monitors and self are shown on
their own line and are not in the tool-call figure. The bulk rule counts per /24
and day, because the file holds no full address; a network with several callers
reaches the threshold sooner than in the live rollup, which counts per address.

A tool call counts as a use when the answer was 2xx. Other answers are listed
apart.

    python scripts/mcp_calls_week.py --days 7          # text
    python scripts/mcp_calls_week.py --days 7 --json   # for supervision_report

Exit 2 when the log cannot be read: no number rather than a wrong one.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import glob
import gzip
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.usage import BULK_REQUESTS_PER_DAY, TRAFFIC_CLASS_SQL  # noqa: E402

LOG = os.environ.get("MCP_CALL_LOG", "/home/moltstack/moltstack/logs/mcp_calls.log")
HANDSHAKE = ("initialize", "notifications/initialized", "ping", "tools/list")
GROUP = {"scanner": "scanner", "bulk": "scanner", "crawler": "agent-crawler",
         "monitor": "monitor", "self": "self"}


# ---- the deployed traffic-class rule, evaluated in Python ------------------
def _like(pat: str):
    return re.compile("^" + "".join(".*" if c == "%" else "." if c == "_" else re.escape(c)
                                    for c in pat) + "$", re.S)


def _net(ip: str) -> str:
    return ip.rsplit(".", 1)[0] + ".0/24" if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip) else ip


_TERM = re.compile(r"r\.(\w+)\s*(~\*|~|LIKE|=)\s*'((?:[^']|'')*)'|r\.(\w+)\s+IS NULL"
                   r"|ipday\.requests_that_day\s*>\s*(\S+)")


def rules(sql: str = TRAFFIC_CLASS_SQL) -> list:
    sql = sql.replace("__BULK_THRESHOLD__", str(int(BULK_REQUESTS_PER_DAY)))
    out = []
    for when, label in re.findall(r"WHEN(.*?)THEN\s+'(\w[\w-]*)'", sql, re.S):
        terms = []
        for field, op, pat, nullfield, bulk in _TERM.findall(when):
            pat = pat.replace("''", "'")
            if bulk:
                terms.append(("bulk", int(bulk), None))
            elif nullfield:
                terms.append(("null", nullfield, None))
            elif op == "~*":
                terms.append(("re", field, re.compile(pat, re.I)))
            elif op == "~":
                terms.append(("re", field, re.compile(pat)))
            elif op == "LIKE":
                terms.append(("re", field, _like(pat)))
            else:
                terms.append(("eq", field, _net(pat) if field == "ip" else pat))
        out.append((label, terms))
    return out


RULES = rules()


def classify(net: str | None, ua: str | None, bulk_count: int, endpoint: str = "/mcp") -> str:
    vals = {"ip": net or "", "user_agent": ua, "endpoint": endpoint}
    for label, terms in RULES:
        for kind, a, b in terms:
            if kind == "bulk" and bulk_count > a:
                return label
            if kind == "null" and vals.get(a) in (None, ""):
                return label
            if kind == "re" and vals.get(a) is not None and b.search(vals[a]):
                return label
            if kind == "eq" and vals.get(a) == b:
                return label
            if kind == "eq" and a == "user_agent" and b == "" and vals.get(a) in (None, ""):
                return label
    return "unknown"


def group(cls: str) -> str:
    return GROUP.get(cls, "integration-candidate")


# ---- reading ---------------------------------------------------------------
def files(path: str = None) -> list[str]:
    path = path or LOG
    return sorted(glob.glob(path + "-*")) + ([path] if os.path.exists(path) else [])


def read(days: int, path: str = None, now=None) -> list[dict]:
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cut = (now - datetime.timedelta(days=days)).isoformat(timespec="seconds")
    found = files(path)
    if not found:
        raise FileNotFoundError(path or LOG)
    rows = []
    for f in found:
        opener = gzip.open if f.endswith(".gz") else open
        with opener(f, "rt", encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and (r.get("ts") or "") >= cut:
                    rows.append(r)
    return rows


def summarise(rows: list[dict]) -> dict:
    per_net_day = collections.Counter((r.get("net"), (r.get("ts") or "")[:10]) for r in rows)
    by_group = collections.Counter()
    methods = collections.Counter()
    calls = collections.Counter()          # (client, tool) -> n, 2xx, counted groups
    calls_failed = collections.Counter()   # tool -> n, not 2xx
    monitors = collections.Counter()       # (group, ua, method) -> n
    first = last = None
    for r in rows:
        ts = r.get("ts") or ""
        first = ts if first is None or ts < first else first
        last = ts if last is None or ts > last else last
        g = group(classify(r.get("net"), r.get("ua"), per_net_day[(r.get("net"), ts[:10])]))
        by_group[g] += 1
        method = r.get("method") or "<none>"
        if g in ("monitor", "self"):
            monitors[(g, r.get("ua") or "", method)] += 1
            continue
        methods[(g, method if method in HANDSHAKE or method == "tools/call" else "other")] += 1
        if method == "tools/call":
            st = r.get("status")
            if isinstance(st, int) and 200 <= st < 300:
                calls[(g, r.get("ua") or "", r.get("tool") or "<missing>")] += 1
            else:
                calls_failed[r.get("tool") or "<missing>"] += 1
    tool_calls = sum(calls.values())
    handshake = sum(n for (g, m), n in methods.items() if m in HANDSHAKE)
    return {
        "lines": len(rows), "first": first, "last": last,
        "groups": dict(by_group),
        "tool_calls": tool_calls,
        "tool_calls_by_group": dict(_sum_by(calls, 0)),
        "tool_calls_not_2xx": sum(calls_failed.values()),
        "handshake": handshake,
        "methods": [{"group": g, "method": m, "n": n} for (g, m), n in methods.most_common()],
        "clients": len({(g, ua) for (g, ua, _t) in calls}),
        "top": [{"group": g, "client": ua, "tool": t, "n": n}
                for (g, ua, t), n in calls.most_common(15)],
        "tools": [{"tool": t, "n": n} for t, n in _sum_by(calls, 2).most_common(15)],
        "monitors": [{"group": g, "client": ua, "method": m, "n": n}
                     for (g, ua, m), n in monitors.most_common(10)],
        "monitor_lines": sum(monitors.values()),
    }


def _sum_by(counter: collections.Counter, idx: int) -> collections.Counter:
    out = collections.Counter()
    for k, n in counter.items():
        out[k[idx]] += n
    return out


def collect(days: int = 7, path: str = None) -> dict:
    try:
        rows = read(days, path)
    except (OSError, ValueError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"[:160]}
    out = summarise(rows)
    out["days"] = days
    return out


def format_text(k: dict) -> str:
    if k.get("error"):
        return f"MCP calls: not measured - {k['error']}"
    L = [f"MCP calls, {k['days']} days, {k['lines']} JSON-RPC messages "
         f"({k['first']} .. {k['last']})",
         f"tools/call (2xx, without monitor and self): {k['tool_calls']} from "
         f"{k['clients']} clients; not 2xx: {k['tool_calls_not_2xx']}",
         f"initialize/ping/tools/list: {k['handshake']}",
         f"monitor/self lines: {k['monitor_lines']}",
         "groups: " + ", ".join(f"{g} {n}" for g, n in sorted(k["groups"].items()))]
    for t in k["top"]:
        L.append(f"  {t['n']:>6}  {t['group']:<22} {t['tool']:<28} {t['client']}")
    for m in k["monitors"]:
        L.append(f"  monitor {m['n']:>6}  {m['group']:<8} {m['method']:<14} {m['client']}")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--log", default=None)
    a = ap.parse_args(argv)
    k = collect(a.days, a.log)
    print(json.dumps(k, sort_keys=True) if a.json else format_text(k))
    return 2 if k.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
