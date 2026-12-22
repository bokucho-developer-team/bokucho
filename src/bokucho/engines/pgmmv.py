"""Pixel Game Maker MV — the text resources in ``Resources/data/project.json``."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from bokucho.application.contracts import (
    CancellationToken,
    NeverCancelled,
    NullProgressSink,
    ProgressEvent,
    ProgressLevel,
    ProgressSink,
)
from bokucho.application.errors import InvalidProject
from bokucho.engines import pgmmv_crypto
from bokucho.engines.base import EngineAdapter, recorded, unpacked_from, unpacked_stamp
from bokucho.model import Context, TextUnit
from bokucho.patcher.core import backup_path, holds, link_on_the_way, sha256_of

PROJECT = "Resources/data/project.json"
INFO = "Resources/data/info.json"
FONTS = "Resources/fonts"
IMAGES = "Resources/img"
SOURCE_FILE = "project.json"
_PICTURES = (".png", ".jpg", ".jpeg", ".bmp")

_NULL_PROGRESS = NullProgressSink()
_NEVER_CANCELLED = NeverCancelled()


def game_root(game_path: Path) -> Path:
    """The folder holding ``Resources``: the game folder, its ``Resources``, or a file in it."""
    path = Path(game_path)
    folder = path if path.is_dir() else path.parent
    for candidate in (folder, folder.parent):
        if (candidate / PROJECT).is_file():
            return candidate
    raise InvalidProject(f"No Pixel Game Maker MV game here: {folder / PROJECT} is missing.")


def unlinked(root: Path, path: Path) -> Path:
    """``path``, refused when a link leads it out of the game folder."""
    if (link := link_on_the_way(root, path)) is not None:
        raise InvalidProject(
            f"{link.relative_to(root).as_posix()} is a link, and Bokucho reads a game's files "
            "only from inside its folder. Move the real file or folder there."
        )
    return path


def resource_key(root: Path) -> bytes | None:
    """The game's resource key, or None when ``info.json`` holds none."""
    info = unlinked(root, root / INFO)
    if not info.is_file():
        return None
    try:
        return pgmmv_crypto.game_key(info.read_bytes())
    except (AttributeError, TypeError, ValueError) as exc:
        raise InvalidProject(f"{INFO} cannot be read: {exc}") from exc


def original_file(root: Path, name: str) -> Path:
    """The game's own file at ``name``: its backup while a patch's translation is in place."""
    path = unlinked(root, root / name)
    backup = backup_path(path)
    backed_up = os.path.lexists(backup)
    compiled = recorded(root, name, "compiled")
    if compiled is None and not backed_up:
        return path
    digest = sha256_of(path)
    original = recorded(root, name, "originals")
    if digest == original:
        return path
    if digest == compiled:
        if original and holds(root, f"{name}.bak", original):
            return backup
    elif not backed_up or holds(root, f"{name}.bak", digest):
        return path
    raise InvalidProject(
        f"{name} may carry a patch. Restore the original game first; if the game was "
        f"updated since, move {backup.name} away."
    )


def load_project(root: Path) -> tuple[dict[str, Any], bool]:
    """The game's own ``project.json`` as data, and whether the game keeps it encrypted."""
    data = original_file(root, PROJECT).read_bytes()
    encrypted = pgmmv_crypto.is_encrypted(data)
    key = resource_key(root) if encrypted else None
    try:
        return json.loads(pgmmv_crypto.decrypt(data, key).decode("utf-8-sig")), encrypted
    except ValueError as exc:
        raise InvalidProject(f"{PROJECT} cannot be read: {exc}") from exc


