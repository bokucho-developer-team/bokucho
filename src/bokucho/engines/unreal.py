"""Unreal Engine 4 and 5 — the localizable text in ``Content/Paks``."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cached_property
from hashlib import sha256
from pathlib import Path

from bokucho.application.contracts import (
    CancellationToken,
    NeverCancelled,
    NullProgressSink,
    ProgressEvent,
    ProgressLevel,
    ProgressSink,
)
from bokucho.application.errors import InvalidProject
from bokucho.engines import unreal_cooked, unreal_iostore, unreal_pak, unreal_strings
from bokucho.engines.base import EngineAdapter
from bokucho.engines.unreal_binary import opens
from bokucho.engines.unreal_iostore import Container
from bokucho.engines.unreal_keys import candidate_keys, game_programs, parse_key
from bokucho.engines.unreal_locres import Locres, Text, packed_locres, read_locres, source_hash
from bokucho.engines.unreal_package import program_classes
from bokucho.engines.unreal_pak import Pak
from bokucho.engines.unreal_text import asset_texts
from bokucho.language import matches_source_language, normalize_language_tag
from bokucho.model import Context, TextUnit
from bokucho.patcher.payload import safe_parts
from bokucho.patcher.unreal_mount import PAKS, installed_paks

_NULL_PROGRESS = NullProgressSink()
_NEVER_CANCELLED = NeverCancelled()

#: From ``Binaries/Win64`` the game folder is three folders up.
_LEVELS = 4
_ENGINE = "Engine"
_PATCH = re.compile(r"(?P<base>.*?)(?:_(?P<number>\d+))?_P", re.IGNORECASE)
_LOCRES = re.compile(
    r"(?P<folder>.+/Content/Localization/(?P<target>[^/]+))/(?P<culture>[^/]+)/[^/]+\.locres",
    re.IGNORECASE,
)
_PACKAGES = (".uasset", ".umap")
_ASSETS = (*_PACKAGES, ".uexp")
#: Data beside a package, which says where it lies by where the package's objects end.
_BULK = (".ubulk", ".uptnl")
_ASSETS_PER_EVENT = 100
#: Longer than the header of most packages.
_HEADER = 1 << 16
#: How an asset and a ``.locres`` start.
_KNOWN_STARTS = (bytes.fromhex("C1832A9E"), bytes.fromhex("0E147475"))
_CULTURES = {"zh-tw": "zh-Hant", "zh-cn": "zh-Hans"}

Archive = Pak | Container


def mount_order(path: Path) -> int:
    """How far above the plain archives the engine puts ``path``: ``_P`` by its number."""
    match = _PATCH.fullmatch(path.stem)
    if match is None:
        return 0
    return int(match["number"] or 0) + 1


@dataclass(frozen=True)
class _File:
    name: str
    archive: Archive

    def read(self) -> bytes:
        try:
            return self.archive.read(self.name)
        except (OSError, ValueError) as exc:
            raise InvalidProject(
                f"{self.name} in {self.archive.path.name} cannot be read: {exc}."
            ) from exc


class UnrealGame:
    """One game's archives, opened with the key its program carries when they need one."""

    def __init__(self, game_path: Path, aes_key: str = "") -> None:
        self.root, self.project = _find_game(Path(game_path))
        try:
            self._configured = [parse_key(aes_key)] if aes_key.strip() else []
        except ValueError as exc:
            raise InvalidProject(f"[engine] {exc}.") from exc
        #: The archives that could not be opened, and why.
        self.closed: list[str] = []

    @property
    def folder(self) -> Path:
        return self.root / self.project / PAKS

    @cached_property
    def paths(self) -> list[Path]:
        """The game's own archives, each before those that override it."""
        try:
            installed = installed_paks(self.root)
        except ValueError as exc:
            raise InvalidProject(
                f"The game folder may hold a patch, but {exc}. Restore the original game with "
                "its patch first, or move the .bokucho-backup folder away."
            ) from exc
        found = [
            path
            for path in self.folder.rglob("*")
            if path.suffix.lower() in (".pak", ".utoc") and path.is_file()
            and path.relative_to(self.root).as_posix() not in installed
        ]
        return sorted(found, key=lambda path: (mount_order(path), path.name.casefold()))

    @cached_property
    def _keys(self) -> list[bytes]:
        """The configured key, or everything in the game's programs that may be one."""
        if self._configured:
            return self._configured
        folders = [*sorted((self.root / self.project / "Binaries").glob("Win*")), self.root]
        return [key for program in game_programs(folders) for key in candidate_keys(program)]

    @cached_property
    def archives(self) -> list[Archive]:
        opened = []
        for path in self.paths:
            try:
                opened.append(self._open(path))
            except (OSError, ValueError) as exc:
                self.closed.append(f"{path.name}: {exc}")
        if not opened:
            raise InvalidProject(
                "None of the game's archives can be opened (" + "; ".join(self.closed[:3]) + "). "
                "If they are encrypted and Bokucho finds no key in the game's program, set "
                "[engine] aes_key in project.toml."
            )
        return opened

    def _open(self, path: Path) -> Archive:
        kind, module = (
            (Pak, unreal_pak) if path.suffix.lower() == ".pak" else (Container, unreal_iostore)
        )
        sample = module.index_sample(path)
        if sample is None and kind is Container:
            return Container(path)
        if sample is not None:
            return kind(path, next((key for key in self._keys if opens(key, sample)), None))
        pak = Pak(path)
        if (name := pak.encrypted_file(_ASSETS + (".locres",))) is not None:
            pak.key = next((key for key in self._keys if _reads(pak, name, key)), None)
        return pak

    @cached_property
    def files(self) -> dict[str, _File]:
        """Each file the game sees, by lowercase path: the engine ignores case."""
        files: dict[str, _File] = {}
        for archive in self.archives:
            for name in archive.removed:
                files.pop(name.casefold(), None)
            files.update((name.casefold(), _File(name, archive)) for name in archive.names())
        return files

    @cached_property
    def shared(self) -> Path:
        """The container that describes the program, in a game that uses containers."""
        return self.folder / "global.utoc"

    @cached_property
    def classes(self) -> unreal_strings.Classes | None:
        """The classes of the game's program, or None when they cannot be read."""
        if not self.shared.is_file():
            return None
        for key in (None, *self._keys):
            try:
                objects = Container(self.shared, key).only(unreal_iostore.PROGRAM_OBJECTS)
                return unreal_strings.Classes(program_classes(objects), self.project)
            except (OSError, ValueError, LookupError):
                continue
        return None

    def rewritable(self, file: _File) -> bool:
        """Whether the text stored in ``file`` can be changed there."""
        if isinstance(file.archive, Pak):
            return file.name.lower().endswith(_PACKAGES) and not any(
                self._beside(file, ending) for ending in _BULK
            )
        if self.classes is None:
            return False
        try:
            return file.archive.list_version > 0
        except (OSError, ValueError):
            return False

    def _beside(self, file: _File, ending: str) -> _File | None:
        """The file that holds another part of the package ``file``."""
        return self.files.get(f"{file.name.rpartition('.')[0]}{ending}".casefold())

    def _whole(self, file: _File, start: bytes) -> bytes:
        """A package in a ``.pak`` that starts with ``start``, the objects kept beside it
        included."""
        objects = self._beside(file, ".uexp")
        return start + objects.archive.read(objects.name) if objects else start

    def may_store_text(self, file: _File) -> bool:
        """Whether the package ``file`` has fields of text, or code that may spell one out,
        told from its header where that spares reading the rest."""
        if isinstance(file.archive, Container):
            return True
        try:
            start = file.archive.read(file.name, _HEADER)
            size = unreal_cooked.header_size(start)
            if size > len(start):
                start = file.archive.read(file.name, size)
        except (OSError, ValueError):  # reading all of it says what is wrong
            return True
        return unreal_cooked.may_store_text(start)

    def stored(self, file: _File, data: bytes) -> tuple[dict[tuple[str, str], None], set[str]]:
        """The texts that the package ``file``, which holds ``data``, stores for every
        language, by form and text, and the strings its code spells out; a ``ValueError``
        when it is laid out in a way that is not known."""
        if isinstance(file.archive, Container):
            assert self.classes is not None
            texts = dict.fromkeys(
                (text.form, text.text) for text in unreal_strings.stored_texts(data, self.classes)
            )
            return texts, set(unreal_strings.code_strings(data, self.classes))
        if not unreal_cooked.may_store_text(data):
            return {}, set()
        whole = self._whole(file, data)
        texts = dict.fromkeys((text.form, text.text) for text in unreal_cooked.stored_texts(whole))
        return texts, set(unreal_cooked.code_strings(whole))

    def retexted(self, name: str, targets: Mapping[tuple[str, str], str]) -> dict[str, bytes]:
        """The files of the package ``name`` with the texts it stores replaced, by form and
        text; a ``ValueError`` when it does not hold them all."""
        file = self.files.get(name.casefold())
        if file is None or not self.rewritable(file):
            raise ValueError(f"{name} is not there or cannot be changed")
        start = file.archive.read(file.name)
        if isinstance(file.archive, Container):
            assert self.classes is not None
            return {file.name: unreal_strings.retexted(start, self.classes, targets)}
        data = unreal_cooked.retexted(self._whole(file, start), targets)
        objects = self._beside(file, ".uexp")
        if objects is None:
            return {file.name: data}
        return {file.name: data[: len(start)], objects.name: data[len(start) :]}

    def own_files(self) -> Iterator[_File]:
        """The files that are the game's, not the engine's."""
        prefix = f"{_ENGINE}/".casefold()
        return (file for name, file in sorted(self.files.items()) if not name.startswith(prefix))

    def locres(self) -> dict[str, dict[str, _File]]:
        """Each localization target's files, by its folder and then by culture."""
        targets: dict[str, dict[str, _File]] = {}
        for file in self.own_files():
            if match := _LOCRES.fullmatch(file.name):
                targets.setdefault(match["folder"], {})[match["culture"]] = file
        return targets

    def patch_name(self) -> str:
        """The path of an archive that overrides every one of the game's own.

        The engine mounts an archive named ``_<number>_P`` above those without the ending,
        a higher number above a lower one.
        """
        paks = [path for path in self.paths if path.suffix.lower() == ".pak"]
        stem = paks[0].stem if paks else self.project
        if match := _PATCH.fullmatch(stem):
            stem = match["base"]
        number = max(mount_order(path) for path in self.paths)
        return f"{self.project}/{PAKS}/{stem}_{number}_P.pak"


