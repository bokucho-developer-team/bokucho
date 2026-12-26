"""Text that Unreal Engine 4 packages in ``.pak`` archives store for every language."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from bokucho.engines.unreal import UnrealAdapter
from bokucho.engines.unreal_binary import packed_string
from bokucho.engines.unreal_cooked import MARKED, PLAIN, code_strings, retexted, stored_texts
from unreal_archives import DATA_AFTER, Cooked, hashed_pak, marked_field, text_field, write_game

ITEM = "MyGame/Content/Item.uasset"
TABLE_CLASS = "/Script/Engine.DataTable"
NONE = bytes(8)


def _strings(*texts: str) -> bytes:
    return struct.pack("<I", len(texts)) + b"".join(map(packed_string, texts))


def _old_marked(text: str) -> bytes:
    """A text marked as the same in every language before 4.23: it has no key."""
    return struct.pack("<Ib", 2, 0) + bytes(8) + packed_string(text)


def _package(line: str, name: str, note: str) -> bytes:
    """A package that holds each of the texts in more than one place."""
    cooked = Cooked()
    lines = [
        cooked.field("Say", "StrProperty", packed_string(text))
        + cooked.field("Place", "StructProperty", b"\xff" * 12, "Vector")
        + cooked.field("Localizable", "TextProperty", text_field("", "0F" * 16, "手紙"))
        + NONE
        for text in (line, "Door", line)
    ]
    table = cooked.field("Shown", "BoolProperty", b"") + NONE + struct.pack("<2I", 0, 2)
    for row in ("One", "Two"):
        table += cooked.name(row) + cooked.structs("Lines", *lines)
        table += cooked.field("Name", "TextProperty", marked_field(name)) + NONE
    cooked.add(TABLE_CLASS, table)

    numbered = struct.pack("<3I", 0, 1, 7) + cooked.field(
        "Say", "StrProperty", packed_string(line)
    ) + NONE
    blueprint = (
        cooked.field("Lines", "ArrayProperty", _strings(line, "", note), "StrProperty")
        + cooked.field("ById", "MapProperty", numbered, "IntProperty", "StructProperty")
        + cooked.field("Old", "TextProperty", _old_marked(name))
        + cooked.field("Empty", "TextProperty", struct.pack("<Ib", 0, -1))
        + NONE + struct.pack("<3i", 0, 5, 5) + DATA_AFTER + b"shape"
    )  # fmt: skip
    cooked.add("", blueprint)
    cooked.add("/Script/Engine.Texture2D", NONE + packed_string("絵") + b"\7")
    return b"".join(cooked.files())


def test_each_text_is_found_by_its_type() -> None:
    data = _package("ドアを開ける", "音量", "鍵")
    row = [(PLAIN, "ドアを開ける")] * 2 + [(MARKED, "音量")]
    assert [(text.form, text.text) for text in stored_texts(data)] == [
        *row, *row, (PLAIN, "ドアを開ける"), (PLAIN, "鍵"), (PLAIN, "ドアを開ける"),
        (MARKED, "音量"),
    ]


def test_a_changed_package_is_the_one_the_engine_would_cook() -> None:
    data = _package("ドアを開ける", "音量", "鍵")
    changed = retexted(data, {(PLAIN, "ドアを開ける"): "開門", (MARKED, "音量"): "聲音的大小"})
    assert changed == _package("開門", "聲音的大小", "鍵")


@pytest.mark.parametrize("class_path", ["/Script/MyGame.Item", TABLE_CLASS])
def test_a_number_that_equals_its_own_place_is_kept(class_path: str) -> None:
    cooked = Cooked()
    numbers = struct.pack("<3I", 4, 1, 4) + DATA_AFTER
    fields = cooked.field("Say", "StrProperty", packed_string("看板だ"))
    fields += cooked.field("Numbers", "ArrayProperty", numbers, "IntProperty") + NONE
    if class_path == TABLE_CLASS:
        fields = NONE + struct.pack("<2I", 0, 1) + cooked.name("One") + fields
    cooked.add(class_path, fields)
    data = b"".join(cooked.files())
    at = data.index(numbers[:12])
    changed = retexted(data, {(PLAIN, "看板だ"): "這是招牌"})
    assert data[at : at + 20] in changed


def test_a_text_that_is_gone_is_refused() -> None:
    with pytest.raises(ValueError, match="no longer there"):
        retexted(_package("一", "二", "三"), {(PLAIN, "四"): "4"})


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda data: b"", id="empty"),
        pytest.param(lambda data: data[:-40], id="cut short"),
        pytest.param(lambda data: data[:4] + struct.pack("<i", -8) + data[8:], id="version 5"),
        pytest.param(lambda data: data[:60] + b"\1" + data[61:], id="tables moved"),
        pytest.param(
            lambda data: data[:45] + struct.pack("<i", -4) + data[49:], id="names before the start"
        ),
    ],
)
def test_a_package_laid_out_in_an_unknown_way_is_refused(damage) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - each damage has a message of its own
        stored_texts(damage(_package("一", "二", "三")))


def test_strings_of_code_are_told_apart() -> None:
    cooked = Cooked()
    code = b"\x34" + "釣り".encode("utf-16-le") + b"\0\0"
    cooked.add("/Script/CoreUObject.Function", NONE + code)
    cooked.add("", NONE + b"\x34" + "看板".encode("utf-16-le") + b"\0\0")
    assert list(code_strings(b"".join(cooked.files()))) == ["釣り"]


def _item(*texts: str) -> tuple[bytes, bytes]:
    cooked = Cooked()
    code = b"\x34" + "釣り".encode("utf-16-le") + b"\0\0"
    cooked.add("/Script/CoreUObject.Function", NONE + code)
    lines = cooked.field("Lines", "ArrayProperty", _strings(*texts), "StrProperty")
    cooked.add("/Script/MyGame.Item", lines + NONE)
    return cooked.files()


@pytest.mark.parametrize("split", [True, False], ids=["with .uexp", "one file"])
def test_a_line_written_into_an_asset_of_a_pak_is_translated(tmp_path: Path, split) -> None:
    def files(*texts: str) -> dict[str, bytes]:
        asset, objects = _item(*texts)
        if not split:
            return {ITEM: asset + objects}
        return {ITEM: asset, ITEM.replace(".uasset", ".uexp"): objects}

    # Code names the first, and the last is another language's.
    game = write_game(tmp_path / "game", {
        "MyGame-WindowsNoEditor.pak": hashed_pak(files("釣り", "看板だ", "낚시를 하자"))
    })
    adapter = UnrealAdapter("ja", "zh-tw")
    (unit,) = adapter.extract(game)
    assert (unit.source, unit.engine_ref["assets"]) == ("看板だ", [ITEM])

    unit.target = "這是招牌"
    adapter.inject([unit], game, tmp_path / "out")
    written = {
        path.relative_to(tmp_path / "out").as_posix(): path.read_bytes()
        for path in (tmp_path / "out").rglob("*") if path.is_file()
    }
    assert written == files("釣り", "這是招牌", "낚시를 하자")


def test_a_string_that_only_the_code_of_another_package_names_is_left(tmp_path: Path) -> None:
    cooked = Cooked()
    code = b"\x34" + "看板だ".encode("utf-16-le") + b"\0\0"
    cooked.add("/Script/CoreUObject.Function", NONE + code)
    asset, objects = _item("看板だ", "開けて")
    script, functions = cooked.files()
    files = {
        ITEM: asset + objects,
        "MyGame/Content/Code.uasset": script,
        "MyGame/Content/Code.uexp": functions,
    }
    game = write_game(tmp_path / "game", {"MyGame-WindowsNoEditor.pak": hashed_pak(files)})
    assert [unit.source for unit in UnrealAdapter("ja").extract(game)] == ["開けて"]


def test_a_package_with_data_in_a_file_of_its_own_is_left(tmp_path: Path) -> None:
    asset, objects = _item("看板だ")
    letter = {"MyGame/Content/Letter.uasset": text_field("", "A1", "手紙")}
    files = {ITEM: asset + objects, ITEM.replace(".uasset", ".ubulk"): b"data"} | letter
    game = write_game(tmp_path / "game", {"MyGame-WindowsNoEditor.pak": hashed_pak(files)})
    assert [unit.source for unit in UnrealAdapter("ja").extract(game)] == ["手紙"]