def dump_project(project: dict[str, Any], root: Path, encrypted: bool) -> bytes:
    """``project`` as the game reads ``project.json``."""
    plain = json.dumps(project, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return pgmmv_crypto.encrypt(plain, resource_key(root)) if encrypted else plain


def leaves(items: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """Every entry of an editor list, folders opened."""
    for item in items:
        if item.get("folder"):
            yield from leaves(item.get("children") or [])
        else:
            yield item


def main_locale(project: dict[str, Any]) -> str:
    """The language the game shows its text resources in."""
    info = project.get("gameInformation") or {}
    return info.get("mainLanguage") or project.get("initialLocale") or "ja_JP"


def font_settings(font: dict[str, Any], locale: str) -> dict[str, Any]:
    """A font entry as the game draws it in ``locale``."""
    return {**font, **(font.get("localeSettings") or {}).get(locale, {})}


def font_files(project: dict[str, Any], locale: str) -> dict[int, str]:
    """The file under the game root of each TrueType font; an image font draws only the
    letters of its picture and has none."""
    files = {}
    for font in leaves(project.get("fontList") or []):
        drawn = font_settings(font, locale)
        if not drawn.get("imageFontFlag") and drawn.get("fontName"):
            files[font["id"]] = f"{FONTS}/{drawn['fontName']}.ttf"
    return files


def original_pictures(root: Path) -> list[tuple[str, Path]]:
    """Each picture of ``Resources/img`` by its path from there, read from the original a
    patch replaced when there is one."""
    folder = root / IMAGES
    pictures = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.suffix.lower() in _PICTURES:
            name = path.relative_to(folder).as_posix()
            pictures.append((name, original_file(root, f"{IMAGES}/{name}")))
    return pictures


def _unpack_picture(source: Path, target: Path, key: bytes | None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(pgmmv_crypto.decrypt(source.read_bytes(), key))


def _unpack_pictures(
    pictures: list[tuple[str, Path]],
    folder: Path,
    key: bytes | None,
    sink: ProgressSink,
    token: CancellationToken,
) -> None:
    """Write each picture, decrypted, to ``folder``; one that is damaged is left out."""
    total = len(pictures)
    for index, (name, path) in enumerate(pictures, start=1):
        token.raise_if_cancelled()
        event = ProgressEvent("engine.unpack", index, total, "engine.unpack.progress", detail=name)
        try:
            _unpack_picture(path, folder / name, key)
        except ValueError as exc:
            event = ProgressEvent(
                "engine.unpack",
                index,
                total,
                "engine.unpack.entry.skipped",
                level=ProgressLevel.WARNING,
                detail=f"{name}: {exc}",
            )
        sink.publish(event)


class PgmmvAdapter(EngineAdapter):
    """Adapter for Pixel Game Maker MV games, encrypted or not."""

    name = "pgmmv"

    @classmethod
    def game_root(cls, game_path: Path) -> Path | None:
        """``None``: the image track reads the game's pictures decrypted."""
        return None

    @classmethod
    def packed_archive(cls, game_path: Path) -> Path:
        """The picture folder, whose name the decrypted pictures' folder takes."""
        return game_root(game_path) / IMAGES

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
        """Write every picture of ``Resources/img``, decrypted, to ``destination``.

        A game keeps all its pictures there, so ``image_folders`` and ``skip_images`` are
        ignored.
        """
        del image_folders, skip_images
        root = game_root(game_path)
        key = resource_key(root)
        pictures = original_pictures(root)
        listed = [(name, path.stat().st_size, path.stat().st_mtime_ns) for name, path in pictures]
        read_with = [key.hex() if key else None, listed]
        stamp = hashlib.sha256(json.dumps(read_with).encode()).hexdigest()
        if unpacked_from(destination, stamp):
            return
        # Scans of one project may overlap, so each fills a folder of its own.
        staging = destination.with_name(f"{destination.name}.{uuid4().hex}.partial")
        staging.mkdir(parents=True)
        try:
            _unpack_pictures(pictures, staging, key, sink, token)
            unpacked_stamp(destination).unlink(missing_ok=True)
            if destination.exists():
                shutil.rmtree(destination)
            staging.replace(destination)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        unpacked_stamp(destination).write_text(stamp, encoding="ascii")

    def extract(
        self,
        game_path: Path,
        sink: ProgressSink = _NULL_PROGRESS,
        token: CancellationToken = _NEVER_CANCELLED,
    ) -> list[TextUnit]:
        del sink
        root = game_root(game_path)
        project, _ = load_project(root)
        token.raise_if_cancelled()
        locale = main_locale(project)
        fonts = font_files(project, locale)
        units = []
        for entry in leaves(project.get("textList") or []):
            text = (entry.get("text") or {}).get(locale)
            if not isinstance(text, str) or not text:
                continue
            ref = {"file": SOURCE_FILE, "text": entry["id"], "locale": locale}
            if font := fonts.get(entry.get("fontId", -1)):
                ref["font"] = font
            units.append(
                TextUnit(
                    id=f"text:{entry['id']}",
                    source=text,
                    context=Context(scene=entry.get("name") or None),
                    engine_ref=ref,
                )
            )
        if not units:
            raise InvalidProject(f"{PROJECT} holds no text resource in {locale}.")
        return units

    def inject(
        self,
        units: list[TextUnit],
        game_path: Path,
        out_path: Path,
        sink: ProgressSink = _NULL_PROGRESS,
        token: CancellationToken = _NEVER_CANCELLED,
    ) -> None:
        del sink
        root = game_root(game_path)
        project, encrypted = load_project(root)
        token.raise_if_cancelled()
        translated = {
            (unit.engine_ref.get("text"), unit.engine_ref.get("locale")): unit.target
            for unit in units
            if unit.target and unit.engine_ref.get("file") == SOURCE_FILE
        }
        for entry in leaves(project.get("textList") or []):
            texts = entry.get("text") or {}
            for locale in texts:
                target = translated.get((entry.get("id"), locale))
                if target is not None:
                    texts[locale] = target
        out = Path(out_path) / PROJECT
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(dump_project(project, root, encrypted))
