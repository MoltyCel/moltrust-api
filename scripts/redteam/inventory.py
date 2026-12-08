#!/usr/bin/env python3
"""Route inventory for the standing red-team path (ops REDTEAM-1, criterion 1).

Lists every route of the running application that can hand something to the
outside world that someone else relies on:

  verdict    a positive judgement: valid, allowed, verified, a score, a decision
  payment    money or credit moves: settlement, payout, credit transfer, Stripe
  signature  the registry or the API signs something: a credential, a receipt,
             an agent card, a verdict
  onchain    a transaction is built, signed or sent

For each route: method, path, handler, file:line, whether it is public, and
which authentication the handler applies.

How the categories are found
----------------------------
Routes come from the imported application (``app.main.app.routes``), so a
route mounted through a router prefix or ``add_api_route`` is listed with the
path a caller uses. Categories come from a static call graph over app/: a
route is in a category when its handler reaches a sink function of that
category through calls to functions defined in app/, up to MAX_DEPTH hops.
The graph resolves calls by name, not by object, so it over-approximates: a
call to ``x.sign()`` counts as a call to every ``sign`` in app/. A false entry
costs one look; a missing one is the defect class this inventory exists for.

``verdict`` is the exception: it is read from the handler itself (dict keys
and the path), because "the answer says yes" is a property of the answer.

The output is deterministic, so CI can regenerate it and compare
(``--check``). A route that starts reaching a sink shows up as a diff.

Usage:
  python scripts/redteam/inventory.py            # write docs/claims/routes.json
  python scripts/redteam/inventory.py --check    # exit 1 if the file is stale
  python scripts/redteam/inventory.py --all      # print every route, in scope or not
"""
from __future__ import annotations

import argparse
import ast
import inspect
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "claims" / "routes.json"
SCAN_DIRS = ("app",)
MAX_DEPTH = 4

# --- sinks ------------------------------------------------------------------
SIGNATURE_SINK = re.compile(
    r"^_?(sign|sign_(verdict|receipt|payload|event|digest|agent_card|vc|credential|jws|bytes|message)"
    r"|issue_vc|issue_credential|issue_and_store_vc|issue_endorsement|issue_track_record"
    r"|issue_music_credential|issue_fantasy_lineup_credential|issue_receipt"
    r"|sign_with_registry_key|registry_sign)$"
)
ONCHAIN_SINK = re.compile(
    r"^(send_raw_transaction|send_transaction|sign_transaction|build_transaction|transact|send_anchor)$"
)
PAYMENT_SINK = re.compile(
    r"^_?(settle|settle_[a-z_]+|payout|payout_[a-z_]+|refund|refund_[a-z_]+|transfer_credits"
    r"|grant_credits|deduct_credits|add_credits|credit_account)$"
)
# A function whose body writes a ledger or calls Stripe to move money counts as
# a payment sink itself, whatever its name. Reading x402 or USDC figures for a
# dashboard does not; writing a balance does.
PAYMENT_TEXT = re.compile(
    r"(INSERT\s+INTO|UPDATE)\s+(credit_balances|credit_transactions|payment_events"
    r"|billing_payments|billing_subscriptions|pool_spend|payouts)\b"
    r"|stripe\.[A-Za-z_.]+\.(create|modify|confirm|capture)\(")

# --- verdict ----------------------------------------------------------------
VERDICT_KEYS = {
    "valid", "is_valid", "verified", "allowed", "allow", "authorized", "decision",
    "verdict", "passed", "pass", "eligible", "trusted", "score", "trust_score",
    "chain_valid", "signature_valid", "proof_valid", "result",
}
# Routes whose verdict-looking keys are something else, each with the reason.
# Only for the verdict category: a sink found on such a route still counts.
NOT_A_VERDICT = {
    "/api/search": "score is the relevance of a site-search hit over the static pages, "
                   "not a decision about an agent, a credential or a payment",
}
VERDICT_PATH = re.compile(
    r"/(verify|verification|gate|check|evaluate|validate|score|trust|reputation|enforce)(\b|/|-|_|$)"
)

