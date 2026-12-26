"""Install and restore an Unreal Engine translation: one ``_P.pak`` beside the game's archives,
with the assets whose own text changed in it, or in a container where the game has containers.

The engine mounts every archive in ``Content/Paks`` whose name ends in ``_P`` above the
others, so its files replace theirs of the same name and no game file changes.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from zipfile import BadZipFile, ZipFile

from bokucho.patcher.core import (
    SPARE_BYTES,
    FolderState,
    Log,
    PatchError,
    State,
    _refusal,
    _rewrite,
    link_on_the_way,
    sha256_of,
)
from bokucho.patcher.mount import BACKUP, UNREAL, _hash, _load, _target
from bokucho.patcher.payload import Patch, safe_parts

if TYPE_CHECKING:
    from bokucho.engines.unreal import UnrealGame
    from bokucho.engines.unreal_pak import Footer

PAKS = "Content/Paks"
_STATE = f"{BACKUP}/state.json"
_TAIL = 1 << 20
_ARCHIVE = ("_P.pak", "_P.utoc", "_P.ucas")
_FILL = re.compile(r"fonts/fill-\d+\.ttf")


def archive_identity(path: Path) -> str:
    """A digest of the size and end of ``path``, where an archive keeps its table of files.

    A game's archives take many gigabytes, too many to read in full.
    """
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - _TAIL))
        return hashlib.sha256(str(size).encode() + stream.read()).hexdigest()


def _in_paks(name: object, ending: str | tuple[str, ...]) -> bool:
    if not isinstance(name, str):
        return False
    parts = safe_parts(name)
    return len(parts) >= 4 and "/".join(parts[1:3]) == PAKS and name.endswith(ending)


@dataclass(frozen=True)
class _Contents:
    #: The files to add, by path from the game folder.
    files: dict[str, bytes]
    #: The identity of each game archive the patch was made for.
    checks: dict[str, str]
    #: What to add to each face of the game's fonts, by the font's path in the archives.
    fills: dict[str, list[bytes | None]]
    #: The translations of the texts an asset stores, by the asset's path in the archives and
    #: then by the text's form and source.
    texts: dict[str, dict[tuple[str, str], str]]

    @property
    def pak(self) -> str:
        return next(name for name in self.files if name.endswith(".pak"))


def _texts(metadata: dict) -> dict[str, dict[tuple[str, str], str]]:
    texts = {
        name: {(form, source): target for form, source, target in changes}
        for name, changes in metadata.get("texts", {}).items()
    }
    for targets in texts.values():
        if not all(isinstance(part, str) for key, to in targets.items() for part in (*key, to)):
            raise ValueError("Invalid Unreal Engine patch")
    return texts


def _contents(data: bytes) -> _Contents:
    with ZipFile(io.BytesIO(data)) as archive:
        metadata = json.loads(archive.read("mount.json"))
        fonts, checks = metadata.get("fonts", {}), metadata["checks"]
        if not isinstance(fonts, dict) or not isinstance(checks, dict):
            raise ValueError("Invalid Unreal Engine patch")
        fills = {fill for faces in fonts.values() for fill in faces if fill is not None}
        names = set(archive.namelist()) - {"mount.json", *fills}
        if (
            metadata.get("kind") != UNREAL
            or len({PurePosixPath(name).with_suffix("") for name in names}) != 1
            or sum(name.endswith(".pak") for name in names) != 1
            or not all(_in_paks(name, _ARCHIVE) for name in names)
            or not all(_FILL.fullmatch(fill) for fill in fills)
            or not checks
            or not all(_in_paks(name, "") and _hash(digest) for name, digest in checks.items())
        ):
            raise ValueError("Invalid Unreal Engine patch")
        return _Contents(
            {name: archive.read(name) for name in sorted(names)},
            checks,
            {
                name: [None if fill is None else archive.read(fill) for fill in faces]
                for name, faces in fonts.items()
            },
            _texts(metadata),
        )


def _record(folder: Path) -> dict | None:
    path = _target(folder, _STATE)
    if not path.is_file():
        return None
    record = _load(path)
    if record["kind"] != UNREAL or not _hash(record["payload"]) or not record["files"]:
        raise ValueError("Invalid restore record")
    for name, digest in record["files"].items():
        if not _in_paks(name, _ARCHIVE) or not _hash(digest):
            raise ValueError("Invalid restore record")
        _target(folder, name)
    return record


def installed_paks(folder: Path) -> frozenset[str]:
    """The archives in ``folder`` that a Bokucho patch added: they are not the game's own.

    A record that cannot be read is a ``ValueError``.
    """
    try:
        record = _record(folder)
    except (OSError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"{_STATE} cannot be read") from error
    return frozenset() if record is None else frozenset(record["files"])


def _completed(folder: Path, contents: _Contents, log: Log) -> dict[str, bytes]:
    """The files to add, with what is made from the player's own game in them."""
    from bokucho.engines.unreal import UnrealGame

    if not contents.fills and not contents.texts:
        return contents.files
    files, added = dict(contents.files), {}
    changed = False
    try:
        game = UnrealGame(folder)
        _refuse_links(folder, game)
        game.files  # noqa: B018 - opens the archives
    except Exception as error:  # noqa: BLE001 - the rest of the translation applies
        log(f"讀不到遊戲封包（{error}），略過補字與素材內的文字；其他翻譯照常套用。")
    else:
        if contents.fills:
            added = _filled_fonts(game, contents, log)
        if contents.texts:
            assets, packages = _translated_assets(game, contents, log)
            changed = bool(assets or packages)
            added |= assets
            files |= packages
        files[contents.pak] = _with_files(contents.files[contents.pak], added)
    if contents.texts and not changed and not _has_locres(contents):
        raise PatchError("這個補丁的翻譯都在遊戲素材裡，但沒有一個素材能改寫，所以沒有套用。")
    return files


