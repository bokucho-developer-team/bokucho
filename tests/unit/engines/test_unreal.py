"""Unreal Engine games: archives, keys, ``.locres`` text and text inside assets."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from bokucho.application.errors import InvalidProject
from bokucho.detect import detect
from bokucho.engines.unreal import UnrealAdapter, UnrealGame
from bokucho.engines.unreal_binary import packed_string
from bokucho.engines.unreal_iostore import Container
from bokucho.engines.unreal_keys import candidate_keys
from bokucho.engines.unreal_locres import Locres, Text, packed_locres, read_locres, source_hash
from bokucho.engines.unreal_pak import Pak, packed_pak, read_footer
from bokucho.engines.unreal_text import asset_texts
from unreal_archives import KEY, container, hashed_pak, program, text_field, write_game

JA = "MyGame/Content/Localization/Game/ja/Game.locres"
EN = "MyGame/Content/Localization/Game/en/Game.locres"


def _locres(*texts: tuple[str, str, str], version: int = 1) -> bytes:
    return packed_locres(
        Locres(version, [Text(ns, key, source_hash(text), text) for ns, key, text in texts])
    )


def _open(tmp_path: Path, data: bytes, key: bytes | None = None) -> Pak:
    path = tmp_path / "a.pak"
    path.write_bytes(data)
    return Pak(path, key)


@pytest.mark.parametrize("key", [None, KEY])
def test_a_pak_gives_back_its_files(tmp_path, key) -> None:
    files = {"MyGame/a.txt": b"one", "MyGame/Content/big.bin": bytes(range(256)) * 700}
    pak = _open(tmp_path, hashed_pak(files, key), key)
    assert {name: pak.read(name) for name in pak.names()} == files


@pytest.mark.parametrize("key", [None, KEY])
def test_a_container_gives_back_its_files(tmp_path, key) -> None:
    files = {"MyGame/Content/a.uasset": b"one", "Engine/Content/b.uasset": b"two" * 9000}
    toc, data = container(files, key)
    (tmp_path / "a.utoc").write_bytes(toc)
    (tmp_path / "a.ucas").write_bytes(data)
    opened = Container(tmp_path / "a.utoc", key)
    assert {name: opened.read(name) for name in opened.names()} == files


def test_a_written_pak_is_no_newer_than_the_game_reads(tmp_path) -> None:
    files = {"MyGame/翻譯.locres": b"text", "MyGame/b": b""}
    like = _open(tmp_path, hashed_pak({"a": b"b"})).footer
    written = _open(tmp_path, packed_pak(files, like))
    assert written.footer.version == 8
    assert {name: written.read(name) for name in written.names()} == files


def test_a_file_that_is_no_archive_is_refused(tmp_path) -> None:
    (tmp_path / "a.pak").write_bytes(b"not an archive" * 40)
    with pytest.raises(ValueError, match="not an Unreal Engine archive"):
        read_footer(tmp_path / "a.pak")


def test_the_key_is_among_those_the_program_stores(tmp_path) -> None:
    path = tmp_path / "game.exe"
    path.write_bytes(program(KEY))
    assert KEY in candidate_keys(path)


@pytest.mark.parametrize("version", [0, 1, 2, 3])
def test_locres_text_survives_every_version(version) -> None:
    locres = Locres(version, [
        Text("", "Key", 1, "Same"), Text("UI", "A", 2, "日本語"), Text("UI", "B", 3, "Same"),
    ])
    if version >= 2:
        for text in locres.texts:
            text.namespace_hash, text.key_hash = len(text.namespace), 7
    assert read_locres(packed_locres(locres)) == locres


def test_a_source_hash_is_the_engines() -> None:
    # Taken from a shipped game: the locres entry whose source is this text holds this hash.
    assert source_hash("Aaron") == 0xD2203187


def test_asset_text_is_found_beside_other_bytes() -> None:
    editor_key = "0B6125EB4A5C21E334961C979368773F"
    table = packed_string("ST_Menu") + struct.pack("<I", 2) + b"".join(
        packed_string(part) for part in ("Start", "はじめる", "終了", "やめる")
    )
    invariant = struct.pack("<Ib", 2, 0) + b"".join(
        packed_string(part) for part in ("", "NotShown", "v1.0")
    )
    data = (
        b"\x07\0\0\0noise\0\xff" + text_field("", editor_key, "古い手紙") + bytes(12)
        + text_field("UI", "Quit", "終了しますか？\r\n") + invariant + b"\xff" * 9 + table
    )
    assert [tuple(text) for text in asset_texts(data)] == [
        ("", editor_key, "古い手紙"),
        ("UI", "Quit", "終了しますか？\r\n"),
        ("ST_Menu", "Start", "はじめる"),
        ("ST_Menu", "終了", "やめる"),
    ]


@pytest.mark.parametrize("index_encrypted", [True, False])
def test_an_encrypted_game_is_read_with_the_key_in_its_program(tmp_path, index_encrypted) -> None:
    pak = hashed_pak(
        {JA: _locres(("UI", "Start", "はじめる"))}, KEY, index_encrypted=index_encrypted
    )
    game = write_game(tmp_path / "game", {"MyGame-Windows.pak": pak}, KEY)
    (unit,) = UnrealAdapter("ja").extract(game)
    assert unit.source == "はじめる"
    assert unit.engine_ref["file"] == "Game"


def test_a_key_in_the_project_opens_a_game_whose_program_hides_it(tmp_path) -> None:
    pak = hashed_pak({JA: _locres(("UI", "Start", "はじめる"))}, KEY)
    game = write_game(tmp_path / "game", {"MyGame-Windows.pak": pak})
    with pytest.raises(InvalidProject, match="aes_key"):
        UnrealAdapter("ja").extract(game)
    with pytest.raises(InvalidProject, match="64 hexadecimal digits"):
        UnrealAdapter("ja", aes_key="0x12").extract(game)
    assert len(UnrealAdapter("ja", aes_key=f"0x{KEY.hex()}").extract(game)) == 1


def test_a_higher_patch_of_the_game_replaces_the_text_under_it(tmp_path) -> None:
    game = write_game(tmp_path / "game", {
        f"pakchunk0-Windows{ending}.pak": hashed_pak({JA: _locres(("UI", "Start", text))})
        for ending, text in (("", "旧"), ("_10_P", "新"), ("_9_P", "中"))
    })
    (unit,) = UnrealAdapter("ja").extract(game)
    assert unit.source == "新"
    assert UnrealGame(game).patch_name() == "MyGame/Content/Paks/pakchunk0-Windows_11_P.pak"


@pytest.mark.parametrize(
    ("cultures", "language", "found"),
    [
        (("en", "ja"), "ja", "ja"),
        (("en", "ja-JP"), "ja", "ja-JP"),
        (("zh-Hans", "zh-Hant"), "zh-tw", "zh-Hant"),
        (("en", "en-US"), "en-us", "en-US"),
    ],
)
def test_the_source_language_names_its_culture(tmp_path, cultures, language, found) -> None:
    files = {
        f"MyGame/Content/Localization/Game/{culture}/Game.locres": _locres(("", "K", culture))
        for culture in cultures
    }
    game = write_game(tmp_path / "game", {"MyGame-Windows.pak": hashed_pak(files)})
    (unit,) = UnrealAdapter(language).extract(game)
    assert unit.source == found


def test_text_inside_assets_is_translated_when_no_locres_has_the_language(tmp_path) -> None:
    toc, data = container({
        "MyGame/Content/Letter.uasset": text_field("", "A1", "古い手紙"),
        "Engine/Content/Editor.uasset": text_field("", "A2", "engine"),
    })
    game = write_game(tmp_path / "game", {
        "MyGame-Windows.pak": hashed_pak({EN: _locres(("", "A1", "Old letter"))}),
        "MyGame-Windows.utoc": toc,
        "MyGame-Windows.ucas": data,
    })
    adapter = UnrealAdapter("ja", "zh-tw")
    (unit,) = adapter.extract(game)
    assert unit.source == "古い手紙"
    unit.target = "舊信"
    adapter.inject([unit], game, tmp_path / "out")
    written = {
        path.parent.name: read_locres(path.read_bytes()).texts
        for path in (tmp_path / "out").rglob("*.locres")
    }
    # The game's own English stays.
    text = [Text("", "A1", source_hash("古い手紙"), "舊信")]
    assert written == {"ja": text, "zh-Hant": text}


def test_a_game_without_the_language_names_those_it_has(tmp_path) -> None:
    game = write_game(tmp_path / "game", {
        "MyGame-Windows.pak": hashed_pak({EN: _locres(("", "K", "Text"))})
    })
    with pytest.raises(InvalidProject, match="Its languages are: en"):
        UnrealAdapter("ja").extract(game)


def test_an_archive_cannot_write_outside_the_output_folder(tmp_path) -> None:
    name = "../x/Content/Localization/Game/ja/Game.locres"
    game = write_game(tmp_path / "game", {
        "MyGame-Windows.pak": hashed_pak({name: _locres(("UI", "Start", "はじめる"))})
    })
    (unit,) = UnrealAdapter("ja").extract(game)
    unit.target = "開始"
    with pytest.raises(InvalidProject, match="unsafe path"):
        UnrealAdapter("ja").inject([unit], game, tmp_path / "out")
    assert not (tmp_path / "x").exists()


def test_text_changed_since_extraction_is_refused(tmp_path) -> None:
    game = write_game(tmp_path / "game", {
        "MyGame-Windows.pak": hashed_pak({JA: _locres(("UI", "Start", "はじめる"))})
    })
    (unit,) = UnrealAdapter("ja").extract(game)
    changed = unit.model_copy(update={"source": "別の文", "target": "開始"})
    with pytest.raises(InvalidProject, match="extract the text again"):
        UnrealAdapter("ja").inject([changed], game, tmp_path / "out")


@pytest.mark.parametrize("inside", ["", "MyGame/Binaries/Win64/MyGame-Win64-Shipping.exe"])
def test_a_game_is_detected_from_its_folder_or_program(tmp_path, inside) -> None:
    game = write_game(tmp_path / "game", {"MyGame-Windows.pak": hashed_pak({"a": b"b"})})
    top = detect(game / inside)[0]
    assert (top.engine, top.supported) == ("unreal", True)
    assert UnrealGame(game / inside).root == game