def _reads(pak: Pak, name: str, key: bytes) -> bool:
    pak.key = key
    try:
        return pak.read(name).startswith(_KNOWN_STARTS)
    except ValueError:
        return False


def _find_game(path: Path) -> tuple[Path, str]:
    """The folder a game is started from, and the project folder in it that holds ``Content``."""
    folder = path if path.is_dir() else path.parent
    for root in (folder, *folder.parents)[:_LEVELS]:
        for paks in sorted(root.glob(f"*/{PAKS}")):
            project = paks.parents[1].name
            if project != _ENGINE and any(paks.rglob("*.pak")):
                return root, project
    raise InvalidProject(
        f"No Unreal Engine game here: {folder} has no <game>/{PAKS} folder with .pak files."
    )


def _culture(cultures: dict[str, _File], language: str) -> str | None:
    """The culture folder that holds ``language``."""
    tags = {normalize_language_tag(culture): culture for culture in sorted(cultures, reverse=True)}
    if language in tags:
        return tags[language]
    primary = language.split("-")[0]
    if primary in tags:
        return tags[primary]
    regions = sorted(tag for tag in tags if language == primary == tag.split("-")[0])
    return tags[regions[0]] if regions else None


def _parsed(file: _File) -> Locres:
    try:
        return read_locres(file.read())
    except ValueError as exc:
        raise InvalidProject(f"{file.name} cannot be read: {exc}.") from exc


