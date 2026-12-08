"""Tests for the CLI — primarily the Phase 0 acceptance: `bokucho init`."""

from typer.testing import CliRunner

from bokucho import __version__, cli
from bokucho.application.contracts import ProgressEvent, ProgressLevel
from bokucho.cli import app
from bokucho.project import Project
from bokucho.translate.glossary import Glossary

runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_init_scaffolds_project(tmp_path):
    target = tmp_path / "mygame"
    result = runner.invoke(
        app,
        [
            "init",
            str(target),
            "--name",
            "mygame-zh-hant",
            "--source-lang",
            "ja",
            "--target-lang",
            "zh-Hant",
        ],
    )
    assert result.exit_code == 0, result.stdout

    assert (target / "project.toml").is_file()
    assert (target / "strings").is_dir()
    assert (target / "glossary.json").is_file()

    project = Project.load(target)
    assert project.config.name == "mygame-zh-hant"
    assert project.config.source_lang == "ja"
    assert project.config.target_lang == "zh-tw"
    assert project.config.engine.type == "livemaker"
    assert project.config.translator.provider == "claude"

    assert Glossary.load(project.glossary_path).entries == []


def test_init_refuses_overwrite_without_force(tmp_path):
    first = runner.invoke(app, ["init", str(tmp_path)])
    assert first.exit_code == 0
    second = runner.invoke(app, ["init", str(tmp_path)])
    assert second.exit_code == 1
    third = runner.invoke(app, ["init", str(tmp_path), "--force"])
    assert third.exit_code == 0


def test_extract_shows_what_it_could_not_read(tmp_path, monkeypatch):
    # An IL2CPP game whose metadata could not be read used to look like a success with 0 units.
    class Adapter:
        def extract(self, game_path, sink, token):
            sink.publish(
                ProgressEvent(
                    "extract", 1, 2, "extract.file.unreadable",
                    level=ProgressLevel.WARNING, detail="global-metadata.dat: version 999",
                )
            )
            sink.publish(ProgressEvent("extract", 2, 2, "extract.file.read", detail="level0"))
            return []

    assert runner.invoke(app, ["init", str(tmp_path)]).exit_code == 0
    config = tmp_path / "project.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            'game_path = ""', f'game_path = "{tmp_path.as_posix()}"', 1
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "make_engine_adapter", lambda project: Adapter())
    result = runner.invoke(app, ["extract", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "global-metadata.dat: version 999" in result.stderr
    assert "level0" not in result.stderr
