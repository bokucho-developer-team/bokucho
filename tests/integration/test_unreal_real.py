"""End-to-end checks against a real Unreal Engine game, which is only read."""

import os
from pathlib import Path

import pytest

from bokucho.engines.unreal import UnrealAdapter, UnrealGame
from bokucho.engines.unreal_locres import packed_locres, read_locres

GAME = os.environ.get("BOKUCHO_TEST_UNREAL", "")
LANGUAGE = os.environ.get("BOKUCHO_TEST_UNREAL_LANGUAGE", "en")

pytestmark = pytest.mark.skipif(
    not GAME, reason="set BOKUCHO_TEST_UNREAL to a real Unreal Engine game directory"
)


@pytest.fixture(scope="module")
def game():
    root = Path(GAME)
    if not root.is_dir():
        pytest.skip(f"BOKUCHO_TEST_UNREAL is not a directory: {root}")
    return UnrealGame(root)


def test_extraction_finds_text_with_unique_ids(game):
    units = UnrealAdapter(LANGUAGE).extract(game.root)
    assert units
    assert len({unit.id for unit in units}) == len(units)


def test_every_locres_reads_the_same_once_written_again(game):
    files = [file for cultures in game.locres().values() for file in cultures.values()]
    if not files:
        pytest.skip("the game keeps its text in its assets")
    for file in files:
        locres = read_locres(file.read())
        assert read_locres(packed_locres(locres)) == locres
