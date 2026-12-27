"""A book, a chain and a clock for the scripts that pay. No test in here.

Everything the paying scripts reach goes through psycopg2.connect,
urllib.request.urlopen and time.sleep, so those three are replaced and the
scripts run unchanged from `main()` on.
"""
from __future__ import annotations

import io
import json
import re
import time
import types
import urllib.error

RPC_URL = "https://rpc.test/base/key"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


class Book:
    """pool_spend, as far as the scripts use it."""

    def __init__(self):
        self.rows: list[dict] = []
        self.down = False

    # psycopg2.connect(...) as conn, conn.cursor() as cur
    def connect(self, dsn, **_):
        if self.down:
            raise RuntimeError("could not connect to server")
        return self

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, args=()):
        flat = " ".join(sql.split())
        self.rowcount = 0
        if m := re.match(r"INSERT INTO pool_spend \(([^)]*)\)", flat):
            columns = [c.strip() for c in m.group(1).split(",")]
            row = {"state": "spent", **dict(zip([c for c in columns if not c.endswith("_at")], args))}
            if any(r["tx_hash"].lower() == row["tx_hash"].lower() for r in self.rows):
                assert "ON CONFLICT DO NOTHING" in flat
                return
            self.rows.append(row)
            self.rowcount = 1
        elif flat.startswith("DELETE FROM pool_spend WHERE tx_hash = %s"):
            before = len(self.rows)
            self.rows = [r for r in self.rows if r["tx_hash"] != args[0]]
            self.rowcount = before - len(self.rows)
        elif flat.startswith("UPDATE pool_spend SET tx_hash = %s WHERE tx_hash = %s"):
            for r in self.rows:
                if r["tx_hash"] == args[1]:
                    r["tx_hash"] = args[0]
                    self.rowcount += 1
        elif flat.startswith("SELECT 1 FROM pool_spend WHERE lower(tx_hash)"):
            self.rowcount = sum(r["tx_hash"].lower() == args[0] or args[1] in r["purpose"].lower() for r in self.rows)
        elif flat.startswith("SELECT 1 FROM pool_spend LIMIT 1"):
            self.rowcount = min(len(self.rows), 1)
        else:
            raise AssertionError(f"unexpected SQL: {flat}")


class Chain:
    """USDC on Base: used nonces, transfers, balances, one block per second."""

    def __init__(self):
        self.t0 = int(time.time())
        self.passed = 0
        self.used: set[str] = set()
        self.transfers: list[dict] = []
        self.funds = 100 * 10 ** 6
        self.down = False

    def head(self) -> int:
        return 1000 + self.passed

    def sleep(self, seconds):
        self.passed += max(1, int(seconds))

    def move(self, sender: str, to: str, units: int, tx: str, block: int | None = None):
        self.transfers.append({"from": sender.lower(), "to": to.lower(), "units": units, "tx": tx,
                               "block": block or self.head()})

    def answer(self, method: str, params: list):
        def pad(a):
            return "0x" + a[2:].rjust(64, "0")

        if method == "eth_blockNumber":
            return hex(self.head())
        if method == "eth_getBlockByNumber":
            return {"number": hex(self.head()), "timestamp": hex(self.t0 + self.passed)}
        if method == "eth_call":
            data, block = params[0]["data"], params[1]
            if data.startswith("0xe94a0102"):
                return "0x" + ("1" if data[-64:] in self.used else "0").rjust(64, "0")
            if data.startswith("0x70a08231"):
                who = "0x" + data[-40:]
                until = int(block, 16)
                return hex(self.funds + sum(
                    t["units"] * ((t["to"] == who) - (t["from"] == who))
                    for t in self.transfers if t["block"] <= until))
        if method == "eth_getLogs":
            f = params[0]
            topics = f["topics"] + [None] * (3 - len(f["topics"]))
            return [{"transactionHash": t["tx"], "data": hex(t["units"])} for t in self.transfers
                    if int(f["fromBlock"], 16) <= t["block"] <= int(f["toBlock"], 16)
                    and topics[1] in (None, pad(t["from"])) and topics[2] in (None, pad(t["to"]))]
        raise AssertionError(f"unexpected RPC call {method} {params}")


class Reply(io.BytesIO):
    def __init__(self, status, doc):
        super().__init__(json.dumps(doc).encode())
        self.status = status
        self.headers = {"x-moltrust-charged": "yes" if status == 200 else "no"}


class World:
    """`web(url, headers)` answers everything that is not the RPC with
    (status, document) or raises."""

    def __init__(self, monkeypatch, web):
        self.book, self.chain, self.web = Book(), Chain(), web
        monkeypatch.setitem(__import__("sys").modules, "psycopg2", types.SimpleNamespace(connect=self.book.connect))
        monkeypatch.setattr("urllib.request.urlopen", self.urlopen)
        monkeypatch.setattr("time.sleep", self.chain.sleep)
        monkeypatch.setenv("BASE_RPC", RPC_URL)
        monkeypatch.delenv("DATABASE_URL", raising=False)

    def urlopen(self, req, timeout=None):
        if req.full_url == RPC_URL:
            if self.chain.down:
                raise urllib.error.URLError("unreachable")
            call = json.loads(req.data)
            return Reply(200, {"jsonrpc": "2.0", "id": 1, "result": self.chain.answer(call["method"], call["params"])})
        status, doc = self.web(req.full_url, {k.lower(): v for k, v in req.header_items()})
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "", Reply(status, doc).headers, Reply(status, doc))
        return Reply(status, doc)
