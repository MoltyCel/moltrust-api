"""The payout of the standing round writes a hash down before it waits.

scripts/dauerrunde_zahle.cjs appended its proof line after the receipt. A
receipt that stayed out for 120 s left a transfer without a line, and
dauerrunde_auszahlung.py books lines (ops FIX-ZAHLUNG-BUCHEN-1223). The real
script runs here against stub libraries; the key server is a local one.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from scripts import dauerrunde_auszahlung as A

NODE = shutil.which("node")
KW = "2026-W45"
ADR = ["0x" + d * 40 for d in "12"]

VIEM = """
const fs = require("fs");
exports.parseAbi = (x) => x;
exports.http = () => null;
exports.getAddress = (a) => a;
exports.createPublicClient = () => ({
  readContract: async () => 10_000_000n,
  simulateContract: async () => ({}),
  waitForTransactionReceipt: async ({ hash }) => {
    if (process.env.RECEIPT === "timeout") throw new Error("Timed out while waiting for transaction");
    return { blockNumber: 7n, gasUsed: 21000n, status: process.env.RECEIPT };
  },
});
let n = 0;
exports.createWalletClient = () => ({ writeContract: async () => "0x" + String(++n).padStart(64, "a") });
"""


class KeyServer(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.dumps({"deviceEncryptionKey": "00" * 32}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def home(tmp_path):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    server = HTTPServer(("127.0.0.1", 0), KeyServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    lib = tmp_path / ".npm-global/lib/node_modules/@lucid-agents/taskmarket"
    for name, text in {"viem/index.js": VIEM,
                       "viem/accounts.js": f"exports.privateKeyToAccount = () => ({{ address: '{A.ZAHLER}' }});",
                       "viem/chains.js": "exports.base = {};"}.items():
        f = lib / "node_modules" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    (lib / "package.json").write_text("{}")
    sealed = AESGCM(bytes(32)).encrypt(bytes(12), b"0xkey", None)  # ciphertext + tag
    (tmp_path / ".taskmarket").mkdir()
    (tmp_path / ".taskmarket/keystore.json").write_text(json.dumps({
        "keyServerUrl": f"http://127.0.0.1:{server.server_port}", "deviceId": "d", "apiToken": "t",
        "encryptedKey": (bytes(12) + sealed[-16:] + sealed[:-16]).hex()}))
    yield tmp_path
    server.shutdown()


def pay(home: pathlib.Path, receipt: str) -> subprocess.CompletedProcess:
    plan = {"kw": KW, "version": 1, "zweck": "z", "zahler": A.ZAHLER, "eigene": ["0x" + "a" * 40] * 5,
            "freigabe": {"update_id": 1, "zeilen_sha256": "x"},
            "zeilen": [{"adresse": a, "betrag_mikro": "50000"} for a in ADR]}
    (home / "plan.json").write_text(json.dumps(plan))
    return subprocess.run([NODE, str(A.ZAHLER_SKRIPT), str(home / "plan.json"),
                           str(home / "auszahlung.jsonl"), "--echt"], capture_output=True, text=True, timeout=60,
                          env={"PATH": os.environ["PATH"], "HOME": str(home), "BASE_RPC": "https://rpc.test",
                               "RECEIPT": receipt})


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_a_transfer_whose_receipt_stays_out_is_written_down(home):
    p = pay(home, "timeout")
    assert p.returncode == 1 and "Timed out" in p.stderr
    rows = A.nachweise(home)
    assert [(r["adresse"], r["betrag"], r["status"]) for r in rows] == [(ADR[0], "0.050000", "gesendet")]


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_a_confirmed_transfer_is_one_row_with_its_block(home):
    p = pay(home, "success")
    assert p.returncode == 0, p.stderr
    rows = A.nachweise(home)
    assert [(r["adresse"], r["status"], r["block"]) for r in rows] == [(a, "success", 7) for a in ADR]


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_a_reverted_transfer_is_no_payment(home):
    p = pay(home, "reverted")
    assert p.returncode == 1
    assert "0x" in (home / "auszahlung.jsonl").read_text()
    assert A.nachweise(home) == []


def test_a_payer_that_is_cut_off_still_gets_its_lines_booked(monkeypatch, tmp_path):
    def cut_off(*a, **kw):
        raise subprocess.TimeoutExpired("node", 1800)
    monkeypatch.setattr(A.subprocess, "run", cut_off)
    assert A.node_zahler(tmp_path / "plan.json", tmp_path / "auszahlung.jsonl") not in (0, 3)
