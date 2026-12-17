"""The document fetched for an external did:web must be the document of that DID.

DID Core 1.0, section 5.1.1: the `id` of a DID document MUST be the DID that was
resolved. Until 17.12.2026 _resolve_did_web_external returned whatever JSON the
host served, so a host could answer for did:web:<host> with a document whose id
named a different DID and whose keys were its own. A client that read the
identity from `doc.id` then attributed the host's keys to that other DID.

The comparison is exact string equality with the DID as it was requested,
percent-encoding included (did:web:example.com%3A8443 stays encoded in the id).
"""
from fastapi import HTTPException


def require_document_for(did: str, doc: object) -> dict:
    """Return `doc` if it is a DID document whose id is `did`, else raise.

    Not a JSON object -> 502 (the host answered with something else).
    Missing or different id -> 404 didNotResolved, the same answer as a host
    that does not serve the DID.
    """
    if not isinstance(doc, dict):
        raise HTTPException(502, "didDocument is not a JSON object")
    doc_id = doc.get("id")
    if not isinstance(doc_id, str) or doc_id != did:
        raise HTTPException(
            404, "didNotResolved: document id does not match the requested DID")
    return doc
