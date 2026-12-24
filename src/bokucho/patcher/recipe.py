"""Compile translation data in a disposable workspace, without changing the game."""

from __future__ import annotations

import io
import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from bokucho.application.contracts import CancellationToken, NeverCancelled
from bokucho.application.fonts import patch_game_font
from bokucho.application.projects import inject_translations
from bokucho.application.proxy_font import UIF_CONFIG, UIF_DLL, patch_system_font, uif_config
from bokucho.engines import xp3
from bokucho.engines.base import NoPixelFont
from bokucho.engines.kirikiri import KiriKiriAdapter, SlotRefused, game_layout, patch_slot
from bokucho.engines.livemaker import LiveMakerAdapter
from bokucho.patcher.core import PatchError
from bokucho.patcher.payload import Patch, PatchAdded, safe_parts
from bokucho.project import EngineConfig, FontConfig, Project, ProjectConfig

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gal", ".gif"})
RGSS_SUFFIXES: dict[str, str] = {
    "rpgmaker-xp": ".rxdata",
    "rpgmaker-vx": ".rvdata",
    "rpgmaker-vx-ace": ".rvdata2",
}
FONT_LICENSE = "font-license.txt"
_NEVER_CANCELLED = NeverCancelled()
#: What a font fill names, as the injected Ruby loader quotes it.
_FILL_FILE = re.compile(r"Bokucho-[A-Za-z0-9]+\.ttf")
_FILL_FAMILY = re.compile(r"Bokucho [A-Za-z0-9 ]+")


def recipe_size(data: bytes) -> int:
    with ZipFile(io.BytesIO(data)) as archive:
        return sum(info.file_size for info in archive.infolist())


def compile_recipe(
    folder: Path,
    patch: Patch,
    root: Path,
    log: Callable[[str], None] | None = None,
    token: CancellationToken = _NEVER_CANCELLED,
) -> tuple[dict[str, Path], tuple[PatchAdded, ...]]:
    """Use the same injection and font workflows as Bokucho, entirely under ``root``.

    ``token`` lets the release's rehearsal stop a KiriKiri injection part way.
    """
    assert patch.recipe is not None
    report = log or (lambda _message: None)
    report("正在解開補丁資料。")
    _unpack_recipe(patch.recipe, root)
    metadata = json.loads((root / "recipe.json").read_text(encoding="utf-8"))
    if metadata.get("engine") in RGSS_SUFFIXES:
        return _compile_rgss(folder, patch, root, metadata, report)
    if metadata.get("engine") == "kirikiri":
        return _compile_kirikiri(folder, patch, root, metadata, report, token)
    if metadata.get("engine") == "pgmmv":
        return _compile_pgmmv(folder, patch, root, metadata, report)
    return _compile_livemaker(folder, patch, root, metadata, report)


def _recipe_file_allowed(name: str, parts: tuple[str, ...]) -> bool:
    suffix = Path(name).suffix.lower()
    return (
        name in {"recipe.json", "proxy_map.json", UIF_DLL, FONT_LICENSE}
        or len(parts) == 2 and parts[0] == "strings" and name.endswith(".json")
        or len(parts) == 2 and parts[0] == "fonts" and suffix in {".ttf", ".otf", ".ttc"}
        or parts[0] == "out" and len(parts) > 1 and suffix in IMAGE_SUFFIXES
    )


def _unpack_recipe(recipe: bytes, root: Path) -> None:
    seen: set[str] = set()
    with ZipFile(io.BytesIO(recipe)) as archive:
        for info in archive.infolist():
            parts = safe_parts(info.filename)
            key = info.filename.lower()
            if key in seen:
                raise ValueError(f"Duplicate recipe file: {info.filename}")
            seen.add(key)
            if not _recipe_file_allowed(info.filename, parts):
                raise ValueError(f"Unexpected recipe file: {info.filename}")
            target = root.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("xb") as out:
                shutil.copyfileobj(source, out)


