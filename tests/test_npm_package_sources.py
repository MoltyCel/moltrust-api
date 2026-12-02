"""NPM-META (ops, 13.11.2026): the `repository` field of every package whose
source lives in this repo names this repo and the directory that holds it.
@moltrust/mpp pointed at MoltyCel/moltrust-mpp (404) and the openclaw plugin at
MoltyCel/moltrust-openclaw-plugin (empty). The field takes effect with the next
publish, which is Lars' step; the file is the source for it.
"""
import json
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
PACKAGES = {
    "packages/mpp": "@moltrust/mpp",
    "packages/x402": "@moltrust/x402",
    "moltrust-openclaw-v2": "@moltrust/openclaw-plugin",
}


@pytest.mark.parametrize("directory,name", sorted(PACKAGES.items()))
def test_the_repository_field_names_this_repo_and_the_directory(directory, name):
    pkg = json.loads((REPO / directory / "package.json").read_text())
    assert pkg["name"] == name
    assert pkg["repository"]["url"] == "git+https://github.com/MoltyCel/moltrust-api.git"
    assert pkg["repository"]["directory"] == directory

