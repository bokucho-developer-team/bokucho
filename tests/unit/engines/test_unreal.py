"""Unreal Engine games: archives, keys, ``.locres`` text and text inside assets."""

from __future__ import annotations

import struct
import zlib
from dataclasses import replace
from pathlib import Path

import pytest

from bokucho.application.errors import InvalidProject
from bokucho.detect import detect
from bokucho.engines.unreal import UnrealAdapter, UnrealGame
from bokucho.engines.unreal_binary import decompress, packed_string
from bokucho.engines.unreal_iostore import Container, Package, packed_container
from bokucho.engines.unreal_keys import candidate_keys
from bokucho.engines.unreal_locres import Locres, Text, packed_locres, read_locres, source_hash
from bokucho.engines.unreal_package import exports
from bokucho.engines.unreal_pak import Pak, packed_pak, read_footer
from bokucho.engines.unreal_strings import Classes
from bokucho.engines.unreal_text import asset_texts
from unreal_archives import (
    BLUEPRINT,
    FUNCTION,
    KEY,
    TABLE,
    TEXTURE,
    container,
    hashed_pak,
    marked_field,
    package,
    package_list,
    program,
    program_objects,
    text_field,
    write_game,
)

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


def test_a_pak_gives_the_start_of_a_file(tmp_path) -> None:
    data = bytes(range(256)) * 700
    like = _open(tmp_path, hashed_pak({"a": data}))
    assert like.read("a", 70_000) == data[:70_000]
    assert like.read("a", 1 << 20) == data
    plain = _open(tmp_path, packed_pak({"a": data}, like.footer))
    assert plain.read("a", 9) == data[:9]


def test_a_pak_whose_file_ends_too_early_is_refused(tmp_path) -> None:
    pak = _open(tmp_path, hashed_pak({"a": bytes(range(256)) * 700}))
    entry = pak._found("a")
    pak._entries["a"] = replace(entry, blocks=entry.blocks[:1])
    with pytest.raises(ValueError, match="not as long"):
        pak.read("a")


def test_a_pak_block_that_runs_past_the_end_is_refused(tmp_path) -> None:
    pak = _open(tmp_path, hashed_pak({"a": b"text"}))
    entry = pak._found("a")
    ((start, _),) = entry.blocks
    pak._entries["a"] = replace(entry, blocks=((start, pak.path.stat().st_size + 1),))
    with pytest.raises(ValueError, match="cut short"):
        pak.read("a")


@pytest.mark.parametrize("data", [zlib.compress(b"text")[:-4], zlib.compress(b"text and more")])
def test_compressed_data_of_another_length_is_refused(data) -> None:
    assert decompress("Zlib", zlib.compress(b"text"), 4) == b"text"
    with pytest.raises(ValueError, match="data is"):
        decompress("Zlib", data, 4)


def _one_file(tmp_path: Path, at: int, new: bytes) -> Path:
    """A container of the file ``a/b``, with ``new`` written at ``at`` in its table."""
    toc, data = container({"a/b": b"padTEXT"})
    (tmp_path / "a.utoc").write_bytes(toc[:at] + new + toc[at + len(new) :])
    (tmp_path / "a.ucas").write_bytes(data)
    return tmp_path / "a.utoc"


@pytest.mark.parametrize(
    ("at", "new"),
    [
        pytest.param(44, bytes(4), id="blocks without a size"),
        pytest.param(236, bytes(4), id="a folder beside itself"),
        pytest.param(268, bytes(4), id="a file after itself"),
        pytest.param(177, b"\2", id="a compression method without a name"),
    ],
)
def test_a_damaged_container_is_refused(tmp_path, at, new) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - each damage has a message of its own
        Container(_one_file(tmp_path, at, new)).read("a/b")


def test_a_file_may_start_inside_a_block(tmp_path) -> None:
    place = (3).to_bytes(5, "big") + (4).to_bytes(5, "big")
    assert Container(_one_file(tmp_path, 156, place)).read("a/b") == b"TEXT"


