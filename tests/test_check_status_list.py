"""c-status-list-matches-register, with both probes: a list that agrees with the
register is silent, and each way it can disagree is a finding.

The lists come from app/status_list.py over a register in memory; the checker
decodes and verifies them with its own code. No database, no network.
"""
import asyncio
import copy
import datetime
import importlib.util
import json
import pathlib

import pytest
from nacl.signing import SigningKey

from app import status_list as sl
from app.foreign_proof.common import b58encode

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_status_list", ROOT / "scripts" / "check_status_list.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

KEY = SigningKey(bytes(range(32)))
VM = sl.VERIFICATION_METHOD
DID_DOCUMENT = {
    "id": sl.ISSUER_DID,
    "verificationMethod": [{
        "id": VM, "type": "Ed25519VerificationKey2020", "controller": sl.ISSUER_DID,
        "publicKeyMultibase": "z" + b58encode(b"\xed\x01" + KEY.verify_key.encode())}],
    "assertionMethod": [VM],
}
LIVE, REVOKED = "did:moltrust:" + "a" * 16, "did:moltrust:" + "b" * 16


def _signed(purpose, positions, now=None, key=KEY):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return sl.sign_eddsa_jcs_2022(sl.list_credential(purpose, 1, positions, now), key, sl._z(now))


def _credential(idx, **more):
    return {"credentialStatus": sl.entries(1, idx), "proof": {"proofValue": f"{idx:02x}"}, **more}


def _register(credentials=(), archived=()):
    return check.Register([(1, 0, LIVE, False), (1, 9, REVOKED, True)], credentials, archived)


def _run(lists, register=None):
    pages = {f"{check.API}/.well-known/did.json": DID_DOCUMENT}
    pages.update({sl.list_url(p, 1): doc for p, doc in lists.items()})
    return check.live(get=pages.__getitem__, register=lambda: register or _register(), wait=0)


def test_a_list_that_agrees_is_silent():
    reg = _register(credentials=[(_credential(131071), True), (_credential(0), False)],
                    archived=[(LIVE, _credential(0), True)])
    assert _run({"suspension": _signed("suspension", {9}),
                 "revocation": _signed("revocation", {131071})}, reg) == []


def test_a_revoked_did_missing_from_the_list_is_found():
    out = _run({"suspension": _signed("suspension", set()), "revocation": _signed("revocation", set())})
    assert out == ["suspension/1: position 9 is revoked in the register and 0 in the list"]


def test_a_live_position_set_in_the_list_is_found():
    out = _run({"suspension": _signed("suspension", {9, 0}), "revocation": _signed("revocation", set())})
    assert out == ["suspension/1: position 0 is 1 in the list and not revoked in the register"]


def test_a_revoked_credential_missing_from_the_list_is_found():
    out = _run({"suspension": _signed("suspension", {9}), "revocation": _signed("revocation", set())},
               _register(credentials=[(_credential(4), True)]))
    assert out == ["revocation/1: position 4 is revoked in the register and 0 in the list"]


def _changed(document, **subject):
    document = copy.deepcopy(document)
    document["credentialSubject"].update(subject)
    return document


@pytest.mark.parametrize("document, says", [
    (_changed(_signed("suspension", {9}), encodedList=sl.encode_list({9, 10})), "signature does not verify"),
    (_signed("suspension", {9}, key=SigningKey(bytes(32))), "signature does not verify"),
    (_signed("suspension", {9}, now=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)), "outside its validity period"),
    (_signed("revocation", {9}), "states purpose revocation"),
])
def test_a_list_a_stranger_would_refuse_is_found(document, says):
    out = _run({"suspension": document, "revocation": _signed("revocation", set())})
    assert any(says in p for p in out), out


def test_a_difference_that_is_gone_on_the_second_read_does_not_count():
    states = iter([set(), {9}])
    did, rev = DID_DOCUMENT, _signed("revocation", set())

    def get(url):
        if url.endswith("did.json"):
            return did
        return rev if "revocation" in url else _signed("suspension", next(states))
    assert check.live(get=get, register=_register, wait=0) == []


def test_the_register_itself_is_checked():
    out = _register(archived=[
        (LIVE, _credential(0), True),
        (LIVE, _credential(0, proof={"proofValue": "ff"}), True),   # same position again
        (REVOKED, _credential(0), True),                            # someone else's position
        (LIVE, {"proof": {}}, True),                                # signed, no status
        (LIVE, {"signatureStatus": "unsigned"}, False),             # a music record: no signature
    ]).problems()
    assert sum("named by two credentials" in p for p in out) == 2   # once per purpose
    assert sum("reserved for" in p for p in out) == 2
    assert sum("without a status" in p for p in out) == 1


def _with_revocations(*revocations):
    return check.Register([(1, 0, LIVE, False), (1, 9, REVOKED, True)], (), (), revocations)


def test_a_revocation_by_position_belongs_in_the_list():
    reg = _with_revocations((1, 1, 0, None, False, True))
    suspension = _signed("suspension", {9})
    assert _run({"suspension": suspension, "revocation": _signed("revocation", {0})}, reg) == []
    assert _run({"suspension": suspension, "revocation": _signed("revocation", set())}, reg) == [
        "revocation/1: position 0 is revoked in the register and 0 in the list"]


