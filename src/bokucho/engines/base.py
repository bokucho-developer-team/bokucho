"""``EngineAdapter`` — plugin seam #1 (extract / inject)."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path

from bokucho.application.contracts import (
    CancellationToken,
    NeverCancelled,
    NullProgressSink,
    ProgressSink,
)
from bokucho.application.errors import InvalidProject
from bokucho.model import TextUnit
from bokucho.patcher.core import RECORD, backup_path, read_record

_NULL_PROGRESS = NullProgressSink()
_NEVER_CANCELLED = NeverCancelled()


def archive_digest(archive: Path) -> str:
    """The SHA-256 an unpacked cache of ``archive`` is stamped with."""
    with archive.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpacked_stamp(cache: Path) -> Path:
    """The file naming the digest of the archive ``cache`` was unpacked from."""
    return cache.with_name(f"{cache.name}.sha256")


def unpacked_from(cache: Path, digest: str) -> bool:
    """Whether ``cache`` holds the archive whose digest is ``digest``."""
    stamp = unpacked_stamp(cache)
    return cache.is_dir() and stamp.is_file() and stamp.read_text(encoding="ascii") == digest


def recorded(folder: Path, name: str, field: str) -> str | None:
    """The digest the patcher recorded in ``folder`` for the file ``name`` under ``field``:
    what it was, in ``originals``, or what it became, in ``compiled``."""
    try:
        record = read_record(folder)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        record = None
    digests = record.get(field, {}) if isinstance(record, dict) else None
    if isinstance(digests, dict):
        digest = digests.get(name)
        if name not in digests or isinstance(digest, str):
            return digest
    # A link there is not read. It, or a record not as the patcher writes it, is not taken
    # for none: the file may carry a patch, and must not be read as the game's own.
    raise InvalidProject(
        f"{RECORD} in the game folder cannot be read. Restore the original game with "
        "its patch first, or move the file away."
    )


def _compiled(archive: Path) -> str | None:
    """The digest the patcher recorded for the ``archive`` it compiled, if it recorded one."""
    return recorded(archive.parent, archive.name, "compiled")


def holds_original(cache: Path, archive: Path, digest: str) -> bool:
    """Whether ``cache`` holds ``archive``, or the original a patch applied to it replaced.

    An archive that may carry a patch is refused unless its original is what
    ``cache`` holds: the translation must never be unpacked as source.
    """
    if unpacked_from(cache, digest):
        return True
    backup = backup_path(archive)
    compiled = _compiled(archive)
    if compiled == digest:
        if backup.is_file() and unpacked_from(cache, archive_digest(backup)):
            return True
        raise InvalidProject(
            f"{archive.name} carries this project's patch, and the original it replaced was "
            "never unpacked here. Restore the original game file first."
        )
    if compiled is None and cache.exists() and backup.is_file():
        if archive_digest(backup) != digest:
            raise InvalidProject(
                f"{archive.name} is not the game this project unpacked, and {backup.name} "
                "beside it is another file. If a patch was applied to this game, restore the "
                f"original first; if the game was updated, move {backup.name} away."
            )
    return False


class NoPixelFont(FileNotFoundError):
    """The game draws its text with a system face: it has no ``.lft`` of its own."""


class EngineAdapter(ABC):
    """Abstract base class for engine adapters."""

    name: str = ""

    @classmethod
    def game_root(cls, game_path: Path) -> Path | None:
        """``game_path`` as a directory of files, or ``None`` to unpack first."""
        return game_path if game_path.is_dir() else None

    @classmethod
    def packed_archive(cls, game_path: Path) -> Path:
        """The file ``game_path`` unpacks from when ``game_root`` is ``None``."""
        return game_path

    @classmethod
    def unpack_images(
        cls,
        game_path: Path,
        destination: Path,
        sink: ProgressSink = _NULL_PROGRESS,
        token: CancellationToken = _NEVER_CANCELLED,
        *,
        image_folders: Sequence[str] | None = None,
        skip_images: Sequence[str] = (),
    ) -> None:
        """Write the pictures a packed game keeps inside other files to ``destination``.

        Most engines keep their pictures as files, which extraction unpacks with the text.
        ``image_folders`` and ``skip_images`` choose pictures where an engine can.
        """
        del game_path, destination, sink, token, image_folders, skip_images

    @abstractmethod
    def extract(
        self,
        game_path: Path,
        sink: ProgressSink = _NULL_PROGRESS,
        token: CancellationToken = _NEVER_CANCELLED,
    ) -> list[TextUnit]:
        """Extract translatable text from ``game_path``."""
        raise NotImplementedError

    @abstractmethod
    def inject(
        self,
        units: list[TextUnit],
        game_path: Path,
        out_path: Path,
        sink: ProgressSink = _NULL_PROGRESS,
        token: CancellationToken = _NEVER_CANCELLED,
    ) -> None:
        """Write translated ``units`` back into the game."""
        raise NotImplementedError
