"""Pixel Game Maker MV: resource encryption and the text resources in project.json."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bokucho.application.contracts import ProgressEvent
from bokucho.application.errors import InvalidProject, JobCancelled
from bokucho.detect import detect
from bokucho.engines import pgmmv, pgmmv_crypto
from bokucho.engines.pgmmv import IMAGES, INFO, PROJECT, PgmmvAdapter, game_root
from bokucho.model import TextUnit
from bokucho.patcher.core import RECORD, backup_path, sha256_of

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


def test_a_backup_equal_to_the_game_file_does_not_stop_extraction(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    backup_path(root / PROJECT).write_bytes((root / PROJECT).read_bytes())
    assert len(PgmmvAdapter().extract(root)) == 2


@pytest.mark.parametrize("record", ["{damaged", "[]", '{"added": [], "compiled": []}'])
def test_text_beside_a_record_that_cannot_be_read_is_not_extracted(tmp_path, pgmmv_game, record):
    root = pgmmv_game(tmp_path / "game", game_project())
    (root / RECORD).write_text(record, encoding="utf-8")
    with pytest.raises(InvalidProject, match="cannot be read"):
        PgmmvAdapter().extract(root)


def _patched(root: Path, text: str) -> Path:
    """Put a patch's translation in place as the patcher does; return the original's backup."""
    path = root / PROJECT
    original = path.read_bytes()
    backup_path(path).write_bytes(original)
    project = game_project()
    project["textList"][1]["children"][0]["text"]["ja_JP"] = text
    path.write_bytes(pgmmv_crypto.encrypt(json.dumps(project).encode(), KEY))
    _write_record(root, sha256_of(backup_path(path)), sha256_of(path))
    return backup_path(path)


def _write_record(root: Path, original: str, compiled: str, name: str = PROJECT) -> None:
    record = {"added": [], "originals": {name: original}, "compiled": {name: compiled}}
    (root / RECORD).write_text(json.dumps(record), encoding="utf-8")


def test_an_original_the_patch_compiled_unchanged_is_extracted(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    digest = sha256_of(root / PROJECT)
    _write_record(root, digest, digest)
    assert PgmmvAdapter().extract(root)[0].source == "Hello\nthere"


def test_a_backup_that_is_not_the_recorded_original_is_not_extracted(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    backup = _patched(root, "translated")
    assert PgmmvAdapter().extract(root)[0].source == "Hello\nthere"
    backup.write_bytes(b"another file")
    with pytest.raises(InvalidProject, match="may carry a patch"):
        PgmmvAdapter().extract(root)


def test_a_backup_reached_through_a_link_is_not_extracted(tmp_path, pgmmv_game, symlink):
    root = pgmmv_game(tmp_path / "game", game_project())
    backup = _patched(root, "translated")
    symlink(backup, backup.replace(tmp_path / "outside.json"))
    with pytest.raises(InvalidProject, match="may carry a patch"):
        PgmmvAdapter().extract(root)


@pytest.mark.parametrize("info", ["{broken", "[]", '{"key": 5}', '{"key": "AAAA"}'])
def test_a_game_whose_key_cannot_be_read_is_refused(tmp_path, pgmmv_game, info):
    root = pgmmv_game(tmp_path / "game", game_project())
    (root / INFO).write_text(info, encoding="utf-8")
    with pytest.raises(InvalidProject, match="info.json cannot be read"):
        PgmmvAdapter().extract(root)
    with pytest.raises(InvalidProject, match="info.json cannot be read"):
        PgmmvAdapter.unpack_images(root, tmp_path / "unpacked" / "img")


def test_a_truncated_project_json_is_refused(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    (root / PROJECT).write_bytes((root / PROJECT).read_bytes()[:-1])
    with pytest.raises(InvalidProject, match="truncated"):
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


def test_injection_into_a_patched_game_starts_from_the_original(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    _patched(root, "an earlier translation")
    out = tmp_path / "out"
    PgmmvAdapter().inject(_units(root, {"text:3": "分數"}), root, out)
    greet, score = read_project(out / PROJECT)["textList"][1]["children"]
    assert (greet["text"]["ja_JP"], score["text"]["ja_JP"]) == ("Hello\nthere", "分數")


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
    _write_record(root, sha256_of(backup_path(patched)), sha256_of(patched), f"{IMAGES}/3.png")
    (root / IMAGES / "notes.txt").write_text("not a picture")
    out = tmp_path / "unpacked" / "img"
    PgmmvAdapter.unpack_images(root, out)
    unpacked = {
        p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()
    }
    assert unpacked == {"1.png": b"one", "3.png": b"three", "ui/2.jpg": b"two"}
    assert PgmmvAdapter.packed_archive(root / "player.exe") == root / IMAGES


@pytest.mark.parametrize("recorded", [False, True])
def test_a_picture_beside_a_backup_that_is_not_its_original_is_refused(
    tmp_path, pgmmv_game, recorded
):
    root = pgmmv_game(tmp_path / "game", game_project())
    _pictures(root, {"1.png": b"translated"})
    picture = root / IMAGES / "1.png"
    backup_path(picture).write_bytes(b"another picture")
    if recorded:
        _write_record(root, "0" * 64, sha256_of(picture), f"{IMAGES}/1.png")
    out = tmp_path / "unpacked" / "img"
    with pytest.raises(InvalidProject, match="1.png may carry a patch"):
        PgmmvAdapter.unpack_images(root, out)
    assert not out.exists()


def test_a_scan_cancelled_beside_another_leaves_that_one_whole(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    _pictures(root, {"1.png": b"one", "2.png": b"two"})
    out = tmp_path / "unpacked" / "img"

    class Cancelled:
        def raise_if_cancelled(self) -> None:
            raise JobCancelled("stopped")

    class ScansAgain:
        def publish(self, event: ProgressEvent) -> None:
            with pytest.raises(JobCancelled):
                PgmmvAdapter.unpack_images(root, out, token=Cancelled())

    PgmmvAdapter.unpack_images(root, out, ScansAgain())
    assert sorted(path.name for path in out.iterdir()) == ["1.png", "2.png"]
    assert sorted(path.name for path in out.parent.iterdir()) == ["img", "img.sha256"]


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


def test_pictures_are_unpacked_again_once_the_key_is_corrected(tmp_path, pgmmv_game):
    root = pgmmv_game(tmp_path / "game", game_project())
    _pictures(root, {"1.png": b"one"})
    info = root / INFO
    right = info.read_bytes()
    info.write_text("{}", encoding="utf-8")
    out = tmp_path / "unpacked" / "img"
    PgmmvAdapter.unpack_images(root, out)
    assert (out / "1.png").read_bytes() != b"one"
    info.write_bytes(right)
    PgmmvAdapter.unpack_images(root, out)
    assert (out / "1.png").read_bytes() == b"one"


@pytest.mark.parametrize(
    ("linked", "said"),
    [
        (f"{IMAGES}/ui/1.png", "is a link"),
        (f"{IMAGES}/ui/1.png.bak", "may carry a patch"),
        (INFO, "is a link"),
    ],
)
def test_a_file_that_is_a_link_is_not_read_for_the_pictures(
    tmp_path, pgmmv_game, symlink, linked, said
):
    root = pgmmv_game(tmp_path / "game", game_project())
    _pictures(root, {"ui/1.png": b"one", "ui/1.png.bak": b"original"})
    if not linked.endswith(".bak"):
        (root / IMAGES / "ui" / "1.png.bak").unlink()
    symlink(root / linked, (root / linked).replace(tmp_path / "outside"))
    out = tmp_path / "unpacked" / "img"
    with pytest.raises(InvalidProject, match=said):
        PgmmvAdapter.unpack_images(root, out)
    assert not out.exists()


def test_the_game_is_detected_by_its_resources(tmp_path, pgmmv_game):
    top = detect(pgmmv_game(tmp_path / "game", game_project()))[0]
    assert top.engine == "pgmmv" and top.supported
    assert top.evidence == ["Resources/data/project.json", "Resources/data/info.json"]
