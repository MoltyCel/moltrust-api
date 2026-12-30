# Revoking one credential (2026-12-25, ops STATUSLISTE-MG-1223)

Three routes in `app/credential_revocation.py`. None is in the OpenAPI document, the
agent card or `llms.txt` (CLAUDE.md, discovery checklist, gate): the first is for
admins, the other two for MoltGuard on the same host.

## POST /credentials/revoke

Needs `X-Admin-Key`; everybody else reads 403, whatever the body looks like. The body
has a `reason` (one line, 3 to 500 characters) and one name of the credential:

| name | where it is |
|---|---|
| `credential_id` | `credentials.id` |
| `proof_value` | the signature of a credential of this API |
| `status_id` | the `id` of an entry in `credentialStatus`; the only name for a credential of MoltGuard |

The reason is not secret: the subject reads it in the event `credential_revoked`, and
`GET /caep/pending/{did}` needs no key.

The revocation is final. `credential_revocations` holds reason and time, and the
published list keeps the bit while that row exists, also if somebody resets
`credentials.revoked`. To suspend for a time, revoke the DID instead.

## POST /internal/credential-status/reserve and /revoked

MoltGuard reserves a position before it signs, and asks which credentials are revoked.
Its database role reaches neither table, so it asks here. The peer has to be a loopback
address and the request must not carry `X-Real-IP`, `X-Forwarded-For` or `Forwarded`,
which nginx sets on what it forwards. Anything else gets 404.
