#!/usr/bin/env python3
"""No outgoing call carries the address of a caller (ops FIX-IP-DRITTANBIETER-1223).

RequestLoggerMiddleware sent the full address of every caller from a new network
to api.ipinfo.io, and to ip-api.com when that failed. The privacy notice named
neither. Operator and country come from local files now (app/network_geo.py).

Reads the sources in DIRS; nothing is imported or executed. Findings:
  - an outgoing HTTP call or a message (httpx, requests, urllib, aiohttp, a client
    or session object, app/notify.py) with a caller's address in its arguments.
    An address is what _get_client_ip, request.client.host or a forwarding header
    returns, or a variable or parameter with a name from IP_NAMES, followed through
    assignments within one function. _anonymize_ip clears it;
  - the host name of an IP lookup service in code, in Python, shell or JavaScript.
    Comments and docstrings may name it.

Not seen: an address handed to another function under a name that is not in
IP_NAMES, and an address put into a request body read from the database.

Prints one line per finding and the count last, which is what
scripts/selftest.py reads. Exit 0 when the count is 0, 1 otherwise, 2 when
there is nothing to read.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIRS = ("agent", "agents", "app", "lib", "moltbook", "monitor", "operator", "ops",
        "scripts", "services", "workers")
SELF = Path("scripts") / "check_no_caller_ip_egress.py"  # names the hosts it looks for
SKIP = {"node_modules", "site-packages", "tests", "test", "dist"}

IP_NAMES = {"ip", "raw_ip", "full_ip", "client_ip", "caller_ip", "remote_ip", "peer_ip",
            "user_ip", "visitor_ip", "source_ip", "src_ip", "ip_address", "ip_addr",
            "remote_addr", "client_addr"}
ADDRESS_CALLS = {"_get_client_ip", "get_client_ip", "get_remote_address"}
ADDRESS_HEADERS = {"x-forwarded-for", "x-real-ip", "forwarded", "cf-connecting-ip", "true-client-ip"}
CUTS = {"_anonymize_ip", "anonymize_ip"}

LIBRARIES = {"httpx", "requests", "aiohttp"}
FUNCTIONS = {"urlopen", "Request", "urlretrieve", "send_telegram", "notify"}
VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request", "stream", "send"}
CLIENT = re.compile(r"(?:^|_)(?:client|session|http|cli|sess)$", re.IGNORECASE)

LOOKUP_HOST = re.compile(
    r"(?<![\w-])(?:ipinfo\.io|ip-api\.com|ipapi\.(?:co|com|is)|ipwho\.is|ipwhois\.(?:io|app)|"
    r"ipgeolocation\.io|ipdata\.co|ipstack\.com|ipregistry\.co|freegeoip\.app|geojs\.io|"
    r"geoip\.maxmind\.com|geolite\.info|api\.db-ip\.com|api\.ip2location\.io|ip\.guide|"
    r"api\.abuseipdb\.com|api\.greynoise\.io|proxycheck\.io|ipqualityscore\.com)(?![\w-])",
    re.IGNORECASE)
SCRIPT_SUFFIXES = {".sh", ".js", ".cjs", ".mjs", ".ts"}
FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)


def dotted(node: ast.AST) -> list[str]:
    """['httpx', 'AsyncClient'] for httpx.AsyncClient; [] when it is not a plain name."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return parts[::-1]
    return []


def is_header_read(node: ast.AST) -> bool:
    key = None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        key = node.args[0] if node.args else None
    elif isinstance(node, ast.Subscript):
        key = node.slice
    return (isinstance(key, ast.Constant) and isinstance(key.value, str)
            and key.value.lower() in ADDRESS_HEADERS)


def carries(node: ast.AST, tainted: set[str]) -> bool:
    """Whether the value of this expression can hold a caller's address."""
    if isinstance(node, ast.Call):
        name = (dotted(node.func) or [""])[-1]
        if name in CUTS:
            return False
        if name in ADDRESS_CALLS:
            return True
    if isinstance(node, ast.Name):
        return node.id in tainted
    if isinstance(node, ast.Attribute) and dotted(node)[-2:] == ["client", "host"]:
        return True
    if is_header_read(node):
        return True
    return any(carries(child, tainted) for child in ast.iter_child_nodes(node))