def _compile_livemaker(
    folder: Path,
    patch: Patch,
    root: Path,
    metadata: dict,
    report: Callable[[str], None],
) -> tuple[dict[str, Path], tuple[PatchAdded, ...]]:
    project = _livemaker_project(folder, patch, root, metadata)

    def adapter(current: Project) -> LiveMakerAdapter:
        return LiveMakerAdapter(root / "proxy_map.json", root / "unpacked")

    report("正在注入翻譯資料。")
    inject_translations(project, adapter(project), root / "out")
    added: tuple[PatchAdded, ...] = ()
    try:
        report("正在重建遊戲字型。")
        result = patch_game_font(project, adapter, out_dir=root / "build")
    except NoPixelFont:
        report("遊戲使用系統字型，正在建立字型載入檔。")
        loader = root / UIF_DLL
        if not loader.is_file():
            raise ValueError(
                "This recipe has no UIF winmm.dll for the game's system font."
            ) from None
        result = patch_system_font(project, adapter, out_dir=root / "build")
        added = (
            PatchAdded(UIF_DLL, loader.read_bytes()),
            PatchAdded(UIF_CONFIG, uif_config(result.font.name, result.family).encode("utf-8")),
            PatchAdded(result.font.name, result.font.read_bytes()),
        )
    if result.archive is None or not result.archive.is_file():
        raise ValueError("Compilation produced no game archive.")
    return {patch.files[0].name: result.archive}, added


def _compile_kirikiri(
    folder: Path,
    patch: Patch,
    root: Path,
    metadata: dict,
    report: Callable[[str], None],
    token: CancellationToken,
) -> tuple[dict[str, Path], tuple[PatchAdded, ...]]:
    """The player's own scripts, translated, in one new patch archive the game loads last."""
    archives = metadata["archives"]
    if archives != [item.name for item in patch.files]:
        raise ValueError("A KiriKiri recipe must name the patch's archives in load order.")
    skip = metadata.get("kag_skip_branches") or []
    names = metadata.get("kag_name_attributes") or []
    labels = metadata.get("kag_skip_labels") or []
    project = Project(
        root,
        ProjectConfig(
            name=metadata["name"],
            source_lang=metadata["source_lang"],
            target_lang=metadata["target_lang"],
            engine=EngineConfig(
                type="kirikiri",
                game_path=str(folder.resolve()),
                kag_skip_branches=skip,
                kag_name_attributes=names,
                kag_skip_labels=labels,
            ),
        ),
    )
    for strings in project.load_string_files():
        for unit in strings.units:
            if len(safe_parts(str(unit.engine_ref.get("file", "")))) != 1:
                raise ValueError(f"Invalid KiriKiri script file: {unit.engine_ref.get('file')}")
    # The release checked only the archives holding scenarios: the one holding the startup
    # script, or one an update added later, can differ, so the player's own game is read.
    layout = game_layout(folder)
    if layout.slots != metadata["slots"]:
        raise PatchError(
            "這個遊戲版本載入補丁封包的方式和製作補丁時的版本不同，套用了遊戲也不會讀到翻譯。"
            "請確認遊戲版本和補丁相符。"
        )
    try:
        slot = patch_slot(folder, metadata["slots"])
    except SlotRefused as error:
        raise PatchError(str(error)) from error
    out = root / "out"
    report("正在注入翻譯資料。")
    adapter = KiriKiriAdapter(skip, names, archives=archives, skip_labels=labels)
    if any(strings.units for strings in project.load_string_files()):
        inject_translations(project, adapter, out, token=token)
    # The game finds files by name alone, so scripts and pictures all sit at the root.
    found: dict[str, str] = {}
    produced: dict[str, bytes] = {}
    for path in sorted(out.rglob("*")) if out.is_dir() else ():
        relative = path.relative_to(out).as_posix()
        if not path.is_file() or ("/" in relative and path.suffix.lower() not in IMAGE_SUFFIXES):
            continue
        key = path.name.casefold()
        if key in found:
            raise ValueError(
                f"{found[key]} and {relative} share one file name, and the game finds files "
                "by name alone."
            )
        found[key] = relative
        produced[path.name] = path.read_bytes()
    if not produced:
        raise ValueError("Nothing to patch: no translated line or picture.")
    # An unchecked archive holding a script written here (an update's patch archive, say)
    # holds a newer copy, and ours, loaded last, would hide it. Pictures are left out: the
    # archives they come from are never checked.
    written = {name.casefold() for name in produced if name.lower().endswith((".ks", ".scn"))}
    checked = {name.casefold() for name in archives}
    for archive in layout.archives:
        if archive.casefold() not in checked:
            held = {e.name.rsplit("/", 1)[-1].casefold() for e in xp3.entries(folder / archive)}
            if clash := sorted(written & held):
                raise PatchError(
                    f"遊戲資料夾裡的 {archive} 也有這個補丁要改的劇本（{clash[0]}），"
                    "可能是遊戲更新後加入的。翻譯不是照這個版本做的，套用後會蓋掉它。"
                    "請確認遊戲版本和補丁相符。"
                )
    report(f"正在建立補丁封包 {slot}。")
    built = root / "build" / slot
    built.parent.mkdir(parents=True, exist_ok=True)
    xp3.write(built, produced)
    return {}, (PatchAdded(slot, built.read_bytes()),)


