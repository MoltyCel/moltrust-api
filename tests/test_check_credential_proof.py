"""c-credential-proof-is-standard, with both probes: silent on what the code
signs now, a finding on the format it signed before and on a broken signature.
No database, no network."""
import copy
import json
import pathlib

import pytest
from nacl.signing import SigningKey

from app.crypto.hybrid import dual_sign
from app.foreign_proof.common import b58encode
from scripts import check_credential_proof as check

ISSUER = "did:web:api.moltrust.ch"
VM = f"{ISSUER}#key-ed25519"
KEY = SigningKey(bytes(range(32)))
DID_DOCUMENT = {"assertionMethod": [VM], "verificationMethod": [
    {"id": VM, "publicKeyMultibase": "z" + b58encode(b"\xed\x01" + KEY.verify_key.encode())}]}
#: Signed with KEY by the code before the fix.
OLD = json.loads((pathlib.Path(__file__).parent / "vectors" / "pqc_w2_ed25519_default.json").read_text())


def _new():
    return dual_sign({k: v for k, v in copy.deepcopy(OLD).items() if k != "proof"}, KEY)


def _run(rows, capsys, did_document=DID_DOCUMENT):
    code = check.main(get=lambda url: did_document, archive=lambda: rows)
    return code, capsys.readouterr().out.strip().splitlines()


def test_silent_on_new_hybrid_and_unsigned_credentials(capsys):
    hybrid = {**OLD, "proof": [OLD["proof"], {"type": "DilithiumSignature2026"}]}
    unsigned = {k: v for k, v in OLD.items() if k != "proof"}
    assert _run([(1, _new()), (2, hybrid), (3, unsigned)], capsys) == (0, ["0"])


def test_silent_before_the_first_new_credential(capsys):
    assert _run([], capsys) == (0, ["0"])


def _changed():
    vc = _new()
    vc["credentialSubject"]["verified"] = "changed"
    return vc


@pytest.mark.parametrize("vc, says", [(OLD, "no eddsa-jcs-2022 proof"),
                                      (_changed(), "does not verify")])
def test_a_credential_a_stranger_refuses_is_found(vc, says, capsys):
    code, lines = _run([(7, _new()), (8, vc)], capsys)
    assert code == 1 and lines[-1] == "1"
    assert lines[0].strip().startswith("vc_archive 8:") and says in lines[0]


def test_another_key_in_the_published_document_is_found(capsys):
    other = copy.deepcopy(DID_DOCUMENT)
    other["verificationMethod"][0]["publicKeyMultibase"] = \
        "z" + b58encode(b"\xed\x01" + SigningKey(bytes(32)).verify_key.encode())
    assert _run([(1, _new())], capsys, other)[0] == 1


def test_code_that_signs_the_older_format_is_found():
    def before(document, key):
        return {**document, "proof": {
            "type": "Ed25519Signature2020", "verificationMethod": VM,
            "proofPurpose": "assertionMethod", "proofValue": key.sign(b"x").signature.hex()}}
    assert len(check.code_problems(before)) == 1
    assert check.code_problems() == []


#: An endorsement of 28.12.2026: standard proof, the endorsing agent as issuer.
AGENT_AS_ISSUER = json.loads((pathlib.Path(__file__).parent / "vectors" / "endorsements_before_1224.json")
                             .read_text())["eddsa-jcs-2022"]


def _endorsement():
    return dual_sign(check.endorsement(), KEY)


def test_silent_on_the_endorsements_of_before(capsys):
    assert _run([(1, AGENT_AS_ISSUER)], capsys) == (0, ["0"])
    assert _run([(3, _endorsement()), (2, AGENT_AS_ISSUER), (1, _new())], capsys) == (0, ["0"])


def test_an_agent_as_issuer_after_the_first_one_of_ours_is_found(capsys):
    code, lines = _run([(3, AGENT_AS_ISSUER), (2, _endorsement()), (1, AGENT_AS_ISSUER)], capsys)
    assert code == 1 and lines[-1] == "1"
    assert lines[0].strip().startswith("vc_archive 3: the issuer is not the DID")


def test_any_other_credential_needs_the_issuer_from_the_start(capsys):
    vc = {k: v for k, v in _new().items() if k != "proof"}
    code, lines = _run([(5, dual_sign({**vc, "issuer": "did:moltrust:0123456789abcdef"}, KEY))], capsys)
    assert code == 1 and "the issuer is not the DID" in lines[0]


def test_code_that_builds_an_endorsement_with_the_agent_as_issuer_is_found():
    def before():
        return {**check.endorsement(), "issuer": "did:moltrust:0000000000000001"}
    problems = check.code_problems(endorse=before)
    assert len(problems) == 1 and "endorsement" in problems[0]


def test_a_source_that_cannot_be_read_is_not_a_zero(capsys):
    def broken():
        raise OSError("no database")
    assert check.main(get=lambda url: DID_DOCUMENT, archive=broken) == 2
    assert "UNREADABLE" in capsys.readouterr().out