def is_outgoing(call: ast.Call, clients: set[str]) -> bool:
    name = dotted(call.func)
    if name and (name[0] in LIBRARIES or name[-1] in FUNCTIONS):
        return True
    if isinstance(call.func, ast.Attribute) and call.func.attr in VERBS:
        receiver = dotted(call.func.value)
        return bool(receiver) and (receiver[-1] in clients or bool(CLIENT.search(receiver[-1])))
    return False


def own_nodes(scope: ast.AST) -> list[ast.AST]:
    """The nodes of a function, or of the module without its functions."""
    out, todo = [], list(ast.iter_child_nodes(scope))
    while todo:
        node = todo.pop()
        if isinstance(scope, ast.Module) and isinstance(node, FUNC):
            continue
        out.append(node)
        todo += ast.iter_child_nodes(node)
    return out


def bindings(nodes: list[ast.AST]) -> list[tuple[str, ast.AST]]:
    out = []
    for n in nodes:
        pairs = []
        if isinstance(n, ast.Assign):
            pairs = [(t, n.value) for t in n.targets]
        elif isinstance(n, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and n.value is not None:
            pairs = [(n.target, n.value)]
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            pairs = [(i.optional_vars, i.context_expr) for i in n.items if i.optional_vars]
        for target, value in pairs:
            out += [(t.id, value) for t in ast.walk(target) if isinstance(t, ast.Name)]
    return out


def check_scope(scope: ast.AST) -> set[int]:
    nodes = own_nodes(scope)
    bound = bindings(nodes)
    clients = {name for name, value in bound if isinstance(value, ast.Call)
               and (dotted(value.func) or [""])[-1] in {"Client", "AsyncClient", "Session", "ClientSession"}}
    assigned = {name for name, _ in bound}
    params = {a.arg for n in [scope, *nodes] if isinstance(n, FUNC)
              for a in [*n.args.posonlyargs, *n.args.args, *n.args.kwonlyargs]}
    # A name like client_ip counts by itself, unless this function assigns it: then
    # the assigned value decides. A parameter is what the caller hands over.
    tainted = {n for n in IP_NAMES if n in params or n not in assigned}
    while True:
        more = {name for name, value in bound if name not in tainted and carries(value, tainted)}
        if not more:
            break
        tainted |= more
    return {n.lineno for n in nodes if isinstance(n, ast.Call) and is_outgoing(n, clients)
            and any(carries(a, tainted) for a in [*n.args, *(k.value for k in n.keywords)])}


def docstrings(tree: ast.AST) -> set[int]:
    return {id(n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}


def findings_in(source: str, rel: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [f"{rel}: not parseable ({e.msg}, line {e.lineno})"]
    lines = set()
    for scope in [tree, *(n for n in ast.walk(tree) if isinstance(n, FUNC))]:
        lines |= check_scope(scope)
    out = [f"{rel}:{line}: outgoing call with a caller's address" for line in sorted(lines)]
    prose = docstrings(tree)
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in prose:
            hit = LOOKUP_HOST.search(n.value)
            if hit:
                out.append(f"{rel}:{n.lineno}: IP lookup service {hit.group(0)}")
    return out


def findings_in_script(source: str, rel: str) -> list[str]:
    out = []
    for number, line in enumerate(source.splitlines(), 1):
        hit = LOOKUP_HOST.search(line)
        if hit and not line.lstrip().startswith(("#", "//", "*", "/*")):
            out.append(f"{rel}:{number}: IP lookup service {hit.group(0)}")
    return out


def findings(root: Path = ROOT) -> list[str]:
    out = []
    for d in DIRS:
        for path in sorted((root / d).rglob("*")):
            rel = path.relative_to(root)
            if rel == SELF or SKIP & set(rel.parts) or not path.is_file():
                continue
            if path.suffix == ".py":
                out += findings_in(path.read_text(encoding="utf-8"), str(rel))
            elif path.suffix in SCRIPT_SUFFIXES:
                out += findings_in_script(path.read_text(encoding="utf-8", errors="replace"), str(rel))
    return out


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else ROOT
    if not (root / "app" / "main.py").is_file():
        # Nothing read is not nothing found.
        print(f"  {root / 'app' / 'main.py'} missing, wrong checkout")
        return 2
    found = findings(root)
    for line in found:
        print(f"  {line}")
    if not found:
        print("  no outgoing call carries a caller's address, no lookup service in the code")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
