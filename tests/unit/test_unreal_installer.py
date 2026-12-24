"""An Unreal Engine patch adds one ``_P.pak`` beside the game's archives and takes it away."""

from __future__ import annotations

import json
import shutil
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from bokucho.application.errors import InvalidProject
from bokucho.application.projects import CreateProjectRequest, create_project
from bokucho.application.release import build_patch
from bokucho.engines.unreal import UnrealAdapter
from bokucho.engines.unreal_locres import Locres, Text, packed_locres, read_locres
from bokucho.engines.unreal_pak import Pak
from bokucho.model import StringFile
from bokucho.patcher.__main__ import main
from bokucho.patcher.core import State, inspect
from bokucho.patcher.payload import read_patch
from bokucho.project import Project
from unreal_archives import KEY, hashed_pak, write_game

LOCRES = "MyGame/Content/Localization/Game/ja/Game.locres"
PATCH = "MyGame/Content/Paks/MyGame-Windows_0_P.pak"
TEXTS = [Text("UI", "Start", 11, "はじめる"), Text("UI", "Quit", 12, "やめる")]


def _snapshot(folder: Path) -> dict[Path, bytes]:
    return {
        path.relative_to(folder): path.read_bytes() for path in folder.rglob("*") if path.is_file()
    }


@pytest.fixture
def game(tmp_path: Path) -> Path:
    """A game with an encrypted archive."""
    pak = hashed_pak({LOCRES: packed_locres(Locres(1, TEXTS))}, KEY)
    return write_game(tmp_path / "game", {"MyGame-Windows.pak": pak}, KEY)


@pytest.fixture
def project(tmp_path: Path, game: Path) -> Project:
    project = create_project(
        CreateProjectRequest(tmp_path / "project", "story", "ja", "zh-Hant", "unreal")
    )
    engine = project.config.engine.model_copy(update={"game_path": str(game)})
    project.save_config(project.config.model_copy(update={"engine": engine}))
    units = UnrealAdapter("ja").extract(game)
    units[0].target = "開始"
    project.save_string_file(StringFile(source_file="Game", units=units), "Game.json")
    return Project.load(project.root)


def _built(project: Project) -> Path:
    stub = project.root.parent / "stub.exe"
    stub.write_bytes(b"MZ patcher")
    return build_patch(project, stub=stub).executable


def test_the_patch_overrides_the_games_text_and_restores_exact_bytes(
    tmp_path, game, project
) -> None:
    executable = _built(project)
    patch = read_patch(executable.read_bytes())
    assert patch.mount is not None
    with ZipFile(BytesIO(patch.mount)) as archive:
        assert sorted(archive.namelist()) == [PATCH, "mount.json"]
        assert json.loads(archive.read("mount.json"))["kind"] == "unreal"

    player = tmp_path / "玩家 copy"
    shutil.copytree(game, player)
    before = _snapshot(player)
    assert inspect(player, patch).state is State.ORIGINAL
    assert main([str(executable), "--apply", str(player)]) == 0
    assert inspect(player, patch).state is State.PATCHED
    pak = Pak(player / PATCH)
    assert read_locres(pak.read(LOCRES)).texts == [
        Text("UI", "Start", 11, "開始"), Text("UI", "Quit", 12, "やめる"),
    ]
    assert main([str(executable), "--apply", str(player)]) == 1

    # With the patch in place, the game's own text is still what is read.
    assert [unit.source for unit in UnrealAdapter("ja").extract(player)] == ["はじめる", "やめる"]

    assert main([str(executable), "--restore", str(player)]) == 0
    assert _snapshot(player) == before
    assert not (player / ".bokucho-backup").exists()


def test_another_version_of_the_game_is_refused(game, project) -> None:
    executable = _built(project)
    patch = read_patch(executable.read_bytes())
    archive = game / "MyGame" / "Content" / "Paks" / "MyGame-Windows.pak"
    archive.write_bytes(hashed_pak({LOCRES: packed_locres(Locres(1, TEXTS[:1]))}, KEY))
    before = _snapshot(game)
    assert inspect(game, patch).state is State.UNKNOWN
    assert main([str(executable), "--apply", str(game)]) == 1
    assert _snapshot(game) == before
    archive.unlink()
    assert inspect(game, patch).state is State.MISSING


def test_an_archive_of_the_same_name_is_kept(game, project) -> None:
    executable = _built(project)
    (game / PATCH).write_bytes(b"another mod")
    assert main([str(executable), "--apply", str(game)]) == 1
    assert (game / PATCH).read_bytes() == b"another mod"


def test_restore_keeps_an_archive_that_changed(game, project, capsys) -> None:
    executable = _built(project)
    assert main([str(executable), "--apply", str(game)]) == 0
    (game / PATCH).write_bytes(b"changed")
    assert main([str(executable), "--restore", str(game)]) == 0
    assert PATCH in capsys.readouterr().out
    assert (game / PATCH).read_bytes() == b"changed"


def test_a_game_with_signed_archives_is_not_patched(game, project) -> None:
    (game / "MyGame" / "Content" / "Paks" / "MyGame-Windows.sig").write_bytes(b"signature")
    with pytest.raises(InvalidProject, match="signed"):
        _built(project)


def test_a_release_with_nothing_translated_is_refused(project) -> None:
    string_file = project.load_string_files()[0]
    for unit in string_file.units:
        unit.target = ""
    project.save_string_file(string_file, "Game.json")
    with pytest.raises(InvalidProject, match="Nothing is translated"):
        _built(project)
