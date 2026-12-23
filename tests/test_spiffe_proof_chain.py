"""app/spiffe_proof.py: chain, bundle, keys and algorithms (ops FIX-ASVS-8), and
the judge of c-spiffe-svid-chains-to-bundle. No database, no API rig."""
import re
import shutil

import pytest
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

from app import spiffe_proof as sp
from scripts import check_spiffe_trust_bundles as check
from tests.svid_rig import CA, TRUST_DOMAIN, configure, make_svid, sign, sign_pkcs1v15

DID = "did:moltrust:0123456789abcdef"
URI = f"spiffe://{TRUST_DOMAIN}/w"
SECRET = "unit-secret"


def prove(key, svid, uri=URI, signer=sign):
    n = sp.issue_nonce(SECRET, uri, DID)
    return sp.verify_svid_proof(spiffe_uri=uri, did=DID, nonce=n, svid_pem=svid,
                                signature_b64=signer(key, sp.binding_message(uri, DID, n)), secret=SECRET)


@pytest.fixture
def ca(monkeypatch, tmp_path):
    ca = CA()
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [ca]})
    return ca


# --- accepted ----------------------------------------------------------------

@pytest.mark.parametrize("make_key", [
    lambda: ec.generate_private_key(ec.SECP256R1()),
    lambda: ec.generate_private_key(ec.SECP384R1()),
    lambda: rsa.generate_private_key(65537, 2048),
], ids=["p256", "p384", "rsa2048"])
def test_a_listed_key_under_the_configured_ca_is_accepted(make_key, ca):
    key, svid = make_svid(URI, make_key(), ca=ca)
    out = prove(key, svid)
    assert out["trust_root_sha256"] == sp._fingerprint(ca.cert)
    assert out["svid_sha256"] != out["trust_root_sha256"]


def test_a_chain_over_an_intermediate_is_accepted_and_names_the_root(ca):
    mid = CA(name="mid", parent=ca)
    key, svid = make_svid(URI, ca=mid)
    assert prove(key, svid + mid.pem)["trust_root_sha256"] == sp._fingerprint(ca.cert)
    with pytest.raises(sp.ChainInvalid):
        prove(key, svid)


def test_a_bundle_with_two_cas_accepts_both(monkeypatch, tmp_path):
    """CA rotation: the old and the new one stand side by side."""
    old, new = CA(name="old"), CA(name="new")
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [old, new]})
    for one in (old, new):
        assert prove(*make_svid(URI, ca=one))["trust_root_sha256"] == sp._fingerprint(one.cert)


# --- refused: chain ----------------------------------------------------------

def test_a_self_signed_svid_is_refused(ca):
    with pytest.raises(sp.ChainInvalid):
        prove(*make_svid(URI))


def test_a_self_made_ca_sent_along_is_no_bundle(ca):
    mine = CA()  # same name as the configured one, other key
    key, svid = make_svid(URI, ca=mine)
    with pytest.raises(sp.ChainInvalid):
        prove(key, svid + mine.pem)


def test_a_ca_of_another_trust_domain_does_not_vouch(monkeypatch, tmp_path):
    ours, theirs = CA(), CA("other.example", name="theirs")
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [ours], "other.example": [theirs]})
    with pytest.raises(sp.ChainInvalid):
        prove(*make_svid(URI, ca=theirs))


def test_an_svid_cannot_issue_an_svid(ca):
    key, svid = make_svid(URI, ca=ca)

    class Leaf:
        name = "test"
    Leaf.key = key
    k2, forged = make_svid(URI, ca=Leaf)
    with pytest.raises(sp.ChainInvalid):
        prove(k2, forged + svid)


def test_an_expired_ca_beside_a_valid_one_vouches_for_nothing(monkeypatch, tmp_path):
    """One CA is in force, so the SVID of the other one is the caller's to renew."""
    old, new = CA(name="old", days=1, start_days=-10), CA(name="new")
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [old, new]})
    with pytest.raises(sp.ChainInvalid):
        prove(*make_svid(URI, ca=old))
    assert prove(*make_svid(URI, ca=new))["trust_root_sha256"] == sp._fingerprint(new.cert)