@pytest.mark.parametrize("revocation, says", [
    ((1, 1, 0, 5, True, True), None),
    ((1, None, None, 5, True, True), None),  # from before the lists
    ((1, 1, 4, None, False, True), "which nobody reserved"),
    ((1, 1, 0, 5, False, True), "not revoked any more"),
    ((1, 1, 0, None, False, False), "no event for the subject"),
])
def test_a_revocation_that_does_not_hold_is_found(revocation, says):
    out = _with_revocations(revocation).problems()
    assert (len(out) == 1 and says in out[0]) if says else out == []


def test_the_source_as_it_is_passes_and_finds_the_issuers():
    assert check.static(ROOT) == []


@pytest.mark.parametrize("source, n", [
    ("vc = issue_credential(did, 'T', {}, credential_status=await reserve(conn, did))", 0),
    ("vc = issue_credential(did, 'T', {})", 1),
    ("vc = credentials.issue_credential(did, 'T', {}, credential_status=None)", 1),
    ("def f(vc):\n    vc['credentialStatus'] = s\n    return dual_sign(vc, key)", 0),
    ("def f(vc):\n    return dual_sign(vc, key)", 1),
])
def test_an_issuer_without_status_is_found(source, n):
    source = source if source.startswith("def") else "async def f():\n    " + source
    assert len(check.static_problems(source, "x.py")) == n


# ── app/status_list.py without a database ───────────────────────────────────

class Conn:
    """Answers the statements reserve() sends."""

    def __init__(self, last=1, used=0, taken=()):
        self.last, self.used, self.taken, self.inserted = last, used, list(taken), []

    async def fetchval(self, sql, *args):
        if "max(list_no)" in sql:
            return self.last
        if "count(*)" in sql:
            return self.used
        if self.taken:
            self.taken.pop()
            return None
        self.inserted.append(args)
        return args[1]


def _reserve(conn):
    return asyncio.run(sl.reserve(conn, LIVE))


def test_the_entry_points_at_one_position_in_two_lists():
    conn = Conn()
    status = _reserve(conn)
    (list_no, idx, subject), = conn.inserted
    assert (list_no, subject) == (1, LIVE) and 0 <= idx < 131072
    assert [e["statusPurpose"] for e in status] == ["revocation", "suspension"]
    assert {sl.position_of({"credentialStatus": status}, p) for p in sl.PURPOSES} == {(1, idx)}


def test_a_taken_position_is_drawn_again_and_a_half_full_list_is_closed():
    assert _reserve(Conn(taken=[1, 1, 1]))
    conn = Conn(last=3, used=sl.LIST_FILL)
    assert _reserve(conn)[0]["statusListCredential"].endswith("/status-lists/revocation/4")
    conn = Conn(last=3, used=sl.LIST_FILL - 1)
    assert _reserve(conn)[0]["statusListCredential"].endswith("/status-lists/revocation/3")


def test_no_position_is_an_error_and_never_an_empty_status():
    with pytest.raises(sl.StatusUnavailable):
        _reserve(Conn(taken=[1] * sl.RESERVE_ATTEMPTS))
    with pytest.raises(sl.StatusUnavailable):
        asyncio.run(sl.reserve_from(None, LIVE))


def test_a_status_that_is_not_ours_is_no_position():
    other = {"type": "BitstringStatusListEntry", "statusPurpose": "revocation", "statusListIndex": "5",
             "statusListCredential": "https://example.org/status/1"}
    assert sl.position_of({"credentialStatus": other}, "revocation") is None
    assert sl.position_of({}, "revocation") is None
    with pytest.raises(ValueError):
        sl.position_of({"credentialStatus": sl.entries(1, 131072)}, "revocation")


def test_the_signature_is_reused_until_the_bits_change_or_it_is_an_hour_old(monkeypatch):
    revoked, start = set(), datetime.datetime(2026, 12, 23, 20, tzinfo=datetime.timezone.utc)

    async def positions(conn, purpose, list_no):
        return revoked

    monkeypatch.setattr(sl, "_signed", {})
    monkeypatch.setattr(sl, "set_positions", positions)
    monkeypatch.setattr("app.credentials.get_signing_key", lambda: KEY)

    def at(minutes):
        return asyncio.run(sl.current_list(Conn(), "suspension", 1, start + datetime.timedelta(minutes=minutes)))

    first = at(0)
    assert at(59) == first
    assert json.loads(at(60))["validFrom"] == "2026-12-23T21:00:00Z"
    revoked = {7}
    changed = json.loads(at(61))
    assert changed["validFrom"] == "2026-12-23T21:01:00Z"
    assert changed["validUntil"] == "2026-12-24T21:01:00Z"
    assert check.decode_positions(changed["credentialSubject"]["encodedList"]) == {7}
    assert check.signature_problem(changed, DID_DOCUMENT) is None


def test_a_list_that_does_not_exist_is_none():
    assert asyncio.run(sl.current_list(Conn(last=1), "suspension", 2)) is None
    assert asyncio.run(sl.current_list(Conn(), "message", 1)) is None
