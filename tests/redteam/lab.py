"""Lab harness for the standing red-team path (ops REDTEAM-1, criterion 3).

Built after the working method of the external reports of 01.12. and
07.12.2026: take one handler, unchanged, out of the source by AST, put it on
an empty FastAPI app, and drive it against Postgres 16 with the schema from
.github/scripts/ci_init_db.sh. Web3 and every outside service are stubbed.

Two ways in, because a promise can sit in either place:

  isolated(name)   the handler alone on an empty app, decorators and middleware
                   stripped. What the handler itself enforces. This is the
                   reporters' method, and the one a finding is reproduced with.
  full()           the real application with all middleware. What a caller
                   gets. Use it when the promise is made by middleware (credits,
                   renew_at) rather than by the handler.

Nothing leaves the machine. ``no_egress`` refuses every connection that is not
to a loopback address or a unix socket, before DNS, and the chain stub answers
JSON-RPC in-process. tests/redteam/test_lab_harness.py proves both: a request
to api.moltrust.ch raises, and a handler that anchors on-chain is answered by
the stub without a socket.
"""
from __future__ import annotations

import ast
import contextlib
import inspect
import ipaddress
import os
import socket
import textwrap
import types
from dataclasses import dataclass, field
from pathlib import Path

import asyncpg

ROOT = Path(__file__).resolve().parents[2]

# --- environment -----------------------------------------------------------------
# tests/conftest.py sets the stand-ins for the secrets app.main needs at import
# and points DB_NAME at moltstack_sandbox. These two are the lab's own: the
# chain endpoint must be set (app/base_rpc.py refuses a missing one) and must
# not resolve, so a request that slips past the stub fails rather than lands.
os.environ.setdefault("BASE_RPC", "https://lab-rpc.invalid")
os.environ.setdefault("MOLTSTACK_DB_PW", os.environ.get("PGPASSWORD", "ci-pw"))


# --- egress guard ------------------------------------------------------------------
class EgressBlocked(ConnectionRefusedError):
    """A connection to anything but loopback was attempted from the lab."""


def _loopback(host) -> bool:
    if host in ("localhost", "", None):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@contextlib.contextmanager
def no_egress():
    """Refuse every outbound connection that is not loopback or a unix socket."""
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    real_create = socket.create_connection

    def _check(sock_or_none, address):
        if isinstance(address, (str, bytes)):          # AF_UNIX
            return
        host = address[0] if isinstance(address, tuple) else address
        if not _loopback(host):
            raise EgressBlocked(f"lab: outbound connection to {host!r} refused")

    def connect(self, address):
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        _check(self, address)
        return real_connect_ex(self, address)

    def getaddrinfo(host, *a, **kw):
        if not _loopback(host):
            raise EgressBlocked(f"lab: name resolution for {host!r} refused")
        return real_getaddrinfo(host, *a, **kw)

    def create_connection(address, *a, **kw):
        _check(None, address)
        return real_create(address, *a, **kw)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.getaddrinfo = getaddrinfo
    socket.create_connection = create_connection
    try:
        yield
    finally:
        socket.socket.connect = real_connect
        socket.socket.connect_ex = real_connect_ex
        socket.getaddrinfo = real_getaddrinfo
        socket.create_connection = real_create


