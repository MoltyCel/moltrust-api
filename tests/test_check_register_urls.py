"""The judge of c-register-url-leads-to-a-route: silent on the current code, red on each loss."""
import importlib.util
import json
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_register_urls", _ROOT / "scripts" / "check_register_urls.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

ROUTES = {"/identity/register-pop"}
GOOD = "https://api.moltrust.ch/identity/register-pop"


def test_silence_the_current_tree_passes(capsys):
    problems, in_app, in_card, in_packages = check.check_tree(_ROOT)
    assert problems == []
    assert in_app >= 6  # five denials of /trust/gate, one of /wallet
    assert in_card >= 2
    assert in_packages >= 4  # both 403 answers of packages/mpp, both invites
    assert check.main() == 0
    assert capsys.readouterr().out.splitlines()[-1] == "REGISTER URLS LEAD TO A ROUTE"


@pytest.mark.parametrize("source", [
    'def f():\n    return {"register_url": "%s"}\n' % GOOD,
    'URL = "%s"\ndef f():\n    return {"register_url": URL}\n' % GOOD,
    'URL = "%s"\ndef f(agent):\n    return {"register_url": URL if not agent else None}\n' % GOOD,
    'def f(w):\n    return {"register_url": f"%s?source={w}"}\n' % GOOD,
    'def f(body):\n    body["register_url"] = "%s"\n' % GOOD,
    'def f():\n    return dict(register_url="%s")\n' % GOOD,
])
def test_silence_an_address_with_a_route(source):
    assert check.check_source("app/x.py", source, ROUTES) == ([], 1)


@pytest.mark.parametrize("value", [
    '"https://api.moltrust.ch/identity/register-gone"',   # no such route
    '"https://api.moltrust.ch"',                          # the bare host answers 404
    '"https://moltrust.ch/identity/register-pop"',        # the right path on the website
    '"https://api.moltrust.ch.example/identity/register-pop"',
    'f"https://api.moltrust.ch/identity/{w}"',
    'settings.url',                                       # cannot be followed
    'UNKNOWN',
])
def test_an_address_without_a_route_is_found(value):
    problems, seen = check.check_source("app/x.py", f'def f(w):\n    return {{"register_url": {value}}}\n', ROUTES)
    assert seen == 1 and len(problems) == 1
    assert problems[0].startswith("app/x.py:2: register_url ")


def test_the_two_places_as_they_were_are_found():
    source = ('GATE_REGISTER_URL = "https://moltrust.ch/register"\n'
              'def gate():\n    return {"register_url": GATE_REGISTER_URL}\n'
              'def wallet(address, agent):\n'
              '    return {"register_url": f"https://moltrust.ch/register?wallet={address}" if not agent else None}\n')
    problems, seen = check.check_source("app/x.py", source, ROUTES)
    assert seen == 2
    assert [p.split(": ")[0] for p in problems] == ["app/x.py:3", "app/x.py:5", "app/x.py:1", "app/x.py:5"]


def test_the_page_is_found_under_any_field():
    problems, seen = check.check_source("app/x.py", 'HINT = "Register at www.moltrust.ch/register."\n', ROUTES)
    assert seen == 0 and len(problems) == 1 and "moltrust.ch/register" in problems[0]


def test_silence_other_addresses_are_not_the_page():
    source = ('A = "https://api.moltrust.ch/register"\n'
              'B = "https://moltrust.ch/register-of-agents"\n'
              'C = "https://moltrust.ch/developers.html"\n'
              '# https://moltrust.ch/register is gone\n')
    assert check.check_source("app/x.py", source, ROUTES) == ([], 0)


def test_only_a_post_route_of_the_app_counts():
    source = ('@app.get("/a")\ndef a(): ...\n'
              '@app.post("/b")\nasync def b(): ...\n'
              '@router.post("/c")\ndef c(): ...\n')
    import ast
    assert check.post_routes(ast.parse(source)) == {"/b"}


def test_the_agent_card_is_read_at_any_depth():
    card = {"skills": [{"x": {"register_endpoint": GOOD}}], "invite": {"register_url": "https://moltrust.ch/register"}}
    problems, seen = check.check_card(card, ROUTES)
    assert seen == 2 and len(problems) == 1 and "register_url" in problems[0]


GET_ROUTE = "/identity/register-challenge"
ANY = ROUTES | {GET_ROUTE}


