"""An external did:web resolves only to a document whose id is that DID.

DID Core 1.0, section 5.1.1. Until 17.12.2026 _resolve_did_web_external returned
any JSON object the host served, including one whose id named another DID.
The first three tests fail on that code; the last three are the silence probe:
a correct document still comes back unchanged.
"""
import json
import socket

import pytest
from fastapi import HTTPException

from app import egress
from app.did_web_identity import require_document_for
from app.main import _resolve_did_web_external

PUBLIC = "93.184.215.14"
OTHER = "did:moltrust:0123456789abcdef"


def _serve(monkeypatch, body: bytes):
    def dns(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, port))]

    class Conn:
        def __init__(self, host, address, port, *, timeout, context):
            pass

        def request(self, method, path, headers):
            pass

        def getresponse(self):
            class R:
                status = 200

                def getheaders(self):
                    return []

                def read(self, n):
                    return body
            return R()

        def close(self):
            pass

    monkeypatch.setattr(socket, "getaddrinfo", dns)
    monkeypatch.setattr(egress, "_CONNECTION", Conn)


@pytest.mark.parametrize("doc", [
    {"id": OTHER, "verificationMethod": [{"id": OTHER + "#k", "controller": OTHER}]},
    {"verificationMethod": []},
    {"id": "did:web:host.example:other"},
])
async def test_document_for_another_did_is_not_resolved(doc, monkeypatch):
    _serve(monkeypatch, json.dumps(doc).encode())
    with pytest.raises(HTTPException) as e:
        await _resolve_did_web_external("did:web:host.example")
    assert e.value.status_code == 404
    assert "didNotResolved" in str(e.value.detail)


async def test_non_object_body_is_refused(monkeypatch):
    _serve(monkeypatch, b'["did:web:host.example"]')
    with pytest.raises(HTTPException) as e:
        await _resolve_did_web_external("did:web:host.example")
    assert e.value.status_code == 502


async def test_matching_document_is_returned_unchanged(monkeypatch):
    doc = {"id": "did:web:host.example", "verificationMethod": [{"id": "did:web:host.example#k"}]}
    _serve(monkeypatch, json.dumps(doc).encode())
    assert await _resolve_did_web_external("did:web:host.example") == doc


async def test_matching_document_with_path_is_returned(monkeypatch):
    doc = {"id": "did:web:host.example:agents:x"}
    _serve(monkeypatch, json.dumps(doc).encode())
    assert await _resolve_did_web_external("did:web:host.example:agents:x") == doc


def test_encoded_port_must_stay_encoded_in_the_id():
    did = "did:web:host.example%3A8443"
    assert require_document_for(did, {"id": did}) == {"id": did}
    with pytest.raises(HTTPException):
        require_document_for(did, {"id": "did:web:host.example:8443"})