# --- chain stub ---------------------------------------------------------------------
@dataclass
class ChainStub:
    """In-process answers for the JSON-RPC methods the app uses.

    ``calls`` records (method, params) for every request, so a test can say
    "no transaction was sent" as well as "one was". ``fail`` makes every call
    raise, for the fallback class: chain down must not make an answer milder.
    """
    chain_id: int = 8453
    calls: list = field(default_factory=list)
    fail: bool = False
    overrides: dict = field(default_factory=dict)

    def answer(self, method, params):
        self.calls.append((method, params))
        if self.fail:
            raise ConnectionError("lab: chain stub set to fail")
        if method in self.overrides:
            v = self.overrides[method]
            return v(params) if callable(v) else v
        txh = "0x" + "ab" * 32
        return {
            "eth_chainId": hex(self.chain_id),
            "net_version": str(self.chain_id),
            "eth_blockNumber": hex(40_000_000),
            "eth_gasPrice": hex(10_000_000),
            "eth_maxPriorityFeePerGas": hex(1_000_000),
            "eth_feeHistory": {"baseFeePerGas": [hex(10_000_000)] * 2, "gasUsedRatio": [0.5],
                               "oldestBlock": hex(1), "reward": [[hex(1_000_000)]]},
            "eth_getTransactionCount": hex(0),
            "eth_estimateGas": hex(100_000),
            "eth_getBalance": hex(10 ** 18),
            "eth_getCode": "0x",
            "eth_call": "0x" + "00" * 32,
            "eth_sendRawTransaction": txh,
            "eth_getTransactionReceipt": {
                "transactionHash": txh, "status": "0x1", "blockNumber": hex(40_000_001),
                "blockHash": "0x" + "cd" * 32, "transactionIndex": "0x0", "gasUsed": hex(50_000),
                "cumulativeGasUsed": hex(50_000), "logs": [], "contractAddress": None,
                "from": "0x" + "11" * 20, "to": "0x" + "22" * 20, "effectiveGasPrice": hex(10_000_000),
                "logsBloom": "0x" + "00" * 256, "type": "0x2"},
            "eth_getBlockByNumber": {"number": hex(40_000_000), "timestamp": hex(1_765_000_000),
                                     "baseFeePerGas": hex(10_000_000), "hash": "0x" + "ef" * 32,
                                     "transactions": []},
        }.get(method)

    def sent(self) -> list:
        return [p for m, p in self.calls if m == "eth_sendRawTransaction"]


@contextlib.contextmanager
def chain_stub(stub: ChainStub | None = None):
    from web3 import HTTPProvider
    stub = stub or ChainStub()
    real = HTTPProvider.make_request

    def make_request(self, method, params):
        result = stub.answer(method, params)
        return {"jsonrpc": "2.0", "id": 1, "result": result}

    HTTPProvider.make_request = make_request
    try:
        yield stub
    finally:
        HTTPProvider.make_request = real


# --- handler extraction ---------------------------------------------------------------
_ROUTE_DECORATORS = {"get", "post", "put", "patch", "delete", "api_route"}


def _route_of(dec) -> tuple[list[str], str] | None:
    if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
            and dec.func.attr in _ROUTE_DECORATORS and dec.args
            and isinstance(dec.args[0], ast.Constant)):
        if dec.func.attr == "api_route":
            methods = ["GET"]
            for kw in dec.keywords:
                if kw.arg == "methods":
                    methods = [e.value for e in kw.value.elts]
            return methods, dec.args[0].value
        return [dec.func.attr.upper()], dec.args[0].value
    return None


def extract_handler(name: str, module=None):
    """Return (function, [(methods, path), ...]) for handler ``name``.

    The function is compiled from the handler's own source text, unchanged,
    with its decorators removed, and bound to the module's globals, so that
    ``db_pool``, helpers and constants are the live ones. Rate-limit and other
    wrapping decorators are therefore not part of what is tested here; the
    full() mode has them.
    """
    if module is None:
        import app.main as module
    src_path = Path(inspect.getsourcefile(module))
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            routes = [r for r in (_route_of(d) for d in node.decorator_list) if r]
            node.decorator_list = []
            mod = ast.Module(body=[node], type_ignores=[])
            ast.fix_missing_locations(mod)
            code = compile(mod, str(src_path), "exec")
            fn_code = next(c for c in code.co_consts if isinstance(c, types.CodeType))
            fn = types.FunctionType(fn_code, vars(module), name)
            fn.__kwdefaults__ = None
            # Defaults are evaluated expressions (Depends(...), Header(...)). Evaluate
            # them the same way the module did, in the module's namespace.
            defaults = [eval(compile(ast.Expression(d), str(src_path), "eval"), vars(module))  # noqa: S307
                        for d in node.args.defaults]
            fn.__defaults__ = tuple(defaults) or None
            kw = {}
            for a, d in zip(node.args.kwonlyargs, node.args.kw_defaults):
                if d is not None:
                    kw[a.arg] = eval(compile(ast.Expression(d), str(src_path), "eval"), vars(module))  # noqa: S307
            fn.__kwdefaults__ = kw or None
            fn.__annotations__ = getattr(getattr(module, name), "__annotations__", {})
            fn.__doc__ = ast.get_docstring(node)
            return fn, routes
    raise LookupError(f"handler {name!r} not found at module level of {src_path}")


