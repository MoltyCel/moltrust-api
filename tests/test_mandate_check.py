"""Mandate check core (ops MANDAT-CHECK-1209): register data against an AAE envelope.

Criterion 4 of the job: the output states differences and their source, never an
assessment. test_no_assessment_in_output walks every key and every string of the
response and fails on a conclusion field or wording.
"""
import base64
import datetime as dt
import json

import pytest

from app import mandate_check as mc

UID = "CHE-115.481.407"


def _vc(not_before="2026-10-01T00:00:00Z", not_after="2027-03-31T00:00:00Z", **constraints):
    return {
        "@context": ["https://www.w3.org/ns/credentials/v2", "https://moltrust.ch/contexts/aae/v1"],
        "type": ["VerifiableCredential", "AgentAuthorizationEnvelope"],
        "id": "urn:uuid:3f2b8c10-7c2e-4f1a-9b6d-1e2a3c4d5e6f",
        "issuer": "did:moltrust:registry",
        "validFrom": not_before,
        "credentialSubject": {"id": "did:example:agent", "aae": {
            "mandate": {"actions": ["pay"], "purpose": "test", "principal_did": "did:example:p"},
            "constraints": constraints or {"max_transaction_value": {"value": 500, "currency": "CHF", "required": True}},
            "validity": {"not_before": not_before, "not_after": not_after},
        }},
    }


def _jws(vc: dict) -> str:
    b = lambda o: base64.urlsafe_b64encode(json.dumps(o).encode()).rstrip(b"=").decode()
    return f"{b({'alg': 'EdDSA', 'typ': 'aae+jws', 'kid': 'did:moltrust:registry#key-1'})}.{b(vc)}.c2ln"


def _rec(persons=None, status="active", status_since=None):
    return mc.RegisterRecord(
        source="zefix", company_id=UID, name="Example GmbH", status=status,
        status_since=status_since, status_ref="SHAB 1 vom 01.01.2027",
        url="https://www.zefix.ch/ZefixREST/api/v1/firm/1.json",
        retrieved_at="2026-12-10T17:00:00Z", persons=persons or [])


def _p(name, signature="single", entered=None, removed=None):
    return mc.RegisterPerson(name=name, signature=signature,
                             signature_text={"single": "mit Einzelunterschrift",
                                             "collective_2": "mit Kollektivunterschrift zu zweien",
                                             "none": "ohne Zeichnungsberechtigung"}.get(signature, "?"),
                             entered=entered, entered_ref="SHAB 1005000000 vom 28.09.2026",
                             removed=removed)


# --- identifiers ---------------------------------------------------------------

def test_che_uid_normalised_and_checked():
    assert mc.parse_company_id("CHE115481407") == ("zefix", UID)
    assert mc.parse_company_id("che-115.481.407") == ("zefix", UID)
    with pytest.raises(ValueError):
        mc.parse_company_id("CHE-115.481.408")


def test_hr_de_identifier():
    assert mc.parse_company_id("HRB 12345 B, Charlottenburg") == (
        "handelsregister", "HRB 12345 B Amtsgericht Charlottenburg")
    with pytest.raises(ValueError):
        mc.parse_company_id("12345")


# --- envelope forms --------------------------------------------------------------

def test_envelope_forms():
    vc = _vc()
    assert mc.parse_envelope(_jws(vc)).signature_count == 1
    assert mc.parse_envelope({"payload": vc, "signatures": [{}, {}]}).signature_count == 2
    assert mc.parse_envelope(vc).signature_count is None
    with pytest.raises(mc.EnvelopeError):
        mc.parse_envelope({"credentialSubject": {}})
    with pytest.raises(mc.EnvelopeError):
        mc.parse_envelope("a.b")


# --- comparisons -------------------------------------------------------------

def codes(result):
    return sorted(d["code"] for d in result["deviations"])


def test_no_deviation_for_single_signatory_entered_before_start():
    rec = _rec([_p("Anna Muster", entered=dt.date(2025, 11, 10))])
    r = mc.compare(rec, mc.parse_envelope(_jws(_vc())), "Muster Anna")
    assert codes(r) == []


def test_signatory_entered_after_envelope_start():
    rec = _rec([_p("Anna Muster", entered=dt.date(2026, 9, 28))])
    r = mc.compare(rec, mc.parse_envelope(_jws(_vc(not_before="2026-09-01T00:00:00Z"))), "Anna Muster")
    assert codes(r) == ["signatory_entered_after_start"]
    d = r["deviations"][0]
    assert d["register"]["value"] == {"entered": "2026-09-28"}
    assert d["register"]["reference"] == "SHAB 1005000000 vom 28.09.2026"
    assert d["envelope"]["path"] == "credentialSubject.aae.validity.not_before"


def test_collective_signature_against_one_jws_signature():
    rec = _rec([_p("Anna Muster", "collective_2", entered=dt.date(2020, 1, 1))])
    r = mc.compare(rec, mc.parse_envelope(_jws(_vc())), "Anna Muster")
    assert codes(r) == ["signature_count"]
    two = mc.parse_envelope({"payload": _vc(), "signatures": [{}, {}]})
    assert codes(mc.compare(rec, two, "Anna Muster")) == []


def test_unknown_signatory_and_removed_and_without_signature():
    rec = _rec([_p("Anna Muster", entered=dt.date(2020, 1, 1), removed=dt.date(2026, 12, 1)),
                _p("Bert Beispiel", "none", entered=dt.date(2020, 1, 1))])
    env = mc.parse_envelope(_jws(_vc()))
    assert codes(mc.compare(rec, env, "Carla Niemand")) == ["signatory_not_in_register"]
    assert codes(mc.compare(rec, env, "Anna Muster")) == ["signatory_removed"]
    assert codes(mc.compare(rec, env, "Bert Beispiel")) == ["signatory_without_signature"]