def _compile_pgmmv(
    folder: Path,
    patch: Patch,
    root: Path,
    metadata: dict,
    report: Callable[[str], None],
) -> tuple[dict[str, Path], tuple[PatchAdded, ...]]:
    """The player's own ``project.json`` translated, each game font the recipe fills, and each
    picture it carries."""
    from bokucho.engines.pgmmv import FONTS, IMAGES, PROJECT, PgmmvAdapter, resource_key

    fills = metadata.get("fills") or []
    images = metadata.get("images") or []
    named = [PROJECT, *(fill["base"] for fill in fills), *images]
    if [item.name for item in patch.files] != named:
        raise ValueError(
            "A Pixel Game Maker MV recipe must name project.json, its fonts and its pictures."
        )
    for fill in fills:
        if not fill["base"].startswith(f"{FONTS}/") or not fill["base"].lower().endswith(".ttf"):
            raise ValueError(f"Not a Pixel Game Maker MV font: {fill['base']}")
    for name in images:
        if not name.startswith(f"{IMAGES}/") or Path(name).suffix.lower() not in IMAGE_SUFFIXES:
            raise ValueError(f"Not a Pixel Game Maker MV picture: {name}")
    project = Project(
        root,
        ProjectConfig(
            name=metadata["name"],
            source_lang=metadata["source_lang"],
            target_lang=metadata["target_lang"],
            engine=EngineConfig(type="pgmmv", game_path=str(folder.resolve())),
        ),
    )
    for strings in project.load_string_files():
        for unit in strings.units:
            if unit.engine_ref.get("file") != "project.json":
                raise ValueError(f"Invalid Pixel Game Maker MV file: {unit.engine_ref.get('file')}")
    out = root / "out"
    report("正在注入翻譯資料，大型遊戲需要幾分鐘。")
    inject_translations(project, PgmmvAdapter(), out)
    produced = {PROJECT: out / PROJECT}
    for fill in fills:
        report(f"正在補上 {fill['base']} 缺的字。")
        produced[fill["base"]] = _fill_pgmmv_font(folder, root, fill["base"], fill["fill"], report)
    if images:
        report("正在加密翻譯過的圖片。")
        key = resource_key(folder)
        for name in images:
            produced[name] = _pgmmv_picture(folder, root, name, key)
    return produced, ()


def _pgmmv_picture(folder: Path, root: Path, name: str, key: bytes | None) -> Path:
    """The recipe's picture at ``name``, encrypted when the game encrypts its own."""
    from bokucho.engines import pgmmv_crypto

    parts = safe_parts(name)
    with folder.joinpath(*parts).open("rb") as original:
        encrypted = pgmmv_crypto.is_encrypted(original.read(len(pgmmv_crypto.MAGIC)))
    plain = root.joinpath("out", *parts).read_bytes()
    out = root.joinpath("build", *parts)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(pgmmv_crypto.encrypt(plain, key) if encrypted else plain)
    return out