def isolated_app(*names: str, module=None):
    """An empty FastAPI app carrying only the named handlers, unchanged."""
    from fastapi import FastAPI
    app = FastAPI()
    for name in names:
        fn, routes = extract_handler(name, module)
        if not routes:
            raise LookupError(f"handler {name!r} has no route decorator")
        for methods, path in routes:
            app.add_api_route(path, fn, methods=methods)
    return app


# --- database -------------------------------------------------------------------------
async def new_pool():
    """A fresh pool against the CI database (not installed anywhere)."""
    import asyncpg
    return await asyncpg.create_pool(
        host=os.getenv("DB_HOST", "localhost"), database=os.environ["DB_NAME"],
        user="moltstack", password=os.environ["MOLTSTACK_DB_PW"], min_size=1, max_size=4)


async def start_pool():
    """Open app.main's pool against the CI database, as its startup would."""
    import asyncpg
    import app.main as main
    if getattr(main, "db_pool", None) is None:
        main.db_pool = await asyncpg.create_pool(
            host=os.getenv("DB_HOST", "localhost"), database=os.environ["DB_NAME"],
            user="moltstack", password=os.environ["MOLTSTACK_DB_PW"], min_size=1, max_size=4)
    return main.db_pool


def client(app):
    from httpx import ASGITransport, AsyncClient
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://lab")


__all__ = ["ChainStub", "EgressBlocked", "chain_stub", "client", "extract_handler",
           "isolated_app", "new_pool", "no_egress", "start_pool"]


# --- schema the app builds at startup ---------------------------------------------
def startup_schema_calls() -> list[str]:
    """The table-building statements of app.main.startup, read from its source.

    The CI database comes from .github/scripts/ci_init_db.sh. Every table the
    app creates for itself at startup (CREATE TABLE IF NOT EXISTS in an
    ensure_* function) is missing there until the app has started once. A
    handler run alone never starts the app, so the lab replays those calls:
    every ``from x import y``, every ``await f(conn)`` and every
    ``await conn.execute(...)`` inside startup, in
    source order. Read from the source, so a new ensure_* call is picked up
    without touching this file.
    """
    import app.main as main
    tree = ast.parse(textwrap.dedent(inspect.getsource(main.startup)))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            out.append((node.lineno, ast.unparse(node)))
        elif isinstance(node, ast.Await) and isinstance(node.value, ast.Call) and (
                any(isinstance(a, ast.Name) and a.id == "conn" for a in node.value.args)
                or (isinstance(node.value.func, ast.Attribute)
                    and isinstance(node.value.func.value, ast.Name)
                    and node.value.func.value.id == "conn"
                    and node.value.func.attr == "execute")):
            out.append((node.lineno, ast.unparse(node)))
    return [s for _, s in sorted(out)]


async def ensure_startup_schema() -> list[str]:
    """Run startup's schema calls against the CI database; returns the ones that failed."""
    import app.main as main
    failed = []
    conn = await asyncpg.connect(host=os.getenv("DB_HOST", "localhost"),
                                 database=os.getenv("DB_NAME", "moltstack_sandbox"),
                                 user="moltstack", password=os.environ["MOLTSTACK_DB_PW"])
    try:
        for stmt in startup_schema_calls():
            if stmt.startswith("from "):
                exec(stmt, main.__dict__)
                continue
            src = f"async def _lab_step(conn):\n    {stmt}\n"
            ns: dict = {}
            exec(compile(src, "<startup>", "exec"), main.__dict__, ns)
            try:
                await ns["_lab_step"](conn)
            except Exception as e:  # report, the test that needs the table will fail by name
                failed.append(f"{stmt}: {type(e).__name__}: {e}")
    finally:
        await conn.close()
    return failed
