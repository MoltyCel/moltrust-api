"""The judge of c-text-responses-name-charset: silent on the current code, red on each way to lose it."""
import importlib.util
import pathlib

import pytest
import yaml

from tests.test_text_charset import TEXT_ROUTES

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_charset", _ROOT / "scripts" / "check_text_charset.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

# The badge route as it was until 23.12.2026.
BEFORE = '''
@app.get("/sports/signals/badge/{provider_id}.svg")
async def signal_provider_badge(provider_id):
    return Response(content=svg, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=300"})
'''
REVOCATION = '''
def revalidated_response(request, body, media_type, headers=None):
    return Response(content=body, media_type=media_type, headers=headers)
'''


def modules(main, **others):
    out = {"app.main": check.Module("app.main", main)}
    for name, source in others.items():
        out[f"app.{name}"] = check.Module(f"app.{name}", source)
    return out


def test_the_current_tree_passes():
    assert check.problems(check.load(_ROOT)) == []


def test_every_text_route_is_asked():
    """A new text route needs an entry in tests/test_text_charset.py."""
    assert check.text_routes(check.load(_ROOT)) == sorted(TEXT_ROUTES)


def test_the_badge_before_the_fix_is_found():
    m = modules(BEFORE)
    assert check.problems(m) == ["app/main.py:4: image/svg+xml without charset=utf-8"]
    assert check.text_routes(m) == ["GET /sports/signals/badge/{provider_id}.svg"]


def test_a_type_handed_to_a_helper_is_judged_at_the_caller():
    main = ('from app.revocation import revalidated_response\n'
            '@app.get("/badge/{did}")\n'
            'async def badge(request):\n'
            '    return revalidated_response(request, b"", "image/svg+xml")\n')
    m = modules(main, revocation=REVOCATION)
    assert check.problems(m) == ["app/main.py:4: image/svg+xml without charset=utf-8"]
    assert check.text_routes(m) == ["GET /badge/{did}"]
    named = modules(main.replace("svg+xml", "svg+xml; charset=utf-8"), revocation=REVOCATION)
    assert check.problems(named) == []


@pytest.mark.parametrize("expression", [
    'Response(b"", media_type="image/svg+xml")',
    'Response(b"", media_type="application/xml")',
    'Response(b"", media_type="application/atom+xml; profile=x")',
    'Response(b"", media_type="text/plain; charset=iso-8859-1")',
    'Response(b"", headers={"Content-Type": "text/plain"})',
    'Response(b"", media_type="application/json" if a else "image/svg+xml")',
])
def test_a_text_type_without_utf8_is_red(expression):
    found = check.problems(modules(f"x = {expression}\n"))
    assert len(found) == 1 and "without charset=utf-8" in found[0]


@pytest.mark.parametrize("expression", [
    'Response(b"", media_type="image/svg+xml; charset=utf-8")',
    'Response(b"", media_type="text/csv")',  # Starlette adds it
    'Response(b"", media_type="text/plain; charset=UTF-8")',
    'Response(b"", headers={"content-type": "text/plain; charset=utf-8"})',
    'Response(b"", media_type="application/json")',
    'Response(b"", media_type="application/linkset+json; profile=\\"x\\"")',
    'Response(b"", media_type="image/png")',
    'Response(b"", media_type=None)',
    'send(url, headers={"Content-Type": content_type})',
])
def test_a_named_or_non_text_type_is_silent(expression):
    assert check.problems(modules(f"x = {expression}\n")) == []


def test_a_header_set_afterwards_and_a_response_class_are_read():
    source = ('def f(response):\n'
              '    response.headers["Content-Type"] = "text/html"\n'
              'class Svg(Response):\n'
              '    media_type = "image/svg+xml"\n')
    assert check.problems(modules(source)) == [
        "app/main.py:2: text/html without charset=utf-8",
        "app/main.py:4: image/svg+xml without charset=utf-8"]


def test_a_constant_is_followed_into_its_module():
    main = 'from app import kinds\nx = Response(b"", media_type=kinds.SVG)\n'
    assert check.problems(modules(main, kinds='SVG = "image/svg+xml"\n')) == [
        "app/main.py:2: image/svg+xml without charset=utf-8"]
    assert check.problems(modules(main, kinds='SVG = "image/svg+xml; charset=utf-8"\n')) == []


def test_a_type_the_source_does_not_say_is_a_problem():
    found = check.problems(modules('x = Response(b"", media_type=pick(a))\n'))
    assert found == ["app/main.py:1: media type cannot be read from the source (pick(a))"]


def test_live_reads_status_and_header():
    good = {p: (200, "text/html; charset=utf-8") for p in check.LIVE_PATHS}
    assert check.live_problems("https://x", lambda url: good[url[len("https://x"):]]) == []
    badge = check.LIVE_PATHS[-1]
    for answer, words in (((200, "image/svg+xml"), "without charset=utf-8"),
                          ((200, "text/html"), "without charset=utf-8"),
                          ((200, "application/json"), "expected a text type"),
                          ((404, "text/html; charset=utf-8"), "status 404")):
        answers = {**good, badge: answer}
        found = check.live_problems("https://x/", lambda url: answers[url[len("https://x"):]])
        assert len(found) == 1 and badge in found[0] and words in found[0]


def test_an_unreadable_source_or_api_is_exit_2(tmp_path, monkeypatch, capsys):
    assert check.main(["--root", str(tmp_path)]) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")

    def down(base):
        raise ConnectionRefusedError("refused")
    monkeypatch.setattr(check, "live_problems", down)
    assert check.main(["--live", "https://x"]) == 2
    assert capsys.readouterr().out.startswith("UNREADABLE")


def test_the_invariant_runs_this_check():
    inv = yaml.safe_load((_ROOT / "docs/invariants/c-text-responses-name-charset.yaml").read_text())
    assert "scripts/check_text_charset.py --live" in inv["abfrage"]["wert"]
    assert inv["erwartung"] == {"operator": "contains", "wert": "TEXT RESPONSES NAME UTF-8"}