def _fill_pgmmv_font(
    folder: Path, root: Path, base_name: str, fill_name: str, report: Callable[[str], None]
) -> Path:
    """The game font at ``base_name`` with the characters of the recipe's ``fill_name`` added;
    the font as it is when they cannot be: the translation applies."""
    from fontTools.ttLib import TTFont

    from bokucho.application.proxy_font import merged_font

    fill_parts, base_parts = safe_parts(fill_name), safe_parts(base_name)
    if len(fill_parts) != 2 or fill_parts[0] != "fonts":
        raise ValueError(f"A font fill must be inside the recipe: {fill_name}")
    base, fill = folder.joinpath(*base_parts), root.joinpath(*fill_parts)
    out = root.joinpath("build", *base_parts)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with TTFont(base, fontNumber=0) as game_font, TTFont(fill) as add:
            family = game_font["name"].getBestFamilyName() or "Font"
            merged_font(game_font, add, family).save(out)
    except Exception as error:  # noqa: BLE001 - a font fill never stops the translation
        report(f"無法補上 {base_name} 缺的字（{error}），略過補字；翻譯照常套用。")
        shutil.copyfile(base, out)
    return out


def _livemaker_project(folder: Path, patch: Patch, root: Path, metadata: dict) -> Project:
    font = FontConfig.model_validate(metadata["font"])
    for source in font.sources:
        parts = safe_parts(source.path)
        if len(parts) != 2 or parts[0] != "fonts":
            raise ValueError("A font source must be inside the recipe.")
    project = Project(
        root,
        ProjectConfig(
            name=metadata["name"],
            source_lang=metadata["source_lang"],
            target_lang=metadata["target_lang"],
            font=font,
            engine=EngineConfig(
                type="livemaker", game_path=str((folder / patch.files[0].name).resolve())
            ),
        ),
    )
    for strings in project.load_string_files():
        for unit in strings.units:
            if unit.engine_ref.get("lsb"):
                safe_parts(unit.engine_ref["lsb"])
    return project


def _compile_rgss(
    folder: Path,
    patch: Patch,
    root: Path,
    metadata: dict,
    report: Callable[[str], None],
) -> tuple[dict[str, Path], tuple[PatchAdded, ...]]:
    """Inject into the player's own XP, VX or VX Ace data: a rebuilt archive, or loose files."""
    from bokucho.engines import rgssad
    from bokucho.engines.rpgmaker import RpgMakerAdapter

    suffix = RGSS_SUFFIXES[metadata["engine"]]
    archive_name = metadata.get("archive")
    archive = None
    game = folder
    if archive_name is not None:
        if [item.name for item in patch.files] != [archive_name]:
            raise ValueError("A packed RGSS recipe must name its archive alone.")
        archive = folder / archive_name
        game = root / "game"
        report("正在讀取遊戲封包。")
        _unpack_rgss_data(archive, game, suffix)
    project = _rgss_project(root, metadata, game)
    out = root / "out"
    report("正在注入翻譯資料。")
    inject_translations(project, RpgMakerAdapter(), out)
    scripts = _rgss_scripts_name(patch, archive, game, suffix)
    added: tuple[PatchAdded, ...] = ()
    fill = metadata.get("font_fill")
    if fill is not None:
        added = _fill_font(folder, root, fill, out / scripts, game / scripts, report)
    if archive is None and not (out / scripts).is_file() and (game / scripts).is_file():
        if scripts in {item.name for item in patch.files}:
            (out / scripts).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(game / scripts, out / scripts)
    produced = {
        path.relative_to(out).as_posix(): path for path in sorted(out.rglob("*")) if path.is_file()
    }
    if archive is not None:
        report("正在重建遊戲封包。")
        rebuilt = root / "build" / archive_name
        rebuilt.parent.mkdir(parents=True, exist_ok=True)
        rgssad.rebuild(
            archive, {name: path.read_bytes() for name, path in produced.items()}, rebuilt
        )
        return {archive_name: rebuilt}, added
    named = {item.name for item in patch.files}
    if set(produced) != named:
        raise ValueError(
            "Compilation produced other files than the patch names: "
            + ", ".join(sorted(set(produced) ^ named))
        )
    return produced, added