def test_company_deleted_inside_validity():
    rec = _rec(status="deleted", status_since=dt.date(2027, 1, 1))
    r = mc.compare(rec, mc.parse_envelope(_jws(_vc())), None)
    assert codes(r) == ["company_deleted"]
    later = _rec(status="deleted", status_since=dt.date(2027, 6, 1))
    assert codes(mc.compare(later, mc.parse_envelope(_jws(_vc())), None)) == []


def test_missing_inputs_are_unresolved_not_deviations():
    r = mc.compare(_rec(), mc.parse_envelope(_jws(_vc())), None)
    assert codes(r) == []
    fields = {u["field"] for u in r["unresolved"]}
    assert {"signatory", "mandate.principal_did"} <= fields


def test_max_transaction_value_is_listed_not_compared():
    r = mc.compare(_rec(), mc.parse_envelope(_jws(_vc())), None)
    paths = [n["path"] for n in r["not_comparable"]]
    assert "credentialSubject.aae.constraints.max_transaction_value" in paths
    assert all(d["field"] != "max_transaction_value" for d in r["deviations"])


# --- criterion 4: no assessment in the output ------------------------------------

# Keys a conclusion would live in, and words that state one. Negative case below
# proves the scan fires; the real responses must pass it.
FORBIDDEN_KEYS = {"verdict", "valid", "is_valid", "assessment", "bewertung", "legal",
                  "risk", "risk_level", "compliant", "allowed", "decision", "result",
                  "recommendation", "severity", "status_ok", "ok", "pass", "passed"}
FORBIDDEN_WORDS = ("invalid", "valid", "unauthori", "authorised", "authorized", "illegal",
                   "legal", "unlawful", "void", "compliant", "violation", "breach",
                   "gültig", "ungültig", "unwirksam", "wirksam", "rechtswidrig",
                   "zulässig", "unzulässig", "deny", "allow", "permit", "risk", "fraud",
                   "should", "must", "recommend")


_IDENTIFIER_KEYS = (".url", ".path", ".field", ".code", ".company_id", ".id", ".form",
                    ".source", ".retrieved_at", ".status")


def _walk(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield ("key", f"{path}.{k}", k)
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _walk(v, f"{path}[{i}]")
    elif isinstance(o, str):
        yield ("str", path, o)


def assessment_findings(resp: dict) -> list[str]:
    out = []
    for kind, path, val in _walk(resp):
        if kind == "key" and val.lower() in FORBIDDEN_KEYS:
            out.append(f"key {path}")
        # Identifiers (URLs, envelope paths such as "validity.not_before", codes)
        # come from fixed vocabularies, not from wording; echoed envelope values
        # are the caller's input. Everything else this endpoint writes is scanned.
        if kind == "str" and not path.endswith(_IDENTIFIER_KEYS) and ".value" not in path \
                and "envelope_value" not in path:
            low = val.lower()
            out += [f"{path}: {w}" for w in FORBIDDEN_WORDS if w in low]
    return out


def _all_responses():
    env1 = mc.parse_envelope(_jws(_vc(not_before="2026-09-01T00:00:00Z")))
    env2 = mc.parse_envelope(_vc())
    recs = [
        _rec([_p("Anna Muster", "collective_2", entered=dt.date(2026, 9, 28), removed=dt.date(2026, 12, 1)),
              _p("Bert Beispiel", "none"), _p("Cem Fall", "unknown")]),
        _rec(status="deleted", status_since=dt.date(2026, 10, 1)),
        _rec(status="in_liquidation"),
        _rec(status="unknown"),
    ]
    for rec in recs:
        for env in (env1, env2):
            for who in (None, "Anna Muster", "Bert Beispiel", "Cem Fall", "Niemand"):
                yield mc.build_response(UID, rec, env, mc.compare(rec, env, who))


def test_no_assessment_in_output():
    n = 0
    for resp in _all_responses():
        n += 1
        assert assessment_findings(resp) == [], resp
    assert n == 40
    # every deviation exercised at least once by the sweep above
    seen = {d["code"] for r in _all_responses() for d in r["deviations"]}
    assert seen >= {"signatory_entered_after_start", "signature_count", "signatory_removed",
                    "signatory_without_signature", "signatory_not_in_register",
                    "company_deleted", "company_in_liquidation"}


def test_assessment_scan_fires_on_a_conclusion():
    """Negative case: the scan must catch a conclusion field and conclusion wording."""
    resp = mc.build_response(UID, _rec(), mc.parse_envelope(_vc()),
                             mc.compare(_rec(), mc.parse_envelope(_vc()), None))
    assert assessment_findings(resp) == []
    assert assessment_findings({**resp, "verdict": "x"}) == ["key .verdict"]
    bad = {**resp, "notice": "The mandate is invalid."}
    assert any("invalid" in f for f in assessment_findings(bad))
    assert assessment_findings({"deviations": [{"note": "nicht zulässig"}]})


def test_deviation_shape_is_fixed():
    resp = next(r for r in _all_responses() if r["deviations"])
    for d in resp["deviations"]:
        assert set(d) == {"code", "field", "envelope", "register"}
        assert set(d["envelope"]) == {"path", "value"}
        assert set(d["register"]) == {"value", "source", "url", "reference", "retrieved_at"}
        assert d["register"]["source"] in ("zefix", "handelsregister")
        assert d["register"]["reference"]
