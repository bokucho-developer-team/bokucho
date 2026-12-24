"""Releasing a Pixel Game Maker MV game: a recipe the player's patcher compiles in place."""

from __future__ import annotations

import io
import json
import shutil
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from bokucho.application import proxy_font, rgss_font
from bokucho.application.assets import save_image_units
from bokucho.application.errors import InvalidProject, ReleaseBlocked
from bokucho.application.projects import extract_text, resolve_game_root, unpack_game_images
from bokucho.application.release import release_patcher
from bokucho.engines import pgmmv_crypto
from bokucho.engines.pgmmv import IMAGES, INFO, PROJECT
from bokucho.infrastructure.factories import make_engine_adapter
from bokucho.model import StringFile, TextUnit
from bokucho.patcher import core
from bokucho.patcher.__main__ import main
from bokucho.patcher.payload import patch_executable, read_patch
from bokucho.project import Project

FONT = "Resources/fonts/Maru.ttf"
GAME = {
    "gameInformation": {"mainLanguage": "ja_JP"},
    "fontList": [
        {"id": 1, "folder": False, "imageFontFlag": True, "fontName": ""},
        {"id": 2, "folder": False, "imageFontFlag": False, "fontName": "Maru"},
    ],
    "textList": [
        {"id": 2, "fontId": 2, "text": {"ja_JP": "Hello\nthere"}, "folder": False},
        {"id": 3, "fontId": 1, "text": {"ja_JP": "Score"}, "folder": False},
    ],
}


def _texts(path: Path) -> list[str]:
    project = json.loads(pgmmv_crypto.decrypt(path.read_bytes(), b"GameResourceKey17"))
    return [entry["text"]["ja_JP"] for entry in project["textList"]]


def _square_font(path: Path, family: str, characters: str) -> None:
    glyphs = [".notdef", *(f"u{ord(c):04X}" for c in characters)]
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((0, 800))
    pen.lineTo((800, 800))
    pen.lineTo((800, 0))
    pen.closePath()
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(glyphs)
    builder.setupCharacterMap({ord(c): f"u{ord(c):04X}" for c in characters})
    builder.setupGlyf({glyph: pen.glyph() for glyph in glyphs})
    builder.setupHorizontalMetrics({glyph: (1000, 0) for glyph in glyphs})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": family, "styleName": "Regular"})
    builder.setupOS2()
    builder.setupPost()
    path.parent.mkdir(parents=True, exist_ok=True)
    builder.save(str(path))


@pytest.fixture
def released(tmp_path, new_project, monkeypatch, pgmmv_game):
    """A game whose Maru font maps 日本, a donor mapping 日本檔, and the game's patch."""
    game = pgmmv_game(tmp_path / "game", GAME)
    _square_font(game / FONT, "Maru", "日本")
    _square_font(tmp_path / "donors" / "n.ttf", "Noto Sans TC", "日本檔")
    monkeypatch.setattr(rgss_font, "donor_dirs", lambda: [tmp_path / "donors"])
    project = new_project(engine="pgmmv", source_lang="en")
    engine = project.config.engine.model_copy(update={"game_path": str(game)})
    project.save_config(project.config.model_copy(update={"engine": engine}))
    project = Project.load(project.root)
    extract_text(project, make_engine_adapter(project))
    for strings in project.load_string_files():
        for unit in strings.units:
            unit.target = {"text:2": "日本\n檔案", "text:3": "分數"}[unit.id]
        project.save_string_file(strings, f"{strings.source_file}.json")
    stub = tmp_path / "stub.exe"
    stub.write_bytes(b"MZ patcher")
    return project, game, stub


def _release(project, stub):
    built = release_patcher(project, make_engine_adapter, project.root / "dist", stub)
    return read_patch(built.executable.read_bytes())


def test_the_patch_carries_translations_and_a_fill_but_no_game_file(released):
    project, game, stub = released
    before = {p: p.read_bytes() for p in game.rglob("*") if p.is_file()}
    patch = _release(project, stub)
    assert [f.name for f in patch.files] == [PROJECT, FONT]
    with ZipFile(io.BytesIO(patch.recipe)) as recipe:
        names = sorted(recipe.namelist())
        meta = json.loads(recipe.read("recipe.json"))
    assert names == [
        "font-license.txt",
        "fonts/fill-0.ttf",
        "recipe.json",
        "strings/project.json.json",
    ]
    assert meta["engine"] == "pgmmv"
    assert meta["fills"] == [{"base": FONT, "fill": "fonts/fill-0.ttf"}]
    assert {p: p.read_bytes() for p in game.rglob("*") if p.is_file()} == before