@pytest.mark.parametrize("kw", [{"ca_flag": True}, {"key_usage": False}], ids=["is-a-ca", "no-key-usage"])
def test_a_certificate_that_is_no_leaf_is_refused(kw, ca):
    from tests import svid_rig
    key = ec.generate_private_key(ec.SECP256R1())
    cert = svid_rig._build(key=key, issuer_key=ca.key, subject="test", issuer=ca.name, uri=URI, days=1,
                           start_days=-1, ca=kw.get("ca_flag", False), key_usage=kw.get("key_usage", True))
    with pytest.raises(sp.ChainInvalid):
        prove(key, svid_rig.to_pem(cert))


def test_the_id_of_the_trust_domain_itself_is_refused(ca):
    uri = f"spiffe://{TRUST_DOMAIN}"
    with pytest.raises(sp.SpiffeProofError, match="no path"):
        prove(*make_svid(uri, ca=ca), uri=uri)


# --- refused: keys and algorithms ---------------------------------------------

@pytest.mark.parametrize("make_key", [
    lambda: ec.generate_private_key(ec.SECP224R1()),
    lambda: ec.generate_private_key(ec.SECP256K1()),
    lambda: ec.generate_private_key(ec.SECP521R1()),
    lambda: rsa.generate_private_key(65537, 1024),
    lambda: rsa.generate_private_key(3, 2048),
    ed25519.Ed25519PrivateKey.generate,
], ids=["p224", "secp256k1", "p521", "rsa1024", "rsa-e3", "ed25519"])
def test_a_key_off_the_list_is_refused(make_key, ca):
    with pytest.raises(sp.SpiffeProofError, match="svid key is not accepted"):
        prove(*make_svid(URI, make_key(), ca=ca))


def test_an_rsa_signature_with_pkcs1v15_is_refused(ca):
    key, svid = make_svid(URI, rsa.generate_private_key(65537, 2048), ca=ca)
    with pytest.raises(sp.SpiffeProofError, match="does not verify"):
        prove(key, svid, signer=sign_pkcs1v15)


# --- the bundle ----------------------------------------------------------------

def test_no_bundle_is_422(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, {})
    with pytest.raises(sp.TrustBundleMissing) as e:
        prove(*make_svid(URI))
    assert (e.value.status, e.value.code) == (422, "trust_bundle_missing")


@pytest.mark.parametrize("content", ["", "not a certificate"])
def test_a_broken_bundle_is_503(content, monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, {})
    (tmp_path / f"{TRUST_DOMAIN}.crt").write_text(content)
    with pytest.raises(sp.TrustBundleUnreadable) as e:
        prove(*make_svid(URI))
    assert e.value.status == 503


def test_a_bundle_holding_the_wrong_certificate_is_503(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, {})
    bundle = tmp_path / f"{TRUST_DOMAIN}.crt"
    for pem in (CA("other.example").pem, make_svid(URI)[1]):
        bundle.write_text(CA().pem + pem)
        with pytest.raises(sp.TrustBundleUnreadable):
            sp.load_bundle(TRUST_DOMAIN)


def test_a_broken_bundle_answers_with_an_id_and_logs_the_reason(monkeypatch, tmp_path, caplog):
    """The route sends str() of this error in its 503 (ops FIX-ASVS-13)."""
    configure(monkeypatch, tmp_path, {})
    (tmp_path / f"{TRUST_DOMAIN}.crt").write_text(CA().pem + make_svid(URI)[1])
    reason = "a certificate in it is not a CA"
    with pytest.raises(sp.TrustBundleUnreadable) as e:
        prove(*make_svid(URI))
    answer = str(e.value)
    assert reason not in answer
    error_id = re.fullmatch(rf"the trust bundle for {TRUST_DOMAIN} cannot be used\. "
                            r"Reference: (err_[0-9a-f]{16})", answer).group(1)
    (line,) = [r.getMessage() for r in caplog.records if error_id in r.getMessage()]
    assert reason in line
    # The operator's check still names the reason.
    assert check.check_bundles(tmp_path) == [f"{TRUST_DOMAIN}.crt: {reason}"]


@pytest.mark.parametrize("window", [{"days": 1, "start_days": -10}, {"days": 30, "start_days": 5}],
                         ids=["expired", "not-yet-valid"])