def _refuse_links(folder: Path, game: UnrealGame) -> None:
    """Refuse an archive folder with a link in it: what it leads to may not be the game's."""
    for path in game.folder.rglob("*"):
        if link_on_the_way(folder, path) is not None:
            raise ValueError(f"{path.name} is a link")


def _has_locres(contents: _Contents) -> bool:
    files, _ = _unpacked(contents.files[contents.pak])
    return any(name.endswith(".locres") for name in files)


def _unpacked(data: bytes) -> tuple[dict[str, bytes], Footer]:
    """The files of the archive ``data``, and how it ends."""
    from bokucho.engines.unreal_pak import Pak

    with TemporaryDirectory() as folder_name:
        path = Path(folder_name) / "patch.pak"
        path.write_bytes(data)
        pak = Pak(path)
        return {name: pak.read(name) for name in pak.names()}, pak.footer


def _with_files(pak: bytes, added: dict[str, bytes]) -> bytes:
    from bokucho.engines.unreal_pak import packed_pak

    if not added:
        return pak
    files, footer = _unpacked(pak)
    return packed_pak(files | added, footer)


def _translated_assets(
    game: UnrealGame, contents: _Contents, log: Log
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """The game's own assets with the texts they store translated: those of its ``.pak``
    files, and the container of the others."""
    from bokucho.engines.unreal_iostore import Container, packed_container

    log("正在翻譯遊戲素材內的文字。")
    assets: dict[str, bytes] = {}
    packages, version = [], 0
    for name, targets in contents.texts.items():
        try:
            changed = game.retexted(name, targets)
            archive = game.files[name.casefold()].archive
            if isinstance(archive, Container):
                packages += [archive.package(*file) for file in changed.items()]
                version = archive.list_version
            else:
                assets |= changed
        except Exception as error:  # noqa: BLE001 - the rest of the translation applies
            log(f"無法翻譯 {name} 內的文字（{error}），略過；其他翻譯照常套用。")
    if not packages:
        return assets, {}
    path = PurePosixPath(contents.pak)
    identity = hashlib.sha256(contents.pak.encode()).digest()[:8]
    toc, data = packed_container(game.shared, version, identity, packages)
    return assets, {str(path.with_suffix(".utoc")): toc, str(path.with_suffix(".ucas")): data}


def _filled_fonts(game: UnrealGame, contents: _Contents, log: Log) -> dict[str, bytes]:
    """The game's own fonts with the characters they lack added, without those that cannot
    be: the translation applies."""
    from bokucho.engines.unreal_font import filled_font

    log("正在補上遊戲字型缺的字。")
    filled = {}
    for name, fills in contents.fills.items():
        try:
            filled[name] = filled_font(game.files[name.casefold()].read(), fills)
        except Exception as error:  # noqa: BLE001 - a font fill never stops the translation
            log(f"無法補上 {name} 缺的字（{error}），略過補字；翻譯照常套用。")
    return filled


def inspect_unreal(folder: Path, patch: Patch) -> FolderState:
    assert patch.mount is not None
    try:
        contents = _contents(patch.mount)
        record = _record(folder)
        if record is not None:
            installed = record["payload"] == hashlib.sha256(patch.mount).hexdigest() and all(
                (path := _target(folder, name)).is_file() and sha256_of(path) == digest
                for name, digest in record["files"].items()
            )
            return FolderState(State.PATCHED if installed else State.UNKNOWN, True)
        originals = {_target(folder, name): digest for name, digest in contents.checks.items()}
        if not all(path.is_file() for path in originals):
            return FolderState(State.MISSING, False)
        if any(_target(folder, name).exists() for name in contents.files) or any(
            archive_identity(path) != digest for path, digest in originals.items()
        ):
            return FolderState(State.UNKNOWN, False)
        return FolderState(State.ORIGINAL, False)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, BadZipFile):
        return FolderState(State.UNKNOWN, False)