def test_the_applied_patch_translates_fills_and_restores(released, tmp_path):
    project, game, stub = released
    patch = _release(project, stub)
    player = tmp_path / "player"
    shutil.copytree(game, player)
    core.apply(player, patch)
    assert _texts(player / PROJECT) == ["日本\n檔案", "分數"]
    assert pgmmv_crypto.is_encrypted((player / PROJECT).read_bytes())
    assert ord("檔") in TTFont(player / FONT).getBestCmap()
    assert FONT not in core.applied_message(patch, player)
    core.restore(player, patch)
    assert (player / PROJECT).read_bytes() == (game / PROJECT).read_bytes()
    assert (player / FONT).read_bytes() == (game / FONT).read_bytes()


def test_a_font_that_could_not_be_filled_still_reads_as_applied(
    released, tmp_path, monkeypatch, capsys
):
    project, game, stub = released
    patch = _release(project, stub)
    player = tmp_path / "player"
    shutil.copytree(game, player)

    def unmergeable(*_):
        raise ValueError("no room for another glyph")

    monkeypatch.setattr(proxy_font, "merged_font", unmergeable)
    executable = tmp_path / "patcher.exe"
    executable.write_bytes(patch_executable(b"MZ", patch))
    assert main([str(executable), "--apply", str(player)]) == 0
    assert FONT in capsys.readouterr().err
    assert FONT in core.applied_message(patch, player)
    assert (player / FONT).read_bytes() == (game / FONT).read_bytes()
    assert core.inspect(player, patch) == core.FolderState(core.State.PATCHED, True)
    record = (player / core.RECORD).read_bytes()
    core.restore(player, patch)
    assert (player / PROJECT).read_bytes() == (game / PROJECT).read_bytes()
    # An install stopped before its first swap leaves its record beside the originals.
    (player / core.RECORD).write_bytes(record)
    assert core.inspect(player, patch).state is core.State.ORIGINAL


def test_extracting_from_a_patched_game_reads_the_original_text(released):
    project, game, stub = released
    core.apply(game, _release(project, stub))
    extract_text(project, make_engine_adapter(project))
    units = [unit for strings in project.load_string_files() for unit in strings.units]
    assert [(unit.source, unit.target) for unit in units] == [
        ("Hello\nthere", "日本\n檔案"),
        ("Score", "分數"),
    ]


def test_a_patch_does_not_read_a_configuration_that_is_a_link(released, tmp_path, symlink):
    project, game, stub = released
    patch = _release(project, stub)
    before = (game / PROJECT).read_bytes()
    symlink(game / INFO, (game / INFO).replace(tmp_path / "info.json"))
    with pytest.raises(core.PatchError, match="is a link"):
        core.apply(game, patch)
    assert (game / PROJECT).read_bytes() == before


def test_a_game_carrying_a_patch_is_not_released_from(released):
    project, game, stub = released
    shutil.copyfile(game / PROJECT, game / f"{PROJECT}.bak")
    with pytest.raises(ReleaseBlocked, match="holds a patch already"):
        _release(project, stub)


def test_a_font_the_game_does_not_ship_is_not_filled(released):
    project, game, stub = released
    (game / FONT).unlink()
    patch = _release(project, stub)
    assert [f.name for f in patch.files] == [PROJECT]


def _name_font(project, name: str) -> None:
    for strings in project.load_string_files():
        for unit in strings.units:
            unit.engine_ref["font"] = name
        project.save_string_file(strings, f"{strings.source_file}.json")


@pytest.mark.parametrize("name", ["Resources/fonts/../../../outside.ttf", "Resources/Maru.ttf"])
def test_a_font_outside_the_games_font_folder_is_not_opened(released, monkeypatch, name):
    project, game, stub = released
    shutil.copyfile(game / FONT, game / name)
    _name_font(project, name)
    opened = []
    monkeypatch.setattr(rgss_font, "fill_face", lambda path, *_: opened.append(path))
    assert [f.name for f in _release(project, stub).files] == [PROJECT]
    assert opened == []


def test_a_font_that_is_a_link_is_not_opened(released, tmp_path, monkeypatch, symlink):
    project, game, stub = released
    symlink(game / FONT, (game / FONT).replace(tmp_path / "outside.ttf"))
    opened = []
    monkeypatch.setattr(rgss_font, "fill_face", lambda path, *_: opened.append(path))
    assert [f.name for f in _release(project, stub).files] == [PROJECT]
    assert opened == []


KEY = b"GameResourceKey17"
NAME_PLATE = f"{IMAGES}/ui/name.png"


def _with_a_translated_picture(project, game) -> None:
    """The game's encrypted name plate, read on the image track and lettered in out/."""
    (game / NAME_PLATE).parent.mkdir(parents=True)
    (game / NAME_PLATE).write_bytes(pgmmv_crypto.encrypt(b"original plate", KEY))
    unit = TextUnit(id="img:ui/name.png", source="Elle", target="艾露", kind="image")
    unit.engine_ref = {"image": "ui/name.png", "format": "PNG"}
    save_image_units(project, StringFile(source_file="images", units=[unit]))
    (project.root / "out" / "ui").mkdir(parents=True)
    (project.root / "out" / "ui" / "name.png").write_bytes(b"lettered plate")