def test_a_container_whose_data_is_cut_short_is_refused(tmp_path) -> None:
    (tmp_path / "like.utoc").write_bytes(container({})[0])
    packages = [Package(b"package1", b"a" * 70_000, (b"", b""))]
    toc, data = packed_container(tmp_path / "like.utoc", 5, b"identity", packages)
    (tmp_path / "a.utoc").write_bytes(toc)
    (tmp_path / "a.ucas").write_bytes(data[:66_000])
    with pytest.raises(ValueError, match="cut short"):
        Container(tmp_path / "a.utoc")._chunk(0)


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


def test_a_text_whose_empty_namespace_has_its_terminator_is_found() -> None:
    field = bytes(5) + b"\1\0\0\0\0" + packed_string("0F" * 16) + packed_string("つづきから")
    assert [tuple(text) for text in asset_texts(b"\x80?" + field + b"\2\2")] == [
        ("", "0F" * 16, "つづきから")
    ]


def test_text_literals_of_blueprint_code_are_found() -> None:
    def ascii_string(text: str) -> bytes:
        return b"\x1f" + text.encode() + b"\0"

    def wide_string(text: str) -> bytes:
        return b"\x34" + text.encode("utf-16-le") + b"\0\0"

    literal = b"\x29\1" + wide_string("残り {0} 日\n") + ascii_string("AB12") + ascii_string("")
    named = b"\x29\1" + ascii_string("Quit") + wide_string("終了") + ascii_string("UI")
    invariant = b"\x29\2" + ascii_string("debug")
    assert [tuple(text) for text in asset_texts(b"\x0b" + literal + invariant + named)] == [
        ("", "AB12", "残り {0} 日\n"), ("UI", "終了", "Quit"),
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


TABLE_ASSET, DOOR_ASSET = "MyGame/Content/Items.uasset", "MyGame/Content/Door.umap"


def _stored_game(tmp_path: Path, assets: dict[str, bytes], paks: dict[str, bytes]) -> Path:
    """A game whose container holds ``assets``, each a package."""
    toc, data = container(assets, unnamed={6: package_list(dict.fromkeys(assets, ()))})
    shared, shared_data = container({}, unnamed={5: program_objects()})
    return write_game(tmp_path / "game", {
        "MyGame-Windows.pak": hashed_pak(paks),
        "MyGame-Windows.utoc": toc,
        "MyGame-Windows.ucas": data,
        "global.utoc": shared,
        "global.ucas": shared_data,
    })


def test_text_that_no_translation_file_changes_is_changed_in_its_asset(tmp_path) -> None:
    letter = text_field("", "0F" * 16, "手紙")
    plain, tail = packed_string("ドアを開ける"), b"\7tail"
    fields = b"\3\1" + marked_field("音量") + bytes(3) + letter + plain
    game = _stored_game(
        tmp_path,
        {
            TABLE_ASSET: package([(TEXTURE, plain), (TABLE, fields), (BLUEPRINT, tail)]),
            DOOR_ASSET: package([(BLUEPRINT, plain + packed_string("Door"))]),
        },
        {JA: _locres(("UI", "Start", "はじめる"))},
    )
    adapter = UnrealAdapter("ja", "zh-tw")
    start, door, volume = sorted(adapter.extract(game), key=lambda unit: unit.source)
    assert [unit.source for unit in (start, door, volume)] == ["はじめる", "ドアを開ける", "音量"]
    assert sorted(door.engine_ref["assets"]) == [DOOR_ASSET, TABLE_ASSET]

    door.target, volume.target = "開門", "聲音的大小"
    adapter.inject([start, door, volume], game, tmp_path / "out")
    table = (tmp_path / "out" / TABLE_ASSET).read_bytes()
    texture, changed, last = (table[found.start : found.end] for found in exports(table))
    assert texture == plain
    assert changed == (
        b"\3\1" + marked_field("聲音的大小") + bytes(3) + letter
        + packed_string("開門")
    )
    assert last == tail
    assert table.endswith(tail + bytes.fromhex("C1832A9E"))
    assert packed_string("開門") in (tmp_path / "out" / DOOR_ASSET).read_bytes()


def test_a_string_that_code_compares_or_of_another_language_is_left(tmp_path) -> None:
    code = b"\x34" + "釣り".encode("utf-16-le") + b"\0\0"
    strings = ("釣り", "看板", "钓鱼的人们", "낚시를 하자")
    fields = b"".join(packed_string(text) for text in strings)
    game = _stored_game(
        tmp_path, {TABLE_ASSET: package([(FUNCTION, code), (TABLE, fields)])}, {"a": b"b"}
    )
    assert [unit.source for unit in UnrealAdapter("ja").extract(game)] == ["看板"]


def test_stored_text_is_left_in_a_container_newer_than_can_be_written(tmp_path) -> None:
    asset = package([(TABLE, packed_string("看板"))])
    game = _stored_game(
        tmp_path, {TABLE_ASSET: asset}, {JA: _locres(("UI", "Start", "はじめる"))}
    )
    toc = game / "MyGame" / "Content" / "Paks" / "MyGame-Windows.utoc"
    data = bytearray(toc.read_bytes())
    data[16] = 9
    toc.write_bytes(data)
    assert [unit.source for unit in UnrealAdapter("ja").extract(game)] == ["はじめる"]


@pytest.mark.parametrize("language", ["ja", "en"])
def test_a_container_without_its_data_leaves_the_rest_readable(tmp_path, language) -> None:
    letter = {"MyGame/Content/Letter.uasset": text_field("", "A1", "Letter")}
    game = _stored_game(
        tmp_path,
        {TABLE_ASSET: package([(TABLE, packed_string("看板"))])},
        {JA: _locres(("UI", "Start", "はじめる"))} | letter,
    )
    (game / "MyGame" / "Content" / "Paks" / "MyGame-Windows.ucas").unlink()
    (unit,) = UnrealAdapter(language).extract(game)
    assert unit.source == {"ja": "はじめる", "en": "Letter"}[language]


def test_texts_of_different_places_have_different_ids(tmp_path) -> None:
    pak = hashed_pak({JA: _locres(("a\\", "b,c", "一"), ("a,b", "c", "二"))})
    game = write_game(tmp_path / "game", {"MyGame-Windows.pak": pak})
    first, second = UnrealAdapter("ja").extract(game)
    assert first.id != second.id


def test_a_translation_with_no_language_to_take_is_refused(tmp_path) -> None:
    game = write_game(tmp_path / "game", {"MyGame-Windows.pak": hashed_pak({
        EN: _locres(("", "A1", "Old letter")),
        "MyGame/Content/Letter.uasset": text_field("", "A1", "古い手紙"),
    })})
    adapter = UnrealAdapter("und", "en")
    (unit,) = adapter.extract(game)
    unit.target = "Letter"
    with pytest.raises(InvalidProject, match="no place"):
        adapter.inject([unit], game, tmp_path / "out")


def test_what_a_class_says_of_itself_is_no_text() -> None:
    paths = {TABLE: "/Script/UMG.TextBlock", TEXTURE: "/Script/UMG.WidgetBlueprintGeneratedClass"}
    data = package([(TABLE, b""), (TEXTURE, b""), (BLUEPRINT, b"")])
    classes = Classes(paths, "MyGame")
    assert [classes.holds_text(found) for found in exports(data)] == [True, False, True]


@pytest.mark.parametrize("damage", [b"", b"\0" * 60, "short"])
def test_a_package_laid_out_in_an_unknown_way_is_refused(damage) -> None:
    data = package([(TABLE, b"data")])[:-6] if damage == "short" else damage
    with pytest.raises(ValueError, match="package"):
        exports(data)


def test_a_written_container_gives_back_its_packages(tmp_path) -> None:
    like, _ = container({})
    (tmp_path / "like.utoc").write_bytes(like)
    packages = [
        Package(b"package1", b"a" * 70_000, (b"needed_1needed_2", b"")),
        Package(b"package2", b"b", (b"", b"shader hash 20 bytes")),
    ]
    toc, data = packed_container(tmp_path / "like.utoc", 5, b"identity", packages)
    (tmp_path / "a.utoc").write_bytes(toc)
    (tmp_path / "a.ucas").write_bytes(data)
    written = Container(tmp_path / "a.utoc")
    assert written.list_version == 5
    assert written.packages() == packages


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
