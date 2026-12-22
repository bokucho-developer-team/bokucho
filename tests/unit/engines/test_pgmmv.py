"""Pixel Game Maker MV: resource encryption and the text resources in project.json."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bokucho.application.contracts import ProgressEvent
from bokucho.application.errors import InvalidProject
from bokucho.detect import detect
from bokucho.engines import pgmmv, pgmmv_crypto
from bokucho.engines.pgmmv import IMAGES, PROJECT, PgmmvAdapter, game_root
from bokucho.model import TextUnit
from bokucho.patcher.core import backup_path

KEY = b"GameResourceKey17"


def game_project() -> dict:
    font = {"imageFontFlag": False, "fontName": "Maru", "localeSettings": {}}
    return {
        "initialLocale": "ja_JP",
        "gameInformation": {"mainLanguage": "ja_JP", "language": ["ja_JP"]},
        "fontList": [
            {"id": 1, "folder": False, "imageFontFlag": True, "fontName": ""},
            {"id": 2, "folder": False, **font},
        ],
        "textList": [
            {"id": 1, "name": "empty", "fontId": 2, "text": {}, "folder": False},
            {
                "id": 9,
                "name": "talk",
                "folder": True,
                "children": [
                    {
                        "id": 2,
                        "name": "greet",
                        "fontId": 2,
                        "text": {"ja_JP": "Hello\nthere"},
                        "folder": False,
                    },
                    {
                        "id": 3,
                        "name": "score",
                        "fontId": 1,
                        "text": {"ja_JP": "Score"},
                        "folder": False,
                    },
                ],
            },
        ],
        "wallDetectionOverlapMargin": 0.6,
    }


def read_project(path: Path, key: bytes | None = KEY) -> dict:
    return json.loads(pgmmv_crypto.decrypt(path.read_bytes(), key))


@pytest.mark.parametrize(
    ("size", "expected"),
    [(16, "9f589f5cf6122c32b6bfec2f2ae8c35a"), (32, "57ff739d4dc92c1bd7fc01700cc8216f")],
)
def test_twofish_matches_the_published_vectors(size, expected):
    cipher = pgmmv_crypto.Twofish(bytes(size))
    assert cipher.encrypt_cbc(bytes(16), bytes(16)).hex() == expected
    assert cipher.decrypt_cbc(bytes.fromhex(expected), bytes(16)) == bytes(16)


def test_decryption_without_numpy_reads_the_same(monkeypatch):
    plain = bytes(range(256)) * 9
    sealed = pgmmv_crypto.encrypt(plain, KEY)
    monkeypatch.setattr(pgmmv_crypto, "_np", None)
    assert pgmmv_crypto.decrypt(sealed, KEY) == plain


@pytest.mark.parametrize("key", [KEY, b"short", None])
def test_a_resource_round_trips_behind_its_header(key):
    plain = bytes(range(256)) * 3 + b"tail"
    sealed = pgmmv_crypto.encrypt(plain, key)
    assert sealed[:3] == b"enc" and sealed[3] == -len(plain) % 16
    assert (len(sealed) - 4) % 16 == 0
    assert pgmmv_crypto.decrypt(sealed, key) == plain


def test_a_file_is_enciphered_with_a_key_mixed_with_its_length():
    one, other = pgmmv_crypto.encrypt(b"a" * 16, KEY), pgmmv_crypto.encrypt(b"a" * 17, KEY)
    assert one[4:20] != other[4:20]


def test_a_plain_file_is_read_as_it_is():
    assert pgmmv_crypto.decrypt(b'{"a": 1}', KEY) == b'{"a": 1}'


def test_the_key_is_the_string_info_json_seals(tmp_path, pgmmv_game):
    info = pgmmv_game(tmp_path, game_project(), KEY) / "Resources" / "data" / "info.json"
    assert pgmmv_crypto.game_key(info.read_bytes()) == KEY
    assert pgmmv_crypto.game_key(b'{"title": "t"}') is None


def test_a_truncated_resource_is_refused():
    with pytest.raises(ValueError, match="truncated"):
        pgmmv_crypto.decrypt(pgmmv_crypto.encrypt(b"abc", KEY)[:-1], KEY)


@pytest.mark.parametrize("where", ["", "Resources", "player.exe"])
def test_the_game_root_is_found_from_the_folder_its_resources_or_its_program(
    tmp_path, where, pgmmv_game
):
    root = pgmmv_game(tmp_path / "game", game_project())
    assert game_root(root / where if where else root) == root


def test_a_folder_without_project_json_is_not_a_game(tmp_path):
    with pytest.raises(InvalidProject, match="project.json"):
        game_root(tmp_path)


def test_extraction_reads_the_main_language_of_every_text_resource(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    units = PgmmvAdapter().extract(root)
    assert [(u.id, u.source, u.context.scene) for u in units] == [
        ("text:2", "Hello\nthere", "greet"),
        ("text:3", "Score", "score"),
    ]
    assert units[0].engine_ref == {
        "file": "project.json",
        "text": 2,
        "locale": "ja_JP",
        "font": "Resources/fonts/Maru.ttf",
    }
    assert "font" not in units[1].engine_ref


def test_a_font_drawn_otherwise_in_the_main_language_is_followed(tmp_path, pgmmv_game):
    project = game_project()
    project["fontList"][1]["localeSettings"] = {"ja_JP": {"fontName": "Gothic"}}
    units = PgmmvAdapter().extract(pgmmv_game(tmp_path / "game", project))
    assert units[0].engine_ref["font"] == "Resources/fonts/Gothic.ttf"


def test_a_project_without_text_is_refused(tmp_path, pgmmv_game):
    project = game_project()
    project["textList"] = []
    with pytest.raises(InvalidProject, match="no text resource"):
        PgmmvAdapter().extract(pgmmv_game(tmp_path / "game", project))


def test_text_beside_a_backup_no_record_explains_is_not_extracted(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    backup_path(root / PROJECT).write_bytes(b"another file")
    with pytest.raises(InvalidProject, match="may carry a patch"):
        PgmmvAdapter().extract(root)


def _units(root: Path, targets: dict[str, str]) -> list[TextUnit]:
    units = PgmmvAdapter().extract(root)
    for unit in units:
        unit.target = targets.get(unit.id, "")
    return units


def test_injection_writes_translations_encrypted_and_keeps_the_rest(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    out = tmp_path / "out"
    PgmmvAdapter().inject(_units(root, {"text:2": "你好\n朋友"}), root, out)
    written = (out / PROJECT).read_bytes()
    assert pgmmv_crypto.is_encrypted(written)
    expected = game_project()
    expected["textList"][1]["children"][0]["text"]["ja_JP"] = "你好\n朋友"
    assert read_project(out / PROJECT) == expected


def test_a_plain_game_gets_a_plain_project_json(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project(), key=None)
    out = tmp_path / "out"
    PgmmvAdapter().inject(_units(root, {"text:3": "分數"}), root, out)
    written = json.loads((out / PROJECT).read_bytes())
    assert written["textList"][1]["children"][1]["text"]["ja_JP"] == "分數"


def _pictures(root: Path, pictures: dict[str, bytes], key: bytes | None = KEY) -> None:
    for name, data in pictures.items():
        path = root / IMAGES / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pgmmv_crypto.encrypt(data, key) if key else data)


def test_the_pictures_unpack_decrypted_and_patched_ones_from_their_originals(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    _pictures(root, {"1.png": b"one", "ui/2.jpg": b"two", "3.png": b"three"})
    patched = root / IMAGES / "3.png"
    patched.replace(backup_path(patched))
    patched.write_bytes(pgmmv_crypto.encrypt(b"translated", KEY))
    (root / IMAGES / "notes.txt").write_text("not a picture")
    out = tmp_path / "unpacked" / "img"
    PgmmvAdapter.unpack_images(root, out)
    unpacked = {
        p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()
    }
    assert unpacked == {"1.png": b"one", "3.png": b"three", "ui/2.jpg": b"two"}
    assert PgmmvAdapter.packed_archive(root / "player.exe") == root / IMAGES


def test_an_unreadable_picture_is_skipped_and_the_rest_unpack(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    _pictures(root, {"1.png": b"one", "2.png": b"two"})
    broken = root / IMAGES / "2.png"
    broken.write_bytes(broken.read_bytes()[:-1])
    events: list[ProgressEvent] = []

    class Sink:
        def publish(self, event: ProgressEvent) -> None:
            events.append(event)

    out = tmp_path / "unpacked" / "img"
    PgmmvAdapter.unpack_images(root, out, Sink())
    assert (out / "1.png").read_bytes() == b"one" and not (out / "2.png").exists()
    assert [e.message_key for e in events] == [
        "engine.unpack.progress",
        "engine.unpack.entry.skipped",
    ]


def test_pictures_a_disk_error_cut_short_are_unpacked_again(tmp_path, pgmmv_game, monkeypatch):
    root = pgmmv_game(tmp_path / "game", game_project())
    _pictures(root, {"1.png": b"one"})
    out = tmp_path / "unpacked" / "img"

    def failing(*_):
        raise PermissionError("held open")

    with monkeypatch.context() as patched:
        patched.setattr(pgmmv, "_unpack_picture", failing)
        with pytest.raises(PermissionError):
            PgmmvAdapter.unpack_images(root, out)
    assert not out.exists()
    PgmmvAdapter.unpack_images(root, out)
    assert (out / "1.png").read_bytes() == b"one"


def test_the_game_is_detected_by_its_resources(tmp_path, pgmmv_game):
    top = detect(pgmmv_game(tmp_path / "game", game_project()))[0]
    assert top.engine == "pgmmv" and top.supported
    assert top.evidence == ["Resources/data/project.json", "Resources/data/info.json"]
