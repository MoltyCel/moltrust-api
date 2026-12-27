#!/usr/bin/env python3
"""The text of an unexpected error reaches the log, not an answer.

A database error names tables and columns, a web3 or requests error carries the
URL it called. Seven routes answered 500 with `detail=str(e)`, and more
places put the same text into a result field that a route returns
(ops FIX-ASVS-13). This check reads app/ (AST, nothing is imported or executed)
and follows the caught error in every `except ... as e` and every function
registered with `@app.exception_handler`. The error may

- go to a logger, print, app/error_log.py or app/internal_error.py,
- be asked for its class (`type(e)`, `isinstance`) or a short code (CODES),
- be compared (`"unique" in str(e)`), be the cause of a raise, be raised again.

Any other use is a finding, unless every caught class is one this repo defines:
that text was written for the caller. Even then it is a finding inside an
answer with a 5xx status, where the text is about us. A builtin class such as
ValueError is not ours; the places where its text was reviewed are in REVIEWED,
and an entry there that matches nothing any more is a finding too.

`traceback.format_exc()` and `sys.exc_info()` outside a logger call count as well.

Prints one line per finding and the count last, which is what
scripts/selftest.py reads. Exit 0 when the count is 0, 1 otherwise.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

LOGGER_NAMES = {"logger", "log", "logging", "_log", "_logger", "LOG"}
# app/error_log.py and app/internal_error.py, under the names they are imported by.
SINKS = {"print", "log_internal", "reference", "internal_error",
         "_log_internal", "_reference", "_internal_error",
         # Location and type of a validation error; FastAPI's own 422 body.
         "_validation_reason", "request_validation_exception_handler"}
CODES = {"code", "status_code", "sqlstate", "errno", "__class__"}

# (file, function, caught class) -> why its text may leave the handler.
REVIEWED = {
    # Refusals this repo words itself, raised as a builtin class. Some of these
    # blocks talk to the database; no asyncpg error is a ValueError
    # (tests/test_check_internal_error_text.py holds that).
    ("app/main.py", "create_interaction_proof_endpoint", "ValueError"): "app/swarm/interaction_proof.py",
    ("app/main.py", "endorse_skill_endpoint", "ValueError"): "app/swarm/endorsement.py, jcs on the caller's fields",
    ("app/main.py", "credits_transfer", "ValueError"): "app/credits.py: insufficient credits",
    ("app/reseller_admin.py", "admin_create_reseller", "ValueError"): "app/reseller.py",
    ("app/reseller_admin.py", "_change_status", "ValueError"): "app/reseller.py",
    ("app/main.py", "github_auth_callback", "PermissionError"): "app/oauth_flow.py",
    ("app/main.py", "linkedin_oauth_callback", "PermissionError"): "app/oauth_flow.py",
    ("app/main.py", "rotate_key", "ValueError"): "app/key_rotation.py on the key the caller sent",
    ("app/main.py", "aae_evaluate", "ValueError"): "app/safe_integers.py",
    ("app/main.py", "enforce_check_endpoint", "ValueError"): "app/enforcement/envelope_proof.py envelope_request",
    ("app/main.py", "ipr_submit", "ValueError"): "app/provenance/ipr.py validate_ipr_input",
    ("app/main.py", "compliance_incident", "ValueError"): "app/compliance.py parse_awareness_date",
    ("app/main.py", "aae_submit", "NotImplementedError"): "app/enforcement: what is not supported yet",
    ("app/leak_canary.py", "canary_enforce_hook", "ValueError"): "apply_holds",
    ("app/usdc.py", "verify_usdc_transfer", "ValueError"): "canonical_tx_hash",
    ("app/enforcement/receipt.py", "parse_request", "ValueError"): "envelope_request",
    ("app/enforcement/evaluator.py", "_eval_revocation_check", "ValueError | TypeError"):
        "_expand_revocation_template",
    ("app/enforcement/envelope_proof.py", "_one", "AcceptanceError | NotImplementedError"): "acceptance gate",
    ("app/enforcement/envelope_proof.py", "_verify", "DelegationChainError | NotImplementedError"):
        "delegation chain",
    # Parsers of the standard library, jcs or cryptography over bytes the caller sent.
    ("app/enforcement/envelope_proof.py", "_one", "ValueError | RecursionError"): "header of the caller's JWS",
    ("app/enforcement/json_intake.py", "parse", "ValueError"): "JSONDecodeError.msg, a fixed phrase",
    ("app/crypto/hybrid.py", "verify_proof", "ValueError"): "canonical form of the caller's credential",
    ("app/crypto/data_integrity.py", "problem", "ValueError"): "proofValue and canonical form of the caller's credential",
    ("app/foreign_proof/x401.py", "check_sd_jwt", "ProofError | ValueError"): "x5c of the caller's token",
    ("app/main.py", "ads_demo_endpoint", "ValidationError"): "pydantic, without input and context",
    ("app/main.py", "validation_error_handler", "RequestValidationError"): "FastAPI's own 422 body, NaN made readable",
    # No answer of the API.
    ("app/track_record.py", "_rpc", "Exception"): "kept for the retry, then logged",
    ("app/subscriptions.py", "report_overage", "stripe.InvalidRequestError"): "asked which error it is",
    ("app/kohorten.py", "budget_block", "Exception"): "report block of scripts/kohorten.py, for the operator",
    ("app/linkedin_oauth.py", "status", "RuntimeError"): "own wording, read by agents/supervision.py",
}


def _names(node: ast.AST) -> list[ast.Name]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Name)]


def _dotted(node: ast.AST) -> str:
    return ast.unparse(node)


def _is_sink(call: ast.Call) -> bool:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id in SINKS or f.id.startswith("_is_")
    if isinstance(f, ast.Attribute):
        root = f.value
        while isinstance(root, (ast.Attribute, ast.Call)):  # logging.getLogger(...).warning(...)
            root = root.value if isinstance(root, ast.Attribute) else root.func
        return (isinstance(root, ast.Name) and root.id in LOGGER_NAMES) or f.attr in {
            "exception", "log_internal", "reference", "internal_error"}
    return False


def _answers_5xx(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    values = list(node.args[:1]) + [k.value for k in node.keywords if k.arg == "status_code"]
    return any(isinstance(v, ast.Constant) and isinstance(v.value, int) and 500 <= v.value <= 599
               for v in values)


class _Scan:
    def __init__(self, source: str, rel: str, own: set[str]):
        self.rel, self.own = rel, own
        self.lines = source.splitlines()
        self.tree = ast.parse(source)
        self.parent = {id(c): p for p in ast.walk(self.tree) for c in ast.iter_child_nodes(p)}
        self.used: set[tuple[str, str, str]] = set()
        self.out: list[str] = []

    def _up(self, node: ast.AST, stop: ast.AST):
        while node is not stop:
            child, node = node, self.parent[id(node)]
            yield child, node

    def _function(self, node: ast.AST) -> str:
        while id(node) in self.parent:
            node = self.parent[id(node)]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node.name
        return "<module>"

    def _allowed(self, name: ast.Name, scope: ast.AST) -> bool:
        first = self.parent[id(name)]
        if isinstance(first, ast.Attribute) and first.attr in CODES:
            return True
        if isinstance(first, ast.Raise):  # `raise e` and `raise X from e`
            return True
        if isinstance(first, ast.Call) and isinstance(first.func, ast.Name):
            f = first.func.id
            if f in {"type", "isinstance"}:
                return True
            if f == "getattr" and len(first.args) > 1 and isinstance(first.args[1], ast.Constant) \
                    and first.args[1].value in CODES:
                return True
        return any((isinstance(node, ast.Call) and child is not node.func and _is_sink(node))
                   or isinstance(node, ast.Compare)
                   for child, node in self._up(name, scope))

    def _in_5xx(self, name: ast.Name, scope: ast.AST) -> bool:
        return any(_answers_5xx(node) for _, node in self._up(name, scope))

    def _report(self, node: ast.AST, why: str) -> None:
        self.out.append(f"{self.rel}:{node.lineno}: {why}: {self.lines[node.lineno - 1].strip()[:110]}")

    def _follow(self, var: str, body: list[ast.stmt], scope: ast.AST, classes: list[str]) -> None:
        ours = bool(classes) and all(c.split(".")[-1] in self.own for c in classes)
        seen: set[int] = set()
        for stmt in body:
            for name in _names(stmt):
                if name.id != var or not isinstance(name.ctx, ast.Load) or self._allowed(name, scope):
                    continue
                if name.lineno in seen:
                    continue
                if self._in_5xx(name, scope):
                    why = "error text in a 5xx answer"
                elif ours:
                    continue
                else:
                    key = (self.rel, self._function(name), " | ".join(classes))
                    if key in REVIEWED:
                        self.used.add(key)
                        continue
                    why = f"text of {key[2] or 'any error'} leaves the handler in {key[1]}"
                seen.add(name.lineno)
                self._report(name, why)

    def run(self) -> list[str]:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ExceptHandler) and node.name:
                types = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
                self._follow(node.name, node.body, node, [_dotted(t) for t in types])
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in node.decorator_list:
                    if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) \
                            and d.func.attr == "exception_handler" and len(node.args.args) == 2:
                        self._follow(node.args.args[1].arg, node.body, node, [_dotted(a) for a in d.args])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in {"format_exc", "exc_info"}:
                if not any(isinstance(up, ast.Call) and _is_sink(up) for _, up in self._up(node, self.tree)):
                    self._report(node, "traceback text outside a logger call")
        return self.out


def own_classes(sources: dict[str, str]) -> set[str]:
    """Names of the exception classes app/ defines, directly or over one another."""
    bases: dict[str, set[str]] = {}
    for source in sources.values():
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ClassDef):
                bases.setdefault(node.name, set()).update(_dotted(b).split(".")[-1] for b in node.bases)
    own: set[str] = set()
    grew = True
    while grew:
        found = {n for n, b in bases.items()
                 if any(x in own or x.endswith(("Error", "Exception")) or x == "Warning" for x in b)}
        grew = not found <= own
        own |= found
    # An HTTPException is an answer already: its detail was written as one.
    return own | {"HTTPException"}


def findings(source: str, rel: str = "app/x.py", own: set[str] | None = None) -> list[str]:
    if own is None:
        own = own_classes({rel: source})
    return _Scan(source, rel, own).run()


def scan(repo: Path) -> tuple[list[str], int]:
    sources = {p.relative_to(repo).as_posix(): p.read_text(encoding="utf-8", errors="replace")
               for p in sorted((repo / "app").rglob("*.py"))}
    own, out, used = own_classes(sources), [], set()
    for rel, source in sources.items():
        s = _Scan(source, rel, own)
        out += s.run()
        used |= s.used
    if sources:
        out += [f"{k[0]}: REVIEWED entry for {k[2]} in {k[1]} matches nothing" for k in REVIEWED if k not in used]
    return out, len(sources)


def main(argv: list[str]) -> int:
    found, files = scan(Path(argv[1]) if len(argv) > 1 else REPO)
    if not files:
        # A check that reads nothing must not answer 0.
        found = ["no Python file under app/: wrong directory?"]
    for line in found:
        print(f"  {line}")
    if not found:
        print(f"  {files} files: no error text outside the log")
    print(len(found))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
