"""The judge of c-oauth-flows-bound: silent on the current code, red on each loss."""
import importlib.util
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_oauth", _ROOT / "scripts" / "check_oauth_flows_bound.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

STORE = (_ROOT / check.STORE).read_text(encoding="utf-8")

GOOD = '''
@app.get("/x/callback")
async def cb(request, code, state):
    if not code:
        raise HTTPException(400, "no code")
    try:
        flow = flows.claim(state, flows.cookie_from(request))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    await client.post("https://provider.example/token")

@app.get("/oauth/linkedin/start")
@app.get("/admin/oauth/linkedin/start")
async def start(request):
    _get_admin_session(request)
    return linkedin_oauth.start("ref")
'''


def test_the_current_tree_passes():
    assert check.check_tree(_ROOT) == []


def test_a_bound_flow_is_silent():
    assert check.check_routes(GOOD)[0] == []


@pytest.mark.parametrize("old, new, word", [
    ("flows.claim(state, flows.cookie_from(request))", "states.pop(state)", "no claim"),
    ("flows.claim(state, flows.cookie_from(request))", "flows.claim(state, state)", "cookie"),
    ("    if not code:", "    await client.post(code)\n    if not code:", "before the claim"),
    ("    _get_admin_session(request)\n", "", "not the first call"),
])
def test_each_loss_in_a_route_is_found(old, new, word):
    src = GOOD.replace(old, new)
    assert src != GOOD
    problems = check.check_routes(src)[0]
    assert problems and all(word in p for p in problems)


def test_a_store_without_the_member_check_is_found():
    src = STORE.replace("found = member_check(payload)", 'found = "ok"')
    assert src != STORE and check.check_store(src)


def test_a_second_writer_of_the_token_row_is_found():
    assert check.store_writers(check.STORE, STORE) == []
    src = STORE + '\n\ndef other(cur):\n    cur.execute("UPDATE linkedin_oauth SET token_enc = NULL")\n'
    assert len(check.store_writers(check.STORE, src)) == 1
    assert check.store_writers("app/x.py", 'q = "SELECT token_enc FROM linkedin_oauth"\n') == []


class R:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


@pytest.mark.parametrize("start, callback, problems", [
    (401, 403, 0), (200, 403, 1), (401, 401, 1), (200, 200, 2)])
def test_the_live_probe(start, callback, problems):
    asked = []

    def get(url):
        asked.append(url)
        if url.endswith("/oauth/linkedin/start"):
            return R(start)
        if url.endswith("/auth/github"):
            return R(200, {"redirect_url": "https://github.com/login/oauth/authorize?state=abc"})
        return R(callback)

    assert len(check.check_live("https://api.example", get)) == problems
    assert asked[-1].endswith("state=abc")


def test_a_switched_off_github_flow_is_not_a_problem():
    assert check.check_live("https://api.example", lambda url: R(
        401 if "linkedin" in url else 503)) == []
