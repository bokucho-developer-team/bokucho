"""The patcher is frozen on its own: whatever it imports from Bokucho would ship to players."""

from __future__ import annotations

import ast
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

PATCHER = Path(__file__).resolve().parents[2] / "src" / "bokucho" / "patcher"


def test_the_patcher_imports_only_its_runtime_compiler_and_compression() -> None:
    allowed = set(sys.stdlib_module_names) | {"__future__", "backports", "compression"}
    compiler = {
        # The cancel token the release's rehearsal passes; projects already brings it along.
        "bokucho.application.contracts",
        "bokucho.application.fonts",
        "bokucho.application.projects",
        "bokucho.application.proxy_font",
        "bokucho.engines",
        "bokucho.engines.base",
        "bokucho.engines.kirikiri",
        "bokucho.engines.livemaker",
        "bokucho.engines.pgmmv",
        "bokucho.engines.rpgmaker",
        "bokucho.engines.rpgmaker_scripts",
        "bokucho.engines.unreal",
        "bokucho.engines.unreal_font",
        "bokucho.engines.unreal_iostore",
        "bokucho.engines.unreal_pak",
        "bokucho.project",
        # The fill font is merged with fontTools, which proxy_font already brings along.
        "fontTools.ttLib",
    }
    sources = sorted(PATCHER.glob("*.py"))
    assert sources
    for path in sources:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                assert (
                    name.split(".")[0] in allowed
                    or name.startswith("bokucho.patcher")
                    or name in compiler
                ), f"{path.name} imports {name}"


def _build_script() -> ModuleType:
    path = PATCHER.parents[2] / "tools" / "build.py"
    spec = importlib.util.spec_from_file_location("bokucho_build_script", path)
    assert spec is not None and spec.loader is not None
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    return build


def test_a_patch_carries_the_license_of_what_it_is_made_of() -> None:
    pytest.importorskip("tkinter")
    from bokucho.patcher.window import LICENSE_FILES, license_text

    arguments = _build_script().patcher_arguments()
    for name in LICENSE_FILES:
        source = PATCHER.parents[2] / name
        assert f"--add-data={source}{os.pathsep}bokucho/patcher" in arguments
    text = license_text()
    assert "GNU GENERAL PUBLIC LICENSE\nVersion 3" in text
    assert "https://pypi.org/project/pyooz/" in text


def test_the_patcher_is_frozen_without_the_language_detector(tmp_path: Path) -> None:
    build = _build_script()
    assert "--exclude-module=lingua" in build.patcher_arguments()
    gui = build.pyinstaller_arguments(tmp_path / "stub.exe", tmp_path / "winmm.dll")
    assert "--exclude-module=lingua" not in gui
