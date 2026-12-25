"""The judge of c-score-cache-read-through: silent on the current code, red on each raw read."""
import importlib.util
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_cache", _ROOT / "scripts" / "check_score_cache_readers.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

# The two reads as they were until 23.12.2026.
SPIFFE_BEFORE = '''
async def spiffe_lookup(request, spiffe_uri):
    cached = await conn.fetchrow(
        "SELECT score FROM trust_score_cache WHERE did = $1", did
    )
'''
ATTESTATION_BEFORE = '''
async def get_attestation(attestation_id, did=None):
    row = await conn.fetchrow(
        "SELECT did, score, computed_at FROM trust_score_cache WHERE did = $1",
        target_did
    )
'''


# The two fallbacks as they were until ops DEFEKT-SCORE-NULL-1223.
PAYMENT_BEFORE = '''
async def x402_verify(request, did):
    score_data = await compute_phase2_score(did, conn)
    trust_score = score_data.get("score", 0.0) or 0.0
'''
CARD_BEFORE = '''
async def a2a_trust_card(request, did):
    phase2 = await compute_phase2_score(did, conn)
    trust_score = round(float(phase2["score"] or 0), 2)
'''


def test_the_current_tree_passes():
    sources = check.load(_ROOT)
    assert check.check_sources(sources) == []
    assert check.check_fallbacks(sources) == []


@pytest.mark.parametrize("source, where", [
    (PAYMENT_BEFORE, "x402_verify"), (CARD_BEFORE, "a2a_trust_card")])
def test_the_fallbacks_before_the_fix_are_found(source, where):
    problems = check.check_fallbacks({"app/main.py": source}, allowed={})
    assert len(problems) == 1
    assert problems[0].startswith("app/main.py:4 " + where)


@pytest.mark.parametrize("code", [
    'r["score"] or 0', 'r.get("score") or 0.0', 'r.get("score", 0.0)', 'r.get("trust_score", 50)',
    "score or 0", "trust_score or 0.0", 'float(r["score"] or 0)', '(r["score"] or 0) >= 50',
    'r["score"] if r["score"] is not None else 0', '0 if r["score"] is None else r["score"]',
])
def test_a_number_for_a_missing_score_is_found(code):
    assert check.number_fallbacks(f"def f(r, score, trust_score):\n    return {code}\n") == [("f", 2)]


@pytest.mark.parametrize("code", [
    'r["score"]', 'r.get("score")', 'r.get("score", None)', 'r["score"] or None',
    'None if r["score"] is None else round(r["score"], 2)',
    'r["score"] if r["score"] is not None else None',
    'r["propagated_score"] or 0', 'r.get("endorser_count", 0)', 'r["score"] is None or r["score"] < 0',
    'r["score"] or False',
])
def test_any_other_expression_is_silent(code):
    assert check.number_fallbacks(f"def f(r):\n    return {code}\n") == []


def test_the_allowed_fallbacks_are_held_to_the_code():
    source = {"app/x.py": 'def f(r):\n    return r["score"] or 0\n'}
    assert check.check_fallbacks(source, allowed={("app/x.py", "f"): "why"}) == []
    assert len(check.check_fallbacks(source, allowed={("app/x.py", "g"): "why"})) == 2
    assert all(reason.strip() for reason in check.FALLBACKS.values())


@pytest.mark.parametrize("source, where", [
    (SPIFFE_BEFORE, "spiffe_lookup"), (ATTESTATION_BEFORE, "get_attestation")])
def test_the_routes_before_the_fix_are_found(source, where):
    problems = check.check_sources({"app/main.py": source}, exceptions={})
    assert len(problems) == 1
    assert problems[0].startswith("app/main.py:4 " + where)


@pytest.mark.parametrize("sql", [
    "SELECT score FROM trust_score_cache WHERE did = $1",
    "select c.score from public.trust_score_cache c",
    "SELECT * FROM trust_score_cache",
    "SELECT a.did, c.score FROM agents a\n LEFT JOIN trust_score_cache c ON c.did = a.did",
    "SELECT AVG(score) FROM trust_score_cache",
    # One of the two conditions is not enough.
    "SELECT score FROM trust_score_cache WHERE score >= 0",
    "SELECT score FROM trust_score_cache WHERE cache_valid_until > NOW()",
    # Lets a withheld score or an expired row through.
    "SELECT score FROM trust_score_cache WHERE score >= -1 AND cache_valid_until > NOW()",
    "SELECT score FROM trust_score_cache WHERE score >= 0 AND cache_valid_until < NOW()",
    "WITH s AS (SELECT did, score FROM trust_score_cache) SELECT did FROM s",
])
def test_a_raw_read_is_found(sql):
    assert check.reads_raw(sql)


