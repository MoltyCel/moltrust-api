#!/usr/bin/env python3
"""The published status lists say what the register says (ops STATUSLISTE-1223).

A verifier that does not ask us decides on two public lists
(app/status_list.py). If a list and the register disagree, that verifier
accepts a revoked credential or turns down a good one, and nobody asks us.

Against the running API and the database (read only):

  signature  each list, fetched from its public URL, carries a valid
             eddsa-jcs-2022 proof by a key our DID document names under
             assertionMethod, is in its validity period and names the purpose
             and the URL it was fetched for
  bits       the positions set in the list are exactly the positions the
             register calls revoked: agents.revoked_at for `suspension`,
             credentials.revoked and credential_revocations for `revocation`.
             Both directions
  position   the position a stored credential names is reserved for its
             subject, and no two credentials share one
  complete   no signed credential went out without a status since the first
             position was reserved (vc_archive holds all of them). The same for
             the credentials MoltGuard stores (skill_credentials), from its
             first reservation on
  final      a revocation made through POST /credentials/revoke names a reserved
             position, is not taken back in `credentials`, and has its event for
             the subject (caep_events, the last 7 days)

A difference is read a second time before it counts: a revocation can fall
between the two reads.

And from the source: every call that issues a credential passes
`credential_status`, and a function that signs one itself sets
`credentialStatus`. --static runs this part alone.

The decoding and the signature check are written out here and not imported from
app/status_list.py, so a mistake there does not check itself.

Prints one line per finding and the number of findings last. Exit 0, 1, and 2
when the lists, the DID document or the database cannot be read.
"""
from __future__ import annotations

import ast
import base64
import collections
import datetime
import gzip
import hashlib
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

API = "https://api.moltrust.ch"
ISSUER = "did:web:api.moltrust.ch"
PURPOSES = ("revocation", "suspension")
MIN_BITS = 131_072
ISSUING_CALLS = {"issue_credential", "issue_fantasy_lineup_credential"}
#: Where this repo's own programs are. The checkout on the server holds other
#: directories too, among them the virtual environment.
SOURCE_DIRS = ("app", "agent", "agents", "monitor", "moltbook", "operator", "scripts",
               "services", "workers")
#: Its issue_credential is a helper that calls POST /credentials/issue.
OVER_HTTP = {"mcp_server.py"}

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


# ── reading a list as a stranger does ───────────────────────────────────────