def _unit(place: str, namespace: str, key: str, source: str, ref: dict[str, str]) -> TextUnit:
    escaped = namespace.replace("\\", "\\\\").replace(",", "\\,")
    return TextUnit(
        id=f"{place}:{escaped},{key}",
        source=source,
        context=Context(scene=namespace or None),
        engine_ref={**ref, "namespace": namespace, "key": key},
    )


class UnrealAdapter(EngineAdapter):
    """Adapter for packaged Unreal Engine 4 and 5 games, encrypted or not."""

    name = "unreal"

    def __init__(
        self, source_lang: str = "ja", target_lang: str = "zh-tw", aes_key: str = ""
    ) -> None:
        self.source_lang = normalize_language_tag(source_lang)
        self.target_lang = normalize_language_tag(target_lang)
        self.aes_key = aes_key

    def game(self, game_path: Path) -> UnrealGame:
        return UnrealGame(game_path, self.aes_key)

    def extract(
        self,
        game_path: Path,
        sink: ProgressSink = _NULL_PROGRESS,
        token: CancellationToken = _NEVER_CANCELLED,
    ) -> list[TextUnit]:
        """The game's ``.locres`` text in the source language, or, when it has none, the text
        inside its assets; then the text its assets store for every language."""
        game = self.game(game_path)
        token.raise_if_cancelled()
        files = game.files
        for problem in game.closed:
            sink.publish(
                ProgressEvent(
                    "extract", 0, len(files), "extract.file.unreadable",
                    level=ProgressLevel.WARNING, detail=problem,
                )
            )
        units = self._locres_units(game)
        units += self._asset_units(game, not units, sink, token)
        if not units:
            languages = sorted({culture for target in game.locres().values() for culture in target})
            raise InvalidProject(
                f"This game holds no localizable text in {self.source_lang}."
                + (f" Its languages are: {', '.join(languages)}." if languages else "")
            )
        return units

    def _locres_units(self, game: UnrealGame) -> list[TextUnit]:
        units = []
        for folder, cultures in game.locres().items():
            culture = _culture(cultures, self.source_lang)
            if culture is None:
                continue
            file = cultures[culture]
            ref = {
                "file": folder.rsplit("/", 1)[-1],
                "locres": file.name,
                "archive": file.archive.path.relative_to(game.root).as_posix(),
            }
            units.extend(
                _unit(file.name, text.namespace, text.key, text.text, ref)
                for text in _parsed(file).texts
                if text.text
            )
        return units

    def _asset_units(
        self, game: UnrealGame, localizable: bool, sink: ProgressSink, token: CancellationToken
    ) -> list[TextUnit]:
        """The text in the game's assets: what the assets store for every language, and what
        can be localized when ``localizable`` asks for it."""
        assets = [
            file
            for file in game.own_files()
            if file.name.lower().endswith(_ASSETS) and (localizable or game.rewritable(file))
        ]
        units: dict[tuple[str, str], TextUnit] = {}
        stored = _StoredTexts(game, self.source_lang)
        for index, file in enumerate(assets, start=1):
            token.raise_if_cancelled()
            try:
                data = file.read() if localizable or game.may_store_text(file) else b""
            except InvalidProject as exc:
                sink.publish(
                    ProgressEvent(
                        "extract", index, len(assets), "extract.file.unreadable",
                        level=ProgressLevel.WARNING, detail=str(exc),
                    )
                )
                continue
            ref = {
                "file": "assets",
                "asset": file.name,
                "archive": file.archive.path.relative_to(game.root).as_posix(),
            }
            for text in asset_texts(data) if localizable else ():
                # The engine keeps one translation for each namespace and key.
                units.setdefault((text.namespace, text.key), _unit("assets", *text, ref))
            stored.add(file, data, ref)
            if index % _ASSETS_PER_EVENT == 0 or index == len(assets):
                sink.publish(
                    ProgressEvent(
                        "extract", index, len(assets), "extract.file.read", detail=file.name
                    )
                )
        return [*units.values(), *stored.units()]

    def inject(
        self,
        units: list[TextUnit],
        game_path: Path,
        out_path: Path,
        sink: ProgressSink = _NULL_PROGRESS,
        token: CancellationToken = _NEVER_CANCELLED,
    ) -> None:
        """Write the ``.locres`` files and the assets that show the translation, by path from
        the game folder."""
        del sink
        game = self.game(game_path)
        by_locres: dict[str, list[TextUnit]] = {}
        in_assets = []
        assets = {}
        for name, targets in stored_targets(units).items():
            token.raise_if_cancelled()
            try:
                assets |= game.retexted(name, targets)
            except (OSError, ValueError) as exc:
                raise InvalidProject(f"{name}: {exc}; extract the text again.") from exc
        for unit in units:
            if not unit.target or unit.kind == "image" or "form" in unit.engine_ref:
                continue
            if locres := unit.engine_ref.get("locres"):
                by_locres.setdefault(locres, []).append(unit)
            else:
                in_assets.append(unit)
        written = {}
        for name, translated in by_locres.items():
            token.raise_if_cancelled()
            written[name] = _translated(game, name, translated)
        if in_assets:
            locres = _asset_locres(in_assets)
            written.update(dict.fromkeys(self._free_locres(game), locres))
        packed = {name: packed_locres(locres) for name, locres in written.items()}
        for name, data in (packed | assets).items():
            try:
                path = Path(out_path).joinpath(*safe_parts(name))
            except ValueError as exc:
                raise InvalidProject(f"The game's archive names an unsafe path: {name}") from exc
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def _free_locres(self, game: UnrealGame) -> list[str]:
        """Where the translation of a game without text of its own language goes: every culture
        the player's game may start in, but none that holds another translation."""
        taken = {
            normalize_language_tag(culture)
            for cultures in game.locres().values()
            for culture, file in cultures.items()
            if _parsed(file).texts
        }
        free = [
            f"{game.project}/Content/Localization/Game/{_CULTURES.get(tag, tag)}/Game.locres"
            for tag in dict.fromkeys((self.target_lang, self.source_lang, "en"))
            if tag != "und" and tag not in taken
        ]
        if not free:
            raise InvalidProject(
                "The game holds another translation in every language it may start in, so there "
                "is no place for this one."
            )
        return free


