"""Install and restore an Unreal Engine translation: one ``_P.pak`` beside the game's archives.

The engine mounts every archive in ``Content/Paks`` whose name ends in ``_P`` above the
others, so its files replace theirs of the same name and no game file changes.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from bokucho.patcher.core import SPARE_BYTES, FolderState, PatchError, State, _refusal, sha256_of
from bokucho.patcher.mount import BACKUP, UNREAL, _hash, _load, _target
from bokucho.patcher.payload import Patch, safe_parts

PAKS = "Content/Paks"
_STATE = f"{BACKUP}/state.json"
_TAIL = 1 << 20


def archive_identity(path: Path) -> str:
    """A digest of the size and end of ``path``, where an archive keeps its table of files.

    A game's archives take many gigabytes, too many to read in full.
    """
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - _TAIL))
        return hashlib.sha256(str(size).encode() + stream.read()).hexdigest()


def _in_paks(name: object, ending: str) -> bool:
    if not isinstance(name, str):
        return False
    parts = safe_parts(name)
    return len(parts) >= 4 and "/".join(parts[1:3]) == PAKS and name.endswith(ending)


def _contents(data: bytes) -> tuple[str, bytes, dict[str, str]]:
    """The archive's path and bytes, and the identity of the game archives it was made for."""
    with ZipFile(io.BytesIO(data)) as archive:
        metadata = json.loads(archive.read("mount.json"))
        names = [name for name in archive.namelist() if name != "mount.json"]
        checks = metadata["checks"]
        if (
            metadata.get("kind") != UNREAL
            or len(names) != 1
            or not _in_paks(names[0], "_P.pak")
            or not isinstance(checks, dict)
            or not checks
            or not all(_in_paks(name, "") and _hash(digest) for name, digest in checks.items())
        ):
            raise ValueError("Invalid Unreal Engine patch")
        return names[0], archive.read(names[0]), checks


def _record(folder: Path) -> dict | None:
    path = _target(folder, _STATE)
    if not path.is_file():
        return None
    record = _load(path)
    if (
        record["kind"] != UNREAL
        or not _hash(record["payload"])
        or not _in_paks(record["pak"], "_P.pak")
        or not _hash(record["sha256"])
    ):
        raise ValueError("Invalid restore record")
    _target(folder, record["pak"])
    return record


def installed_paks(folder: Path) -> frozenset[str]:
    """The archives in ``folder`` that a Bokucho patch added: they are not the game's own.

    A record that cannot be read is a ``ValueError``.
    """
    try:
        record = _record(folder)
    except (OSError, KeyError, TypeError) as error:
        raise ValueError(f"{_STATE} cannot be read") from error
    return frozenset() if record is None else frozenset({record["pak"]})


def inspect_unreal(folder: Path, patch: Patch) -> FolderState:
    assert patch.mount is not None
    try:
        name, data, checks = _contents(patch.mount)
        record = _record(folder)
        pak = _target(folder, name)
        if record is not None:
            installed = (
                record["payload"] == hashlib.sha256(patch.mount).hexdigest()
                and pak.is_file()
                and pak.read_bytes() == data
            )
            return FolderState(State.PATCHED if installed else State.UNKNOWN, True)
        originals = {_target(folder, original): digest for original, digest in checks.items()}
        if not all(path.is_file() for path in originals):
            return FolderState(State.MISSING, False)
        if pak.exists() or any(
            archive_identity(path) != digest for path, digest in originals.items()
        ):
            return FolderState(State.UNKNOWN, False)
        return FolderState(State.ORIGINAL, False)
    except (OSError, ValueError, KeyError, TypeError, BadZipFile):
        return FolderState(State.UNKNOWN, False)


def install_unreal(folder: Path, patch: Patch) -> None:
    assert patch.mount is not None
    if inspect_unreal(folder, patch).state is not State.ORIGINAL:
        raise PatchError(
            "不是補丁對應的 Unreal Engine 遊戲版本，或已套用補丁。請先還原，再重新套用。"
        )
    name, data, _ = _contents(patch.mount)
    pak = _target(folder, name)
    backup = _target(folder, BACKUP)
    if backup.exists():
        raise PatchError(".bokucho-backup 已存在，請先還原或移到別處。")
    if shutil.disk_usage(folder).free < len(data) + SPARE_BYTES:
        raise PatchError("磁碟空間不足，無法安裝補丁。")
    record = {
        "kind": UNREAL,
        "payload": hashlib.sha256(patch.mount).hexdigest(),
        "pak": name,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    created: list[Path] = []
    try:
        backup.mkdir()
        for path, content in ((backup / "state.json", json.dumps(record).encode()), (pak, data)):
            with path.open("xb") as stream:
                created.append(path)
                stream.write(content)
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
        if isinstance(error, PermissionError):
            raise _refusal(error, folder) from error
        raise PatchError(f"補丁安裝失敗，遊戲檔案沒有被改動。（{error}）") from error


def restore_unreal(folder: Path) -> list[str]:
    """Take the archive away; return its name when it changed since, and stays."""
    try:
        record = _record(folder)
        if record is None:
            raise PatchError("找不到有效的 .bokucho-backup 還原備份。")
        pak = _target(folder, record["pak"])
        left = []
        if pak.is_file() and sha256_of(pak) != record["sha256"]:
            left.append(record["pak"])
        else:
            pak.unlink(missing_ok=True)
        backup = _target(folder, BACKUP)
        (backup / "state.json").unlink()
        if not any(backup.iterdir()):
            backup.rmdir()
        return left
    except PatchError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise PatchError(f"還原失敗，請保留 .bokucho-backup 再試一次。（{error}）") from error