def test_a_bundle_without_a_ca_in_force_is_503(window, monkeypatch, tmp_path, caplog):
    """Whoever asks: the SVID of that CA and one that signed itself."""
    ca = CA(**window)
    configure(monkeypatch, tmp_path, {TRUST_DOMAIN: [ca]})
    for svid in (make_svid(URI, ca=ca), make_svid(URI)):
        caplog.clear()
        with pytest.raises(sp.TrustBundleUnreadable) as e:
            prove(*svid)
        assert (e.value.status, e.value.code) == (503, "trust_bundle_unreadable")
        error_id = re.search(r"Reference: (err_[0-9a-f]{16})$", str(e.value)).group(1)
        assert any(error_id in r.getMessage() and "no CA in it is valid" in r.getMessage()
                   for r in caplog.records)


@pytest.mark.parametrize("length", [251, 252, 255])
def test_a_long_trust_domain_without_a_bundle_is_422(length, monkeypatch, tmp_path):
    """From 252 characters on, the name with .crt is longer than a file name may be."""
    configure(monkeypatch, tmp_path, {})
    uri = f"spiffe://{'a' * length}/w"
    with pytest.raises(sp.TrustBundleMissing) as e:
        prove(*make_svid(uri), uri=uri)
    assert e.value.status == 422


def test_a_trust_domain_over_255_characters_is_403(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, {})
    uri = f"spiffe://{'a' * 256}/w"
    with pytest.raises(sp.SpiffeProofError, match="valid trust domain") as e:
        prove(*make_svid(uri), uri=uri)
    assert e.value.status == 403


def test_a_trust_domain_never_names_a_path():
    for name in ("../x", "a/b", "", ".hidden", "a.example\n", "A.example"):
        with pytest.raises(sp.SpiffeProofError, match="valid trust domain"):
            sp.load_bundle(name)


# --- scripts/check_spiffe_trust_bundles.py ---------------------------------------

def test_the_current_tree_is_silent(capsys):
    assert check.main() == 0
    assert capsys.readouterr().out.strip().endswith("SPIFFE BINDINGS CHAIN")


def test_the_check_finds_a_proof_that_skips_the_chain(monkeypatch):
    """The state before the fix: whatever certificate comes, its key is taken."""
    monkeypatch.setattr(sp, "verify_chain", lambda leaf, *a: leaf)
    found = "\n".join(check.check_behaviour())
    assert "signed itself" in found and "another CA" in found and "without a bundle" in found


def test_the_check_finds_the_wrong_side_being_blamed(monkeypatch):
    """The state before ops FIX-SPIFFE-BUNDLE-ABLAUF-1223, both cases."""
    monkeypatch.setattr(sp, "in_force", lambda *a: True)
    monkeypatch.setattr(sp.errno, "ENAMETOOLONG", -1)
    found = check.check_behaviour()
    assert [f.split(": ", 1)[1] for f in found] == [
        "403 svid_chain_invalid, expected 503 trust_bundle_unreadable",
        "503 trust_bundle_unreadable, expected 422 trust_bundle_missing"]


def test_the_check_leaves_the_bundle_directory_as_it_was():
    before = sp.BUNDLE_DIR
    check.check_behaviour()
    assert sp.BUNDLE_DIR == before


def test_the_check_reads_every_bundle(tmp_path):
    good = tmp_path / "good"
    good.mkdir()
    (good / ".gitkeep").write_text("")
    (good / "a.example.crt").write_text(CA("a.example").pem)
    assert check.check_bundles(good) == []
    bad = tmp_path / "bad"
    shutil.copytree(good, bad)
    (bad / "a.example.pem").write_text(CA("a.example").pem)
    (bad / "b.example.crt").write_text(CA("a.example").pem)
    (bad / "c.example.crt").write_text(CA("c.example", days=1, start_days=-10).pem)
    problems = check.check_bundles(bad)
    assert [p.split(":")[0] for p in problems] == ["a.example.pem", "b.example.crt", "c.example.crt"]
    assert check.check_bundles(tmp_path / "gone")


def test_the_check_finds_a_writer_past_the_proof():
    sql = 'await conn.execute("INSERT INTO spiffe_bindings (spiffe_uri) VALUES ($1)", u)'
    proved = f"async def bind(u):\n    p.verify_svid_proof(u)\n    {sql}\n"
    assert check.check_writers("app/x.py", proved) == []
    assert check.check_writers("app/x.py", proved.replace("verify_svid_proof", "check_nonce")) == [
        "app/x.py:3: writes spiffe_bindings without verify_svid_proof"]