def _unpack_rgss_data(archive: Path, game: Path, suffix: str) -> None:
    from bokucho.engines import rgssad

    for entry in rgssad.entries(archive):
        folder_name, _, name = entry.path.partition("/")
        if folder_name.lower() == "data" and name.lower().endswith(suffix):
            target = game.joinpath("Data", *safe_parts(name))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(rgssad.read(archive, entry))


def _rgss_project(root: Path, metadata: dict, game: Path) -> Project:
    engine = metadata["engine"]
    project = Project(
        root,
        ProjectConfig(
            name=metadata["name"],
            source_lang=metadata["source_lang"],
            target_lang=metadata["target_lang"],
            engine=EngineConfig(type=engine, game_path=str(game.resolve())),
        ),
    )
    for strings in project.load_string_files():
        for unit in strings.units:
            if unit.target and unit.kind != "image":
                if len(safe_parts(str(unit.engine_ref.get("file", "")))) != 1:
                    raise ValueError(f"Invalid {engine} data file: {unit.engine_ref.get('file')}")
    return project


def _rgss_scripts_name(patch: Patch, archive: Path | None, game: Path, suffix: str) -> str:
    """The Scripts file as the patch, or the game's archive, names it: a font fill rewrites it."""
    scripts_name = f"scripts{suffix}"
    if archive is None:
        return next(
            (
                item.name
                for item in patch.files
                if PurePosixPath(item.name).name.lower() == scripts_name
            ),
            f"Data/Scripts{suffix}",
        )
    found = [p for p in (game / "Data").glob("*") if p.name.lower() == scripts_name]
    return f"Data/{found[0].name}" if found else f"Data/Scripts{suffix}"


def _fill_font(
    folder: Path,
    root: Path,
    fill: dict,
    scripts: Path,
    original_scripts: Path,
    report: Callable[[str], None],
) -> tuple[PatchAdded, ...]:
    """The game's font with the recipe's characters added, beside it in the Fonts folder,
    and its license; the loader in ``scripts``. Nothing when the player's game has no such
    font: the translation applies."""
    from fontTools.ttLib import TTFont

    from bokucho.application.proxy_font import merged_font
    from bokucho.engines.rpgmaker_scripts import with_font_loader
    from bokucho.patcher.core import sha256_of

    base_name, face = str(fill.get("base", "")), fill.get("face")
    family, file = str(fill.get("family", "")), str(fill.get("file", ""))
    parts = safe_parts(base_name)
    if type(face) is not int or face < 0:
        raise ValueError(f"Invalid font face: {face!r}")
    if not _FILL_FILE.fullmatch(file) or not _FILL_FAMILY.fullmatch(family):
        raise ValueError(f"Invalid font fill names: {file!r}, {family!r}")
    report("正在補上遊戲字型缺的字。")
    base = folder.joinpath(*parts)
    if not base.is_file():
        report(f"找不到遊戲字型 {base_name}，略過補字；翻譯照常套用。")
        return ()
    if sha256_of(base) != fill.get("sha256"):
        report(f"遊戲字型 {base_name} 和製作補丁時的版本不同，補上的字可能不完整。")
    source = scripts if scripts.is_file() else original_scripts
    try:
        with TTFont(base, fontNumber=face) as game_font, TTFont(root / "fonts" / "fill.ttf") as add:
            merged = root / "build" / file
            merged.parent.mkdir(parents=True, exist_ok=True)
            merged_font(game_font, add, family).save(merged)
        loaded = with_font_loader(source.read_bytes(), family)
    except Exception as error:  # noqa: BLE001 - a font fill never stops the translation
        report(f"無法補上遊戲字型 {base_name} 缺的字（{error}），略過補字；翻譯照常套用。")
        return ()
    scripts.parent.mkdir(parents=True, exist_ok=True)
    scripts.write_bytes(loaded)
    return (
        PatchAdded("/".join((*parts[:-1], file)), merged.read_bytes()),
        PatchAdded("Bokucho-font-license.txt", (root / FONT_LICENSE).read_bytes()),
    )