# --- authentication -----------------------------------------------------------
AUTH_CALL = re.compile(
    r"^(verify_api_key\w*|_?require_(?!hybrid_available$|safe_integers$)\w+|verify_admin"
    r"|is_admin|_get_admin_session|_admin_session|compare_digest|_verify_admin\w*|check_admin\w*"
    r"|_admin_guard|admin_required|verify_totp\w*|_check_api_key|_require_key"
    r"|require_bound_key|require_did_owner_or_admin|_require_did_owner_or_admin"
    r"|verify_basescan_signature|verify_stripe_signature|construct_event"
    r"|verify_http_signature\w*|verify_rfc9421\w*)$"
)
AUTH_HEADER_PARAMS = {"x_api_key", "authorization", "x_admin_key", "stripe_signature",
                      "x_signature", "signature", "x_basescan_signature"}


def _placeholder_env() -> None:
    """The variables app.main requires at import, as stand-ins (cf. tests/conftest.py)."""
    import bcrypt
    defaults = {
        "MOLTRUST_API_KEYS": "mt_ci_placeholder_key_does_not_authenticate",
        "NONCE_SECRET": "inventory-placeholder",
        "MOLTSTACK_DB_PW": "inventory-placeholder",
        "STRIPE_WEBHOOK_SECRET": "whsec_inventory_placeholder",
        "BASESCAN_WEBHOOK_SECRET": "inventory-placeholder",
        "SMTP_PASS": "inventory-placeholder",
        "MOLTRUST_REGISTRY_PRIVATE_KEY": os.urandom(32).hex(),
        "MOLTRUST_ADMIN_USERS": "inv:admin:" + bcrypt.hashpw(
            os.urandom(8).hex().encode(), bcrypt.gensalt(rounds=4)).decode(),
        "MOLTRUST_SECRETS_FILE": os.devnull,
        "MOLTRUST_NOTIFY": "off",
        "DB_NAME": "moltstack_sandbox",
    }
    for k, v in defaults.items():
        os.environ.setdefault(k, v)


def _flatten(routes, prefix="", deps=()):
    """Every APIRoute with the path a caller uses.

    Since FastAPI 0.16x ``include_router`` stores an ``_IncludedRouter`` in
    ``app.routes`` instead of copying the routes, so ``app.routes`` alone
    misses billing, MolCheck, reseller, CAEP and the canary. Walked here with
    the include prefix and include-level dependencies.
    """
    from fastapi.routing import APIRoute
    for r in routes:
        if isinstance(r, APIRoute):
            yield r, prefix + r.path, tuple(deps)
        elif hasattr(r, "original_router") and hasattr(r, "include_context"):
            ctx = r.include_context
            extra = [getattr(d.dependency, "__name__", "?") for d in ctx.dependencies]
            yield from _flatten(r.original_router.routes, prefix + (ctx.prefix or ""),
                                list(deps) + extra)


def load_routes():
    _placeholder_env()
    sys.path.insert(0, str(ROOT))
    from app.main import app  # noqa: E402
    return list(_flatten(app.routes))


# --- static call graph ----------------------------------------------------------
def _called_name(node: ast.Call) -> str | None:
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


class Graph:
    def __init__(self) -> None:
        self.calls: dict[str, set[str]] = {}
        self.payment_text: set[str] = set()

    def add_tree(self, tree: ast.AST, source: str = "") -> None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                seg = ast.get_source_segment(source, node) or ""
                if PAYMENT_TEXT.search(seg):
                    self.payment_text.add(node.name)
                names = self.calls.setdefault(node.name, set())
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call):
                        n = _called_name(sub)
                        if n:
                            names.add(n)

    def reach(self, start_calls: set[str], sink) -> list[str] | None:
        """Shortest call chain from a handler's direct calls to a sink, or None."""
        frontier = [(n, [n]) for n in sorted(start_calls)]
        seen: set[str] = set()
        for _ in range(MAX_DEPTH + 1):
            nxt = []
            for name, chain in frontier:
                if sink(name):
                    return chain
                if name in seen or name not in self.calls:
                    continue
                seen.add(name)
                nxt.extend((c, chain + [c]) for c in sorted(self.calls[name]))
            frontier = nxt
        return None


def build_graph() -> Graph:
    g = Graph()
    for d in SCAN_DIRS:
        for p in sorted((ROOT / d).rglob("*.py")):
            if "test_harness" in p.parts:
                continue
            try:
                text = p.read_text(encoding="utf-8")
                g.add_tree(ast.parse(text), text)
            except SyntaxError:
                continue
    return g