@pytest.mark.parametrize("rel, source, count", [
    ("packages/m/index.js", "res.json({ register: '%s' });\n" % GOOD, 2),
    ("packages/m/index.js", "const R = '%s';\nres.json({\n  register: R,\n  x: 1 });\n" % GOOD, 2),
    ("packages/m/index.js", "// register: see below\n * register: the address\nasync function register(a) {}\n", 0),
    ("packages/m/index.js", "fetch(`${api}%s`);\n" % GET_ROUTE, 1),        # a GET route is an address too
    ("packages/m/index.d.ts", "export interface I { register_url: string; }\n", 0),
    ("packages/m/README.md", "`POST /identity/register-pop`. See moltrust.ch/developers.html\n", 1),
    ("packages/m/src/x.py", 'def f():\n    return {"register_url": "%s"}\n' % GOOD, 2),
])
def test_silence_a_package_with_a_route(rel, source, count):
    assert check.check_package_file(rel, source, ROUTES, ANY) == ([], count)


@pytest.mark.parametrize("rel, source", [
    ("packages/m/index.js", "res.json({ register: url() });\n"),
    ("packages/m/index.js", "res.json({ register: R });\n"),                # no such constant here
    ("packages/m/index.js", "res.json({ register: '%s?w=' + w });\n" % GOOD),
    ("packages/m/index.js", "res.json({ register_url: 'https://api.moltrust.ch' });\n"),
    ("packages/m/index.js", "res.json({ register: 'https://api.moltrust.ch%s' });\n" % GET_ROUTE),  # takes no POST
    ("packages/m/README.md", "Register at https://moltrust.ch/register\n"),
    ("packages/m/README.md", "Register at https://moltrust.ch/identity/register-pop\n"),
    ("packages/m/README.md", "`POST /identity/register-gone`\n"),
    ("packages/m/src/x.py", 'def f(s):\n    return {"register_url": s.url}\n'),
])
def test_a_package_address_without_a_route_is_found(rel, source):
    problems, seen = check.check_package_file(rel, source, ROUTES, ANY)
    assert len(problems) == 1 and seen >= 1
    assert problems[0].startswith(rel + ":")


def test_both_denials_of_mpp_1_0_5_are_found():
    source = ("res.json({\n  register: 'https://moltrust.ch/register'\n});\n"
              "res.json({\n  register: 'https://moltrust.ch/register?wallet=' + wallet\n});\n")
    problems, _ = check.check_package_file("packages/mpp/index.js", source, ROUTES, ANY)
    assert {p.split(": ")[0] for p in problems} == {"packages/mpp/index.js:2", "packages/mpp/index.js:5"}


def test_mpp_names_the_address_of_trust_gate():
    import ast
    names = check._constants(ast.parse((_ROOT / "app" / "main.py").read_text(encoding="utf-8")))
    js = (_ROOT / "packages" / "mpp" / "index.js").read_text(encoding="utf-8")
    values = [check._js_value(m[2], js) for m in check.JS_FIELD.finditer(js)]
    assert values == [names["REGISTER_URL"].value] * 2


def test_tests_and_changelogs_are_not_read(tmp_path):
    for rel in ("index.js", "README.md", "CHANGELOG.md", "test/a.test.js", "node_modules/x/index.js"):
        path = tmp_path / "packages" / "m" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    assert [p.name for p in check.package_files(tmp_path)] == ["README.md", "index.js"]


def _tree(tmp_path, source, card, package="fetch('/identity/register-pop')\n"):
    (tmp_path / "packages" / "m").mkdir(parents=True)
    (tmp_path / "packages" / "m" / "index.js").write_text(package, encoding="utf-8")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text(source, encoding="utf-8")
    (tmp_path / ".well-known").mkdir()
    (tmp_path / ".well-known" / "agent-card.json").write_text(card, encoding="utf-8")


@pytest.mark.parametrize("source, card", [
    ("x = 1\n", json.dumps({"register_url": GOOD})),                       # nothing in app/
    ('def f():\n    return {"register_url": "%s"}\n' % GOOD, "{}"),        # nothing in the card
    ("def f(:\n", "{}"),
    ("x = 1\n", "not json"),
])
def test_what_cannot_be_read_is_not_a_pass(tmp_path, monkeypatch, capsys, source, card):
    _tree(tmp_path, source, card)
    if source.startswith("def f(:"):  # only sources that mention registering are parsed
        (tmp_path / "app" / "x.py").write_text("# register\n" + source, encoding="utf-8")
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert check.main() == 2
    assert "UNREADABLE" in capsys.readouterr().out


def test_packages_without_any_address_are_not_a_pass(tmp_path, monkeypatch, capsys):
    app = '@app.post("/identity/register-pop")\ndef f():\n    return {"register_url": "%s"}\n' % GOOD
    card = json.dumps({"register_url": GOOD})
    _tree(tmp_path, app, card)
    monkeypatch.setattr(check, "ROOT", tmp_path)
    assert check.main() == 0
    (tmp_path / "packages" / "m" / "index.js").write_text("", encoding="utf-8")
    assert check.main() == 2
    assert "0 in packages/" in capsys.readouterr().out
