"""POST /molcheck/foreign/verify through the MolCheck router, one vector per format."""
from __future__ import annotations

import json
import pathlib

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from app.molcheck import router  # noqa: E402

VECTORS = json.loads((pathlib.Path(__file__).parent / "vectors" /
                      "foreign_proof_vectors.json").read_text())["vectors"]


@pytest.fixture(scope="module")
def client():
    app = fastapi.FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.mark.parametrize("v", VECTORS, ids=[v["name"] for v in VECTORS])
def test_route_returns_the_vector_verdict(client, v):
    r = client.post("/molcheck/foreign/verify",
                    json={"format": v["format"], "proof": v["proof"],
                          "context": v["context"], "at": v["at"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["verdict"] == v["expect"]
    assert len(body["evidence"]["input_sha256"]) == 64
    assert body["evidence"]["network_calls"] == 0
    assert body["evidence"]["evaluated_at"].startswith("2026-12-14T04:00:00")


def test_same_input_same_evidence_hash(client):
    v = VECTORS[0]
    req = {"format": v["format"], "proof": v["proof"], "context": v["context"], "at": v["at"]}
    a = client.post("/molcheck/foreign/verify", json=req).json()
    b = client.post("/molcheck/foreign/verify", json=req).json()
    assert a["evidence"]["input_sha256"] == b["evidence"]["input_sha256"]
    assert a["checks"] == b["checks"]


def test_unknown_format_is_400(client):
    r = client.post("/molcheck/foreign/verify", json={"format": "x999", "proof": {}})
    assert r.status_code == 400
    assert r.json()["error"] == "unknown_format"


def test_unparseable_at_is_400(client):
    r = client.post("/molcheck/foreign/verify",
                    json={"format": "x401", "proof": {}, "at": "yesterday"})
    assert r.status_code == 400


def test_oversized_input_is_413(client):
    r = client.post("/molcheck/foreign/verify",
                    json={"format": "x401", "proof": {"pad": "x" * 70000}})
    assert r.status_code == 413


def test_route_is_not_under_the_deprecated_proof_alias(client):
    r = client.post("/proof/foreign/verify", json={"format": "x401", "proof": {}})
    assert r.status_code in (404, 405)