# --- per-route analysis -----------------------------------------------------------
def _dependency_names(dependant) -> list[str]:
    out = []
    for d in dependant.dependencies:
        call = d.call
        name = getattr(call, "__name__", type(call).__name__)
        out.append(name)
        out.extend(_dependency_names(d))
    return out


def _func_node(fn):
    src = inspect.getsource(fn)
    lines = src.splitlines()
    indent = len(lines[0]) - len(lines[0].lstrip())
    src = "\n".join(l[indent:] if len(l) >= indent else l for l in lines)
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node, src
    return None, src


def analyse(route, graph: Graph, path: str | None = None, include_deps=()) -> dict:
    fn = inspect.unwrap(route.endpoint)
    path_file = Path(inspect.getsourcefile(fn)).resolve()
    try:
        rel = str(path_file.relative_to(ROOT))
    except ValueError:
        rel = str(path_file)
    line = inspect.getsourcelines(fn)[1]
    node, src = _func_node(fn)

    direct_calls: set[str] = set()
    dict_keys: set[str] = set()
    if node is not None:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                n = _called_name(sub)
                if n:
                    direct_calls.add(n)
            elif isinstance(sub, ast.Dict):
                for k in sub.keys:
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        dict_keys.add(k.value)

    deps = _dependency_names(route.dependant) + list(include_deps)
    path = path or route.path
    header_params = sorted(
        p.name for p in route.dependant.header_params if p.name in AUTH_HEADER_PARAMS)
    auth = sorted({d for d in deps if AUTH_CALL.match(d)}
                  | {f"call:{c}" for c in direct_calls if AUTH_CALL.match(c)}
                  | {f"header:{h}" for h in header_params})

    categories: dict[str, list[str]] = {}
    sinks = {
        "signature": SIGNATURE_SINK.match,
        "onchain": ONCHAIN_SINK.match,
        "payment": lambda n: bool(PAYMENT_SINK.match(n)) or n in graph.payment_text,
    }
    for cat, sink in sinks.items():
        chain = graph.reach(direct_calls | set(deps), sink)
        if chain:
            categories[cat] = chain
    m = PAYMENT_TEXT.search(src)
    if "payment" not in categories and m:
        categories["payment"] = ["text:" + " ".join(m.group(0).split())]
    vkeys = sorted(dict_keys & VERDICT_KEYS)
    if path in NOT_A_VERDICT:
        pass
    elif vkeys:
        categories["verdict"] = ["keys:" + ",".join(vkeys)]
    elif VERDICT_PATH.search(path):
        categories["verdict"] = ["path"]

    return {
        "methods": sorted(route.methods - {"HEAD"}),
        "path": path,
        "handler": fn.__name__,
        "location": f"{rel}:{line}",
        "public": not auth,
        "auth": auth,
        "categories": dict(sorted(categories.items())),
    }


def inventory(include_all: bool = False) -> list[dict]:
    graph = build_graph()
    rows = []
    for r, path, include_deps in load_routes():
        if "/test-harness" in path:
            continue
        try:
            inspect.getsourcefile(inspect.unwrap(r.endpoint))
            if not str(Path(inspect.getsourcefile(inspect.unwrap(r.endpoint))).resolve()).startswith(str(ROOT)):
                continue  # library routes (the a2a SDK dispatcher) are not ours to inventory
        except TypeError:
            continue
        row = analyse(r, graph, path, include_deps)
        if include_all or row["categories"]:
            rows.append(row)
    rows.sort(key=lambda x: (x["path"], x["methods"]))
    return rows


def render(rows: list[dict]) -> str:
    return json.dumps({
        "generated_by": "scripts/redteam/inventory.py",
        "scope": "routes whose handler reaches a verdict, payment, signature or onchain sink",
        "count": len(rows),
        "routes": rows,
    }, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    rows = inventory(include_all=args.all)
    text = render(rows)
    if args.all:
        sys.stdout.write(text)
        return 0
    if args.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        # Line numbers move with every edit above a handler; compare without them.
        strip = lambda t: re.sub(r'("location": "[^"]+):\d+"', r'\1"', t)
        if strip(current) != strip(text):
            sys.stderr.write(
                "docs/claims/routes.json is stale. Run scripts/redteam/inventory.py "
                "and commit the result.\n")
            return 1
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"{len(rows)} routes written to {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