def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        n = n * 58 + _B58.index(ch)
    return b"\0" * (len(text) - len(text.lstrip("1"))) + n.to_bytes((n.bit_length() + 7) // 8, "big")


def signature_problem(document: dict, did_document: dict) -> str | None:
    """Why the eddsa-jcs-2022 proof on `document` does not hold, or None."""
    import jcs
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    proof = document.get("proof") or {}
    if (proof.get("type"), proof.get("cryptosuite")) != ("DataIntegrityProof", "eddsa-jcs-2022"):
        return "no eddsa-jcs-2022 proof"
    vm = proof.get("verificationMethod")
    if proof.get("proofPurpose") != "assertionMethod" or vm not in did_document.get("assertionMethod", []):
        return f"{vm} is not an assertion method of the DID document"
    key = next((b58decode(m["publicKeyMultibase"][1:]) for m in did_document["verificationMethod"]
                if m.get("id") == vm and m.get("publicKeyMultibase", "").startswith("z")), b"")
    if key[:2] != b"\xed\x01" or len(key) != 34:
        return f"{vm} is no Ed25519 key in the DID document"
    if proof.get("@context") != document.get("@context"):
        return "the proof covers another @context"
    options = {k: v for k, v in proof.items() if k != "proofValue"}
    body = {k: v for k, v in document.items() if k != "proof"}
    payload = (hashlib.sha256(jcs.canonicalize(options)).digest()
               + hashlib.sha256(jcs.canonicalize(body)).digest())
    try:
        Ed25519PublicKey.from_public_bytes(key[2:]).verify(b58decode(proof["proofValue"][1:]), payload)
    except (InvalidSignature, ValueError):
        return "the signature does not verify"
    return None


def decode_positions(encoded: str) -> set[int]:
    """The positions whose bit is 1."""
    if not encoded.startswith("u"):
        raise ValueError("encodedList is not multibase base64url")
    raw = gzip.decompress(base64.urlsafe_b64decode(encoded[1:] + "=" * (-len(encoded[1:]) % 4)))
    if len(raw) * 8 < MIN_BITS:
        raise ValueError(f"the list has {len(raw) * 8} positions, the standard asks for {MIN_BITS}")
    return {i * 8 + bit for i, byte in enumerate(raw) if byte
            for bit in range(8) if byte >> (7 - bit) & 1}


def list_problems(document: dict, url: str, purpose: str, did_document: dict,
                  now: datetime.datetime) -> list[str]:
    out = []
    problem = signature_problem(document, did_document)
    if problem:
        out.append(f"{url}: {problem}")
    if document.get("id") != url or document.get("issuer") != ISSUER:
        out.append(f"{url}: names itself {document.get('id')} by {document.get('issuer')}")
    if document["credentialSubject"].get("statusPurpose") != purpose:
        out.append(f"{url}: states purpose {document['credentialSubject'].get('statusPurpose')}")
    start, end = (datetime.datetime.fromisoformat(document[k].replace("Z", "+00:00"))
                  for k in ("validFrom", "validUntil"))
    if not start - datetime.timedelta(minutes=1) <= now <= end:
        # Without the times: live() compares the text of two readings.
        out.append(f"{url}: outside its validity period")
    return out


# ── the register ────────────────────────────────────────────────────────────

def positions_named(credential) -> dict[str, tuple[int, int]]:
    """{purpose: (list_no, idx)} of a credential's entries in our lists."""
    status = credential.get("credentialStatus") if isinstance(credential, dict) else None
    out = {}
    for e in status if isinstance(status, list) else []:
        base, _, number = e["statusListCredential"].rpartition("/")
        if base == f"{API}/status-lists/{e['statusPurpose']}":
            out[e["statusPurpose"]] = (int(number), int(e["statusListIndex"]))
    return out


class Register:
    """What the database says, in one consistent read."""

    def __init__(self, reserved, credentials, archived, revocations=()):
        # reserved: (list_no, idx, subject_did, did is revoked)
        # credentials: (credential, revoked)
        # archived: (subject, credential, signed) since the first reservation
        # revocations: (id, list_no, idx, credential_id, credentials.revoked, has its event)
        self.reserved = {(n, i): did for n, i, did, _ in reserved}
        self.lists = max((n for n, _ in self.reserved), default=1)
        self.expected = collections.defaultdict(set)
        for n, i, _, revoked in reserved:
            if revoked:
                self.expected["suspension", n].add(i)
        for credential, revoked in credentials:
            if revoked:
                for purpose, (n, i) in positions_named(credential).items():
                    if purpose == "revocation":
                        self.expected[purpose, n].add(i)
        for _, n, i, *_ in revocations:
            if n is not None:
                self.expected["revocation", n].add(i)
        self.archived = archived
        self.revocations = revocations

    def problems(self) -> list[str]:
        """What is wrong in the register itself."""
        out, seen = [], {}
        for number, n, i, credential_id, still, told in self.revocations:
            if n is not None and (n, i) not in self.reserved:
                out.append(f"revocation {number} names position {(n, i)}, which nobody reserved")
            if credential_id is not None and not still:
                out.append(f"revocation {number}: credential {credential_id} is not revoked any more")
            if not told:
                out.append(f"revocation {number} has no event for the subject")
        for subject, credential, signed in self.archived:
            named = positions_named(credential)
            if set(named) != set(PURPOSES):
                if signed:
                    out.append(f"credential for {subject} went out without a status")
                continue
            for purpose, position in named.items():
                if self.reserved.get(position) != subject:
                    out.append(f"credential for {subject} names position {position}, "
                               f"reserved for {self.reserved.get(position)}")
                proof = json.dumps(credential.get("proof"), sort_keys=True)
                if seen.setdefault((purpose, position), proof) != proof:
                    out.append(f"position {position} of {purpose} is named by two credentials")
        return out


def compare(purpose: str, list_no: int, found: set[int], expected: set[int]) -> list[str]:
    where = f"{purpose}/{list_no}"
    return ([f"{where}: position {i} is revoked in the register and 0 in the list"
             for i in sorted(expected - found)]
            + [f"{where}: position {i} is 1 in the list and not revoked in the register"
               for i in sorted(found - expected)])


def read_register() -> Register:
    import psycopg2
    from app.db_login import db_login

    login = db_login()
    conn = psycopg2.connect(host=login["host"], dbname=login["database"], user=login["user"],
                            password=login["password"] or None)
    try:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        cur = conn.cursor()
        cur.execute("SELECT e.list_no, e.idx, e.subject_did, a.revoked_at IS NOT NULL "
                    "FROM credential_status_entries e LEFT JOIN agents a ON a.did = e.subject_did")
        reserved = cur.fetchall()
        cur.execute("SELECT raw_vc::text, revoked FROM credentials WHERE revoked IS TRUE AND raw_vc IS NOT NULL")
        credentials = [(json.loads(raw), revoked) for raw, revoked in cur.fetchall()]
        cur.execute("SELECT subject_did, raw_vc::text FROM vc_archive WHERE origin = 'issued' "
                    "AND archived_at >= (SELECT min(reserved_at) FROM credential_status_entries)")
        archived = []
        for subject, raw in cur.fetchall():
            vc = json.loads(raw)
            archived.append((subject, vc, "proof" in vc))
        cur.execute("SELECT agent_did, credential::text FROM skill_credentials WHERE issued_at >= "
                    "(SELECT min(reserved_at) FROM credential_status_entries WHERE service = 'moltguard')")
        archived += [(subject, json.loads(raw), True) for subject, raw in cur.fetchall()]
        cur.execute("SELECT r.id, r.list_no, r.idx, r.credential_id, c.revoked IS TRUE, "
                    "r.revoked_at < now() - interval '7 days' OR EXISTS (SELECT 1 FROM caep_events e "
                    "WHERE e.did = r.subject_did AND e.event_type = 'credential_revoked' "
                    "AND e.created_at >= r.revoked_at) "
                    "FROM credential_revocations r LEFT JOIN credentials c ON c.id = r.credential_id")
        return Register(reserved, credentials, archived, cur.fetchall())
    finally:
        conn.close()


def fetch(url: str) -> dict:
    import requests
    r = requests.get(url, timeout=20, headers={"Cache-Control": "no-cache"})
    r.raise_for_status()
    return r.json()


def live(get=fetch, register=read_register, wait: float = 3.0) -> list[str]:
    def once() -> list[str]:
        out = []
        did_document = get(f"{API}/.well-known/did.json")
        documents = {}
        lists = register().lists
        for purpose in PURPOSES:
            for n in range(1, lists + 1):
                documents[purpose, n] = get(f"{API}/status-lists/{purpose}/{n}")
        reg = register()
        now = datetime.datetime.now(datetime.timezone.utc)
        for (purpose, n), document in documents.items():
            out += list_problems(document, f"{API}/status-lists/{purpose}/{n}", purpose, did_document, now)
            out += compare(purpose, n, decode_positions(document["credentialSubject"]["encodedList"]),
                           reg.expected[purpose, n])
        return out + reg.problems()

    first = once()
    if not first:
        return []
    time.sleep(wait)
    second = set(once())
    return [p for p in first if p in second]


# ── the source ──────────────────────────────────────────────────────────────

def static_problems(source: str, name: str) -> list[str]:
    """Calls in one file that issue a credential without a status."""
    out = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if called in ISSUING_CALLS:
            given = next((k.value for k in node.keywords if k.arg == "credential_status"), None)
            if given is None or (isinstance(given, ast.Constant) and given.value is None):
                out.append(f"{name}:{node.lineno}: {called} without credential_status")
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        signs = [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call)
                 and (getattr(n.func, "attr", None) or getattr(n.func, "id", None)) == "dual_sign"]
        if signs and not any(isinstance(n, ast.Constant) and n.value == "credentialStatus"
                             for n in ast.walk(fn)):
            out.append(f"{name}:{signs[0]}: {fn.name} signs a credential without credentialStatus")
    return out


def static(root: pathlib.Path = ROOT) -> list[str]:
    out, calls = [], 0
    paths = list(root.glob("*.py"))
    for d in SOURCE_DIRS:
        paths += (root / d).rglob("*.py")
    for path in sorted(paths):
        rel = path.relative_to(root)
        if str(rel) in OVER_HTTP:
            continue
        source = path.read_text(encoding="utf-8")
        if not any(c in source for c in (*ISSUING_CALLS, "dual_sign")):
            continue
        calls += 1
        out += static_problems(source, str(rel))
    if not calls:
        raise LookupError("no file issues a credential; the call names have changed")
    return out


def main(argv: list[str]) -> int:
    try:
        problems = static() + ([] if "--static" in argv else live())
    except Exception as exc:  # noqa: BLE001 - whatever it was, nothing was compared
        print(f"UNREADABLE: {type(exc).__name__}: {str(exc)[:200]}")
        return 2
    for p in problems:
        print(f"  {p}")
    print(len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
