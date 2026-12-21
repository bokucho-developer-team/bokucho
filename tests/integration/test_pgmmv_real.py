"""End-to-end checks against a real Pixel Game Maker MV game."""

import os
from pathlib import Path

import pytest

from bokucho.engines import pgmmv_crypto
from bokucho.engines.pgmmv import PROJECT, PgmmvAdapter, game_root, resource_key

GAME = os.environ.get("BOKUCHO_TEST_PGMMV", "")

pytestmark = pytest.mark.skipif(
    not GAME, reason="set BOKUCHO_TEST_PGMMV to a real Pixel Game Maker MV game directory"
)


@pytest.fixture(scope="module")
def game():
    root = Path(GAME)
    if not root.is_dir():
        pytest.skip(f"BOKUCHO_TEST_PGMMV is not a directory: {root}")
    return game_root(root)


def test_extraction_finds_text_with_unique_ids(game):
    units = PgmmvAdapter().extract(game)
    assert units
    assert len({unit.id for unit in units}) == len(units)


def test_re_encrypting_project_json_gives_back_the_games_bytes(game):
    data = (game / PROJECT).read_bytes()
    if not pgmmv_crypto.is_encrypted(data):
        pytest.skip("this game keeps project.json in the clear")
    key = resource_key(game)
    assert pgmmv_crypto.encrypt(pgmmv_crypto.decrypt(data, key), key) == data
