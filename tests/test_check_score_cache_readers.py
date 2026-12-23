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


def test_the_current_tree_passes():
    assert check.check_sources(check.load(_ROOT)) == []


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


def _api(scores, attestations):
    answers = {}
    for did, score, attestation in zip(check.PROBES, scores, attestations):
        answers[f"/skill/trust-score/{did}"] = score
        answers[f"/attestations/{did.split(':')[-1]}"] = attestation
    return lambda path: (200, answers[path]) if answers[path] else (429, None)


def test_the_live_probe_is_silent_when_both_routes_agree():
    assert check.check_live(_api([SCORED, WITHHELD], [_attest(SCORED), _attest(WITHHELD)])) == []


@pytest.mark.parametrize("changed", [
    {"value": -1.0}, {"grade": "F"}, {"withheld": None},
    {"expires_at": "2026-12-23T20:41:00+00:00"}])
def test_the_live_probe_finds_each_difference(changed):
    api = _api([SCORED, WITHHELD], [_attest(SCORED), _attest(WITHHELD, **changed)])
    assert len(check.check_live(api)) == 1


def test_the_answer_of_23_december_is_found():
    before = {"value": -1.0, "grade": "F", "expires_at": "2026-12-23T20:41:00+00:00"}
    assert len(check.check_live(_api([SCORED, WITHHELD], [_attest(SCORED), before]))) == 4


def test_a_probe_that_proves_nothing_is_not_green():
    with pytest.raises(check.Unreadable):
        check.check_live(_api([SCORED, SCORED], [_attest(SCORED), _attest(SCORED)]))
    with pytest.raises(check.Unreadable):
        check.check_live(_api([SCORED, None], [_attest(SCORED), _attest(WITHHELD)]))
