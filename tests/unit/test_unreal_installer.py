"""An Unreal Engine patch adds one ``_P.pak`` beside the game's archives and takes it away."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont

from bokucho.application import rgss_font
from bokucho.application.errors import InvalidProject
from bokucho.application.projects import CreateProjectRequest, create_project
from bokucho.application.release import build_patch
from bokucho.engines.unreal import UnrealAdapter
from bokucho.engines.unreal_binary import packed_string
from bokucho.engines.unreal_font import font_file
from bokucho.engines.unreal_iostore import Container
from bokucho.engines.unreal_locres import Locres, Text, packed_locres, read_locres
from bokucho.engines.unreal_pak import Pak
from bokucho.model import StringFile
from bokucho.patcher import unreal_mount
from bokucho.patcher.__main__ import main
from bokucho.patcher.core import State, apply, inspect
from bokucho.patcher.payload import read_patch
from bokucho.project import Project
from unreal_archives import (
    KEY,
    TABLE,
    Cooked,
    container,
    hashed_pak,
    identity,
    marked_field,
    package,
    package_list,
    program_objects,
    write_game,
)

LOCRES = "MyGame/Content/Localization/Game/ja/Game.locres"
PATCH = "MyGame/Content/Paks/MyGame-Windows_0_P.pak"
FONT = "MyGame/Content/Fonts/Title.ufont"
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
    # It is still not the game's own, until the player takes it away.
    assert [unit.source for unit in UnrealAdapter("ja").extract(game)] == ["はじめる", "やめる"]
    (game / PATCH).unlink()
    assert main([str(executable), "--restore", str(game)]) == 0
    assert not (game / ".bokucho-backup").exists()


def test_the_pak_that_completes_the_patch_goes_in_last(game, stored, monkeypatch) -> None:
    written, write = [], unreal_mount._rewrite

    def noted(path, *args, **options):
        written.append(path.name)
        return write(path, *args, **options)

    monkeypatch.setattr(unreal_mount, "_rewrite", noted)
    assert main([str(_built(stored)), "--apply", str(game)]) == 0
    assert (written[0], written[-1]) == ("state.json", Path(PATCH).name)


def test_a_patch_stopped_partway_is_restored(game, stored) -> None:
    before = _snapshot(game)
    executable = _built(stored)
    # Stopped before the record is written, a patcher leaves this and nothing else.
    (game / ".bokucho-backup").mkdir()
    assert main([str(executable), "--apply", str(game)]) == 0
    (game / PATCH).unlink()
    (game / PATCH).with_suffix(".utoc").unlink()
    assert main([str(executable), "--restore", str(game)]) == 0
    assert _snapshot(game) == before
    assert not (game / ".bokucho-backup").exists()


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


@pytest.mark.parametrize("made", [False, True])
@pytest.mark.parametrize("stop", [1, 2, 3, 4])
def test_a_patch_stopped_as_it_makes_a_file_is_recovered(game, stored, stop, made) -> None:
    """Stopped once its ``stop``-th scratch file is listed, or is then made too."""
    executable = str(_built(stored))
    stopping = (
        "import itertools, os, sys\n"
        "from bokucho.patcher import core\n"
        "from bokucho.patcher.__main__ import main\n"
        "count, journal = itertools.count(1), core._journal\n"
        "def stop(path, own):\n"
        f"    last = (own is not None) == {made} and next(count) == {stop}\n"
        "    if not (last and own): journal(path, own)\n"
        "    if last: os._exit(9)\n"
        "core._journal = stop\n"
        "main(sys.argv[1:])\n"
    )
    command = [sys.executable, "-c", stopping, executable, "--apply", str(game)]
    before = _snapshot(game)
    assert subprocess.run(command, capture_output=True, timeout=60).returncode == 9
    assert len(list(game.rglob("*.bokucho-tmp"))) == made
    # What another program puts beside the patch meanwhile is not the patcher's.
    other = Path(f"{PATCH}.bokucho-tmp")
    (game / other).write_bytes(b"")
    expected = before | {other: b""}
    # Before the record is in place there is nothing to restore.
    assert main([executable, "--restore", str(game)]) == (1 if stop == 1 else 0)
    assert _snapshot(game) == expected
    assert main([executable, "--apply", str(game)]) == 0
    assert main([executable, "--restore", str(game)]) == 0
    assert _snapshot(game) == expected
    assert not (game / ".bokucho-backup").exists()


@pytest.mark.parametrize("data", [b"", b"someone's"])
def test_a_file_in_the_backup_folder_that_no_patcher_made_is_kept(game, stored, data) -> None:
    kept = game / ".bokucho-backup" / "state.json.bokucho-tmp"
    kept.parent.mkdir()
    kept.write_bytes(data)
    assert main([str(_built(stored)), "--apply", str(game)]) == 1
    assert kept.read_bytes() == data


def _font(
    characters: str, cff: bool = False, family: str = "Title", upem: int = 1000
) -> bytes:
    """A face that draws a square for each of ``characters``."""
    names = [".notdef", *(f"uni{ord(c):04X}" for c in characters)]
    builder = FontBuilder(upem, isTTF=not cff)
    builder.setupGlyphOrder(names)
    builder.setupCharacterMap({ord(c): f"uni{ord(c):04X}" for c in characters})
    pen = T2CharStringPen(1000, None) if cff else TTGlyphPen(None)
    pen.moveTo((0, 0))
    for corner in ((0, 800), (800, 800), (800, 0)):
        pen.lineTo(corner)
    pen.closePath()
    if cff:
        square = pen.getCharString()
        builder.setupCFF("Title", {}, dict.fromkeys(names, square), {})
    else:
        builder.setupGlyf(dict.fromkeys(names, pen.glyph()))
    builder.setupHorizontalMetrics(dict.fromkeys(names, (1000, 0)))
    builder.setupHorizontalHeader(ascent=900, descent=-100)
    builder.setupNameTable({"familyName": family, "styleName": "Regular"})
    builder.setupOS2()
    builder.setupPost()
    out = BytesIO()
    builder.save(out)
    return out.getvalue()


@pytest.fixture
def donor(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "donors"
    folder.mkdir()
    (folder / "n.ttf").write_bytes(_font("日本開始", family="Noto Sans TC"))
    monkeypatch.setattr(rgss_font, "donor_dirs", lambda: [folder])


def _add_font(game: Path, ufont: bytes) -> None:
    pak = hashed_pak({LOCRES: packed_locres(Locres(1, TEXTS)), FONT: ufont}, KEY)
    (game / "MyGame" / "Content" / "Paks" / "MyGame-Windows.pak").write_bytes(pak)


@pytest.mark.parametrize("cff", [False, True])
@pytest.mark.parametrize("sized", [False, True])
def test_the_games_font_draws_the_translation(game, project, donor, cff, sized) -> None:
    font = _font("日本はじめる", cff)
    _add_font(game, len(font).to_bytes(4, "little") + font + bytes(4) if sized else font)
    executable = _built(project)
    assert main([str(executable), "--apply", str(game)]) == 0
    assert inspect(game, read_patch(executable.read_bytes())).state is State.PATCHED

    pak = Pak(game / PATCH)
    ufont = pak.read(FONT)
    assert ufont.endswith(bytes(4)) or not sized
    before, after = TTFont(BytesIO(font)), TTFont(BytesIO(font_file(ufont)))
    assert set(after.getBestCmap()) == set(before.getBestCmap()) | set(map(ord, "開始"))
    glyph = after.getBestCmap()[ord("開")]
    assert after["hmtx"][glyph] == (1000, 0)
    assert ("CFF " in after) is cff
    if cff:
        drawn = after["CFF "].cff.topDictIndex[0].CharStrings[glyph]
        drawn.draw(BoundsPen(None))
        assert drawn.width == 1000
    assert (after["hhea"].ascent, after["head"].yMax) == (before["hhea"].ascent, 800)
    assert read_locres(pak.read(LOCRES)).texts[0].text == "開始"
    assert "MyGame/Content/Bokucho-font-license.txt" in pak.names()

    assert main([str(executable), "--restore", str(game)]) == 0
    assert not (game / PATCH).exists()


def test_each_face_of_a_collection_gets_what_it_lacks(game, project, donor) -> None:
    collection, out = TTCollection(), BytesIO()
    collection.fonts = [
        TTFont(BytesIO(_font("日本はじめる開始"))),
        TTFont(BytesIO(_font("日本はじめる", upem=2000))),
    ]
    collection.save(out)
    _add_font(game, out.getvalue())
    assert main([str(_built(project)), "--apply", str(game)]) == 0
    first, second = TTCollection(BytesIO(Pak(game / PATCH).read(FONT))).fonts
    assert first.getBestCmap().keys() == second.getBestCmap().keys()
    assert first.getGlyphOrder() == collection.fonts[0].getGlyphOrder()
    # The square of the second face is 800 of its own units high, and so is what it gets.
    glyph = second["glyf"][second.getBestCmap()[ord("開")]]
    assert glyph.yMax == pytest.approx(800, abs=1)


def test_a_font_that_cannot_be_read_leaves_the_translation(
    game, project, donor, monkeypatch
) -> None:
    _add_font(game, _font("日本はじめる"))
    executable = _built(project)

    def broken(*_):
        raise ValueError("broken font")

    monkeypatch.setattr("bokucho.engines.unreal_font.filled_font", broken)
    steps: list[str] = []
    apply(game, read_patch(executable.read_bytes()), steps.append)
    assert any(FONT in step and "broken font" in step for step in steps)
    pak = Pak(game / PATCH)
    assert FONT not in pak.names()
    assert read_locres(pak.read(LOCRES)).texts[0].text == "開始"


def test_a_game_with_containers_gets_an_empty_one_beside_the_patch(game, project) -> None:
    paks = game / "MyGame" / "Content" / "Paks"
    for name in ("global", "MyGame-Windows"):
        toc, data = container({"MyGame/Content/a.uasset": b"asset"})
        (paks / f"{name}.utoc").write_bytes(toc)
        (paks / f"{name}.ucas").write_bytes(data)
    before = _snapshot(game)
    executable = _built(project)
    assert main([str(executable), "--apply", str(game)]) == 0
    beside = (game / PATCH).with_suffix(".utoc")
    assert Container(beside).names() == []
    assert beside.with_suffix(".ucas").read_bytes() == b""
    # The added container is not taken for the game's.
    assert [unit.source for unit in UnrealAdapter("ja").extract(game)] == ["はじめる", "やめる"]
    assert main([str(executable), "--restore", str(game)]) == 0
    assert _snapshot(game) == before


ITEM = "MyGame/Content/Item.uasset"


@pytest.fixture
def stored(game: Path, project: Project) -> Project:
    """The project of a game with a translated text that its asset stores."""
    paks = game / "MyGame" / "Content" / "Paks"
    item = {ITEM: package([(TABLE, marked_field("音量") + b"\7")])}
    for name, files, unnamed in (
        ("global", {}, {5: program_objects()}),
        ("MyGame-Windows", item, {6: package_list({ITEM: [b"needed_1"]})}),
    ):
        toc, data = container(files, unnamed=unnamed)
        (paks / f"{name}.utoc").write_bytes(toc)
        (paks / f"{name}.ucas").write_bytes(data)
    units = UnrealAdapter("ja").extract(game)
    for unit in units:
        unit.target = {"はじめる": "開始", "音量": "聲音大小"}.get(unit.source, "")
    project.save_string_file(StringFile(source_file="Game", units=units), "Game.json")
    return Project.load(project.root)


def test_text_an_asset_stores_is_changed_in_the_players_own_copy(game, stored) -> None:
    before = _snapshot(game)
    executable = _built(stored)
    patch = read_patch(executable.read_bytes())
    assert patch.mount is not None
    with ZipFile(BytesIO(patch.mount)) as archive:
        # None of the game's own assets is in the patch.
        assert archive.read(str(Path(PATCH).with_suffix(".ucas").as_posix())) == b""

    assert main([str(executable), "--apply", str(game)]) == 0
    assert inspect(game, patch).state is State.PATCHED
    (changed,) = Container((game / PATCH).with_suffix(".utoc")).packages()
    assert changed.identity == identity(ITEM)
    assert changed.data == package([(TABLE, marked_field("聲音大小") + b"\7")])
    assert changed.needs == (b"needed_1", b"")
    assert read_locres(Pak(game / PATCH).read(LOCRES)).texts[0].text == "開始"

    assert main([str(executable), "--restore", str(game)]) == 0
    assert _snapshot(game) == before


def test_an_asset_that_cannot_be_changed_leaves_the_translation(game, stored, monkeypatch) -> None:
    executable = _built(stored)

    def broken(*_):
        raise ValueError("broken asset")

    monkeypatch.setattr("bokucho.engines.unreal_strings.retexted", broken)
    steps: list[str] = []
    apply(game, read_patch(executable.read_bytes()), steps.append)
    assert any(ITEM in step and "broken asset" in step for step in steps)
    assert Container((game / PATCH).with_suffix(".utoc")).names() == []
    assert read_locres(Pak(game / PATCH).read(LOCRES)).texts[0].text == "開始"


@pytest.fixture
def only_stored(stored: Project) -> Path:
    """The patch of a game whose only translated text is stored in its asset."""
    string_file = stored.load_string_files()[0]
    for unit in string_file.units:
        if unit.source != "音量":
            unit.target = ""
    stored.save_string_file(string_file, "Game.json")
    return _built(stored)


def test_an_asset_reached_through_a_link_is_not_read(
    game, only_stored, tmp_path, symlink, capsys
) -> None:
    data = game / "MyGame" / "Content" / "Paks" / "MyGame-Windows.ucas"
    outside = data.rename(tmp_path / "outside.ucas")
    symlink(data, outside)
    before = _snapshot(game)
    assert main([str(only_stored), "--apply", str(game)]) == 1
    assert "MyGame-Windows.ucas is a link" in capsys.readouterr().out
    assert _snapshot(game) == before


def test_a_patch_that_would_translate_nothing_is_not_installed(
    game, only_stored, monkeypatch
) -> None:
    def broken(*_):
        raise ValueError("broken asset")

    monkeypatch.setattr("bokucho.engines.unreal_strings.retexted", broken)
    before = _snapshot(game)
    assert main([str(only_stored), "--apply", str(game)]) == 1
    assert _snapshot(game) == before
    monkeypatch.undo()
    assert main([str(only_stored), "--apply", str(game)]) == 0


def test_a_translation_of_stored_text_alone_makes_a_patch(game, only_stored) -> None:
    assert main([str(only_stored), "--apply", str(game)]) == 0
    assert Pak(game / PATCH).names() == []
    assert len(Container((game / PATCH).with_suffix(".utoc")).packages()) == 1


def _cooked(text: str) -> tuple[bytes, bytes]:
    cooked = Cooked()
    line = cooked.field("Say", "StrProperty", packed_string(text))
    cooked.add("/Script/MyGame.Item", line + bytes(8))
    return cooked.files()


def test_a_line_in_an_asset_of_a_pak_is_changed_in_the_players_own_copy(game, project) -> None:
    objects = ITEM.replace(".uasset", ".uexp")
    paks = game / "MyGame" / "Content" / "Paks"
    files = {LOCRES: packed_locres(Locres(1, TEXTS))}
    files |= dict(zip((ITEM, objects), _cooked("看板だ"), strict=True))
    (paks / "MyGame-Windows.pak").write_bytes(hashed_pak(files, KEY))
    units = UnrealAdapter("ja").extract(game)
    for unit in units:
        unit.target = {"はじめる": "開始", "看板だ": "這是招牌"}.get(unit.source, "")
    project.save_string_file(StringFile(source_file="Game", units=units), "Game.json")
    before = _snapshot(game)
    executable = _built(Project.load(project.root))
    patch = read_patch(executable.read_bytes())
    assert patch.mount is not None
    with ZipFile(BytesIO(patch.mount)) as archive:
        # None of the game's own assets is in the patch.
        assert archive.namelist().count(PATCH) == 1
        (game.parent / "patch.pak").write_bytes(archive.read(PATCH))
    assert Pak(game.parent / "patch.pak").names() == [LOCRES]

    assert main([str(executable), "--apply", str(game)]) == 0
    assert inspect(game, patch).state is State.PATCHED
    pak = Pak(game / PATCH)
    assert (pak.read(ITEM), pak.read(objects)) == _cooked("這是招牌")
    assert read_locres(pak.read(LOCRES)).texts[0].text == "開始"
    assert not (game / PATCH).with_suffix(".utoc").exists()

    assert main([str(executable), "--restore", str(game)]) == 0
    assert _snapshot(game) == before