def install_unreal(folder: Path, patch: Patch, log: Log | None = None) -> None:
    assert patch.mount is not None
    if inspect_unreal(folder, patch).state is not State.ORIGINAL:
        raise PatchError(
            "不是補丁對應的 Unreal Engine 遊戲版本，或已套用補丁。請先還原，再重新套用。"
        )
    contents = _contents(patch.mount)
    completed = _completed(folder, contents, log or (lambda _: None))
    # The engine mounts a container only beside its .pak, so the .pak goes in last.
    files = dict(sorted(completed.items(), key=lambda file: file[0].endswith(".pak")))
    backup = _target(folder, BACKUP)
    # A patcher stopped before it wrote its record leaves an empty folder.
    if backup.exists() and (not backup.is_dir() or any(backup.iterdir())):
        raise PatchError(".bokucho-backup 已存在，請先還原或移到別處。")
    if shutil.disk_usage(folder).free < sum(map(len, files.values())) + SPARE_BYTES:
        raise PatchError("磁碟空間不足，無法安裝補丁。")
    record = {
        "kind": UNREAL,
        "payload": hashlib.sha256(patch.mount).hexdigest(),
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    created: list[Path] = []
    try:
        backup.mkdir(exist_ok=True)
        for name, content in ({_STATE: json.dumps(record).encode()} | files).items():
            _target(folder, name)
            _rewrite(folder / name, content, new=True, unique=True)
            created.append(folder / name)
    except BaseException as error:
        try:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            if backup.is_dir():
                backup.rmdir()
        except OSError as cleanup:
            raise PatchError(
                f"安裝失敗且暫存檔無法清除，請保留 .bokucho-backup。（{cleanup}）"
            ) from error
        if isinstance(error, PatchError):
            raise
        if isinstance(error, PermissionError):
            raise _refusal(error, folder) from error
        raise PatchError(f"補丁安裝失敗，遊戲檔案沒有被改動。（{error}）") from error


def restore_unreal(folder: Path) -> list[str]:
    """Take the added files away; return the names of those that changed since, and stay.

    The record keeps those that stay: they are still not the game's own archives."""
    try:
        record = _record(folder)
        if record is None:
            raise PatchError("找不到有效的 .bokucho-backup 還原備份。")
        left = {}
        for name, digest in reversed(record["files"].items()):
            path = _target(folder, name)
            if path.is_file() and sha256_of(path) != digest:
                left[name] = digest
            else:
                path.unlink(missing_ok=True)
        if left:
            remaining = json.dumps(record | {"files": left}).encode()
            _rewrite(folder / _STATE, remaining, unique=True)
            return list(left)
        backup = _target(folder, BACKUP)
        (backup / "state.json").unlink()
        if not any(backup.iterdir()):
            backup.rmdir()
        return []
    except PatchError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise PatchError(f"還原失敗，請保留 .bokucho-backup 再試一次。（{error}）") from error