@pytest.mark.parametrize("sql", [
    "SELECT did, score FROM trust_score_cache WHERE score >= 0 AND cache_valid_until > NOW() LIMIT 5",
    "SELECT score FROM trust_score_cache WHERE did = $1 AND score >= 0.0 AND cache_valid_until > $2",
    "SELECT 1 FROM trust_score_cache WHERE did = $1",
    "SELECT count(*) FROM trust_score_cache WHERE did = $1",
    "SELECT computed_at, cache_valid_until FROM trust_score_cache WHERE did = $1",
    "SELECT propagated_score FROM trust_score_cache",
    "DELETE FROM trust_score_cache WHERE did = $1",
    "SELECT base_score AS score FROM swarm_seeds WHERE did = $1",
])
def test_anything_else_is_silent(sql):
    assert not check.reads_raw(sql)


@pytest.mark.parametrize("body", [
    '"SELECT score " "FROM trust_score_cache"',
    '"SELECT score FROM trust_score_cache WHERE did = " + mark',
    'f"SELECT score FROM trust_score_cache WHERE did IN ({marks})"',
])
def test_a_statement_put_together_is_read(body):
    assert check.raw_reads(f"def f():\n    return run({body})\n") == [("f", 2)]


def test_a_constant_outside_a_function_is_read_and_a_docstring_is_not():
    assert check.raw_reads('SQL = "SELECT score FROM trust_score_cache"\n') == [("<module>", 1)]
    assert check.raw_reads('def f():\n    """SELECT score FROM trust_score_cache"""\n') == []


def test_the_exceptions_are_held_to_the_code():
    source = {"app/x.py": 'def f():\n    run("SELECT score FROM trust_score_cache")\n'}
    assert check.check_sources(source, exceptions={("app/x.py", "f"): "why"}) == []
    assert len(check.check_sources(source, exceptions={("app/x.py", "g"): "why"})) == 2
    assert all(reason.strip() for reason in check.EXCEPTIONS.values())


def test_the_deployed_app_has_no_explorer_route():
    """The reason given for app/explorer/routes.py in EXCEPTIONS."""
    from app.main import app
    paths = [getattr(r, "path", "") for r in app.routes]
    assert len(paths) > 100
    assert not [p for p in paths if p.startswith("/explorer")]


SCORED = {"trust_score": 85.0, "withheld": False, "cache_valid_until": "2026-12-23T20:00:00+00:00"}
WITHHELD = {**SCORED, "trust_score": None, "withheld": True}


def _attest(score, **changed):
    return {"value": score["trust_score"], "withheld": score["withheld"],
            "grade": "N/A" if score["withheld"] else "A",
            "expires_at": score["cache_valid_until"], **changed}


def _api(scores, attestations, payment=None, trust=None):
    """payment and trust change the answer for the last DID on the two other routes."""
    answers = {}
    for did, score, attestation in zip(check.PROBES, scores, attestations):
        answers[f"/skill/trust-score/{did}"] = score
        answers[f"/attestations/{did.split(':')[-1]}"] = attestation
        value, withheld = (score["trust_score"], score["withheld"]) if score else (None, None)
        last = did == check.PROBES[-1]
        answers[f"/x402/verify?did={did}"] = {
            "trust_score": value, "withheld": withheld, **(payment or {} if last else {})}
        answers[f"/a2a/agent-card/{did}"] = {"trust": {
            "score": None if value is None else round(value, 2), "withheld": withheld,
            **(trust or {} if last else {})}}
    return lambda path: (200, answers[path]) if answers[path] else (429, None)


def test_the_live_probe_is_silent_when_both_routes_agree():
    assert check.check_live(_api([SCORED, WITHHELD], [_attest(SCORED), _attest(WITHHELD)])) == []
    # The card rounds, the score route does not.
    long = {**SCORED, "trust_score": 62.4857}
    assert check.check_live(_api([long, WITHHELD], [_attest(long), _attest(WITHHELD)])) == []


@pytest.mark.parametrize("changed", [
    {"value": -1.0}, {"grade": "F"}, {"withheld": None},
    {"expires_at": "2026-12-23T20:41:00+00:00"}])
def test_the_live_probe_finds_each_difference(changed):
    api = _api([SCORED, WITHHELD], [_attest(SCORED), _attest(WITHHELD, **changed)])
    assert len(check.check_live(api)) == 1


@pytest.mark.parametrize("changed", [
    {"payment": {"trust_score": 0.0}}, {"payment": {"withheld": None}},
    {"trust": {"score": 0.0}}, {"trust": {"withheld": None}}])
def test_the_live_probe_finds_a_zero_for_a_withheld_score(changed):
    api = _api([SCORED, WITHHELD], [_attest(SCORED), _attest(WITHHELD)], **changed)
    assert len(check.check_live(api)) == 1


def test_the_answer_of_23_december_is_found():
    before = {"value": -1.0, "grade": "F", "expires_at": "2026-12-23T20:41:00+00:00"}
    assert len(check.check_live(_api([SCORED, WITHHELD], [_attest(SCORED), before]))) == 4


def test_a_probe_that_proves_nothing_is_not_green():
    with pytest.raises(check.Unreadable):
        check.check_live(_api([SCORED, SCORED], [_attest(SCORED), _attest(SCORED)]))
    with pytest.raises(check.Unreadable):
        check.check_live(_api([SCORED, None], [_attest(SCORED), _attest(WITHHELD)]))
