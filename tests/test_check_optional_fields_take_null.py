"""scripts/check_optional_fields_take_null.py: trigger, silence and the repo itself.

Origin: five optional fields of POST /music/credential/issue refused null (ops
FIX-MUSIK-FELDER-1226). No database.
"""
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_optional_fields_take_null.py"
sys.path.insert(0, str(ROOT / "scripts"))
import check_optional_fields_take_null as c  # noqa: E402


def _model(field):
    return f"class Req(BaseModel):\n    name: str\n    {field}\n"


@pytest.mark.parametrize("field", [
    "genre: str = Field(default=None, max_length=64)",      # the shape before the fix
    "genre: str = Field(None, max_length=64)",
    "genre: str = None",
    "genre: str = pydantic.Field(default=None)",
    "genre: 'str' = None",
    "genre: list[str | None] = None",
    "genre: Union[str, int] = None",
    "genre: Annotated[str, Field(max_length=64)] = None",
])
def test_trigger(field):
    findings, seen = c.check_source("app/x.py", _model(field))
    assert seen == 1
    assert len(findings) == 1 and findings[0].startswith("app/x.py:3 Req.genre: "), findings


@pytest.mark.parametrize("field", [
    "genre: str | None = Field(default=None, max_length=64)",
    "genre: Optional[str] = Field(None, max_length=64)",
    "genre: typing.Optional[str] = None",
    "genre: 'str | None' = None",
    "genre: Union[str, None] = None",
    "genre: Literal['a', None] = None",
    "genre: Annotated[str | None, Field(max_length=64)] = None",
    "genre: Any = None",
])
def test_silence_on_a_type_that_admits_none(field):
    assert c.check_source("app/x.py", _model(field)) == ([], 1)


@pytest.mark.parametrize("field", [
    "genre: str",
    "genre: str = ''",
    "genre: str = Field(max_length=64)",
    "genre: str = Field(default='', description=None)",
    "genre: str = Field(..., max_length=64)",
])
def test_silence_on_a_field_without_the_default_none(field):
    assert c.check_source("app/x.py", _model(field)) == ([], 0)


def _run(root):
    return subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True)


def test_a_tree_without_any_such_field_is_not_green(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text("x = 1\n")
    assert _run(tmp_path).returncode == 2


def test_an_unreadable_file_is_not_green(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text("class (:\n")
    assert _run(tmp_path).returncode == 2


def test_the_repo_is_clean():
    r = _run(ROOT)
    assert r.returncode == 0, r.stdout
    assert r.stdout.strip().splitlines()[-1] == "0"