class _StoredTexts:
    """The texts that assets store for every language, collected over the whole game."""

    def __init__(self, game: UnrealGame, source_lang: str) -> None:
        self._game = game
        self._source_lang = source_lang
        self._units: dict[tuple[str, str], TextUnit] = {}
        self._in_code: set[str] = set()

    def add(self, file: _File, data: bytes, ref: dict[str, str]) -> None:
        if not self._game.rewritable(file):
            return
        try:
            texts, in_code = self._game.stored(file, data)
        except (OSError, ValueError):  # a package laid out in a way that is not known
            return
        self._in_code |= in_code
        for form, text in texts:
            unit = self._units.get((form, text))
            if unit is None:
                # A game may look one string up by another, so both get one translation.
                unit = self._units[form, text] = TextUnit(
                    id=f"stored:{form}:{sha256(text.encode()).hexdigest()[:16]}",
                    source=text,
                    context=Context(scene=file.name.rsplit("/", 1)[-1].partition(".")[0]),
                    engine_ref={**ref, "file": "stored", "form": form, "assets": []},
                )
            unit.engine_ref["assets"].append(file.name)

    def units(self) -> Iterator[TextUnit]:
        for (form, text), unit in self._units.items():
            # A plain string that code spells out may be a name the game compares.
            if form == unreal_strings.PLAIN and (
                text in self._in_code or not matches_source_language(text, self._source_lang)
            ):
                continue
            yield unit