def test_the_image_track_reads_the_pictures_decrypted(released):
    project, game, _ = released
    _with_a_translated_picture(project, game)
    unpack_game_images(project)
    root = resolve_game_root(project)
    assert root == project.root / "unpacked" / "img"
    assert (root / "ui" / "name.png").read_bytes() == b"original plate"


def test_a_translated_picture_is_applied_encrypted_and_restored(released, tmp_path):
    project, game, stub = released
    _with_a_translated_picture(project, game)
    patch = _release(project, stub)
    assert [f.name for f in patch.files] == [PROJECT, FONT, NAME_PLATE]
    with ZipFile(io.BytesIO(patch.recipe)) as recipe:
        assert f"out/{NAME_PLATE}" in recipe.namelist()
        assert "strings/images.json" not in recipe.namelist()
    player = tmp_path / "player"
    shutil.copytree(game, player)
    core.apply(player, patch)
    applied = (player / NAME_PLATE).read_bytes()
    assert pgmmv_crypto.is_encrypted(applied)
    assert pgmmv_crypto.decrypt(applied, KEY) == b"lettered plate"
    core.restore(player, patch)
    assert (player / NAME_PLATE).read_bytes() == (game / NAME_PLATE).read_bytes()


def test_restoring_with_another_release_puts_back_what_only_the_installed_one_replaced(
    released, tmp_path
):
    project, game, stub = released
    other = _release(project, stub)
    _with_a_translated_picture(project, game)
    installed = _release(project, stub)
    player = tmp_path / "player"
    shutil.copytree(game, player)
    core.apply(player, installed)
    assert core.inspect(player, other).restorable
    core.restore(player, other)
    originals = {p.relative_to(game): p.read_bytes() for p in game.rglob("*") if p.is_file()}
    assert {
        p.relative_to(player): p.read_bytes() for p in player.rglob("*") if p.is_file()
    } == originals


def test_another_release_keeps_the_record_of_a_picture_it_cannot_put_back(released, tmp_path):
    project, game, stub = released
    other = _release(project, stub)
    _with_a_translated_picture(project, game)
    installed = _release(project, stub)
    player = tmp_path / "player"
    shutil.copytree(game, player)
    core.apply(player, installed)
    backup = core.backup_path(player / NAME_PLATE)
    original = backup.read_bytes()
    backup.unlink()
    with pytest.raises(core.PatchError):
        core.restore(player, other)
    backup.write_bytes(original)
    core.restore(player, installed)
    assert (player / NAME_PLATE).read_bytes() == original
    assert not (player / core.RECORD).exists()


@pytest.mark.parametrize("linked", [PROJECT, NAME_PLATE])
def test_a_game_file_that_is_a_link_is_not_released(released, tmp_path, symlink, linked):
    project, game, stub = released
    _with_a_translated_picture(project, game)
    symlink(game / linked, (game / linked).replace(tmp_path / "outside"))
    with pytest.raises(InvalidProject, match="is a link"):
        _release(project, stub)


def test_a_backup_that_is_a_link_to_nowhere_stops_the_release(released, tmp_path, symlink):
    project, game, stub = released
    _with_a_translated_picture(project, game)
    symlink(core.backup_path(game / NAME_PLATE), tmp_path / "gone.png")
    with pytest.raises(ReleaseBlocked, match="holds a patch already"):
        _release(project, stub)


def test_a_recipe_naming_a_font_outside_the_font_folder_is_refused(released):
    project, game, stub = released
    patch = _release(project, stub)
    elsewhere = "Resources/Maru.ttf"
    shutil.copyfile(game / FONT, game / elsewhere)
    changed = io.BytesIO()
    with ZipFile(io.BytesIO(patch.recipe)) as recipe, ZipFile(changed, "w") as out:
        for name in recipe.namelist():
            data = recipe.read(name)
            if name == "recipe.json":
                data = data.replace(FONT.encode(), elsewhere.encode())
            out.writestr(name, data)
    files = tuple(replace(f, name=elsewhere) if f.name == FONT else f for f in patch.files)
    with pytest.raises(core.PatchError, match="Not a Pixel Game Maker MV font"):
        core.apply(game, replace(patch, files=files, recipe=changed.getvalue()))


def test_a_picture_the_game_does_not_hold_is_not_released(released):
    project, game, stub = released
    _with_a_translated_picture(project, game)
    (game / NAME_PLATE).unlink()
    with pytest.raises(ReleaseBlocked, match="no picture named"):
        _release(project, stub)