def stored_targets(units: list[TextUnit]) -> dict[str, dict[tuple[str, str], str]]:
    """The translations of texts that assets store, by asset and then by form and text."""
    targets: dict[str, dict[tuple[str, str], str]] = {}
    for unit in units:
        if unit.target and (form := unit.engine_ref.get("form")):
            for name in unit.engine_ref["assets"]:
                targets.setdefault(name, {})[form, unit.source] = unit.target
    return targets


def _translated(game: UnrealGame, name: str, units: list[TextUnit]) -> Locres:
    file = game.files.get(name.casefold())
    if file is None:
        raise InvalidProject(f"The game no longer holds {name}; extract the text again.")
    locres = _parsed(file)
    targets = {
        (unit.engine_ref["namespace"], unit.engine_ref["key"]): unit for unit in units
    }
    texts = []
    for text in locres.texts:
        unit = targets.pop((text.namespace, text.key), None)
        if unit is not None and unit.source != text.text:
            raise InvalidProject(f"{unit.id} changed; extract the text again.")
        texts.append(text if unit is None else replace(text, text=unit.target))
    if targets:
        raise InvalidProject(
            f"{next(iter(targets.values())).id} is no longer there; extract the text again."
        )
    return Locres(locres.version, texts)


def _asset_locres(units: list[TextUnit]) -> Locres:
    return Locres(
        texts=[
            Text(
                unit.engine_ref["namespace"], unit.engine_ref["key"],
                source_hash(unit.source), unit.target,
            )
            for unit in units
        ]
    )
