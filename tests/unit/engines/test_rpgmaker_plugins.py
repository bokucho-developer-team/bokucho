"""MZ plugin text uses the ordinary translation project and patcher."""

import json
from io import BytesIO
from zipfile import ZipFile

import pytest

from bokucho.application.contracts import ProgressLevel
from bokucho.application.errors import InvalidProject
from bokucho.application.projects import CreateProjectRequest, create_project, extract_text
from bokucho.application.release import build_patch
from bokucho.engines.rpgmaker import RpgMakerAdapter, RpgMakerWriteError
from bokucho.engines.rpgmaker_language import dump_registry, load_registry
from bokucho.model import Status
from bokucho.patcher.mount import install_mount, restore_mount
from bokucho.patcher.payload import read_patch
from bokucho.project import Project
from bokucho.translators.base import TranslationContext, build_prompt


@pytest.fixture
def game(tmp_path):
    root = tmp_path / "game"
    data = root / "data"
    (data / "unique").mkdir(parents=True)
    (root / "js/plugins").mkdir(parents=True)
    (root / "js/rmmz_core.js").touch()
    (data / "System.json").write_text("{}", encoding="utf-8")
    commands = [
        {"code": 357, "parameters": ["TextPicture", "set", "", {"text": "\\ac序章\n"}]},
        {"code": 357, "parameters": ["Other", "set", "", {"text": "Internal"}]},
        {"code": 401, "parameters": [r"\M[op]"]},
    ]
    (data / "Map016.json").write_text(
        json.dumps({"events": [None, {"id": 1, "pages": [{"list": commands}]}]}),
        encoding="utf-8",
    )
    (data / "unique/events.csv").write_bytes(
        'op,"\r\n:name[受付,face]\r\n:script\r\nrun("key", 2);\r\n:end\r\n'
        ':voice[op]\r\nこんにちは\\P[1]\r\n:page\r\n\\js[reward]\r\n"\r\n'.encode()
    )
    (data / "unique/tips.csv").write_text('help,"\\C[2]案内"\n', encoding="utf-8")
    (root / "js/plugins/UskMiraTerms.js").write_text(
        'const TERMS = {\n continue: "つづき",\n};\nthrow Error("never execute");',
        encoding="utf-8",
    )
    params = {
        "ExternMessage": {"Csv File Path": '["unique/events.csv"]'},
        "UskCsvLoader": {"csvFiles": '["unique/tips"]'},
        "UskMiraTerms": {},
        "CustomizeConfigItem": {
            "StringOptions": json.dumps([json.dumps({"Name": "速さ", "VariableID": "2"})])
        },
        "TextScriptBase": {
            "TextList": json.dumps([
                json.dumps({"Id": "loc", "Text": '(() => { return "公会"; })()'}),
                json.dumps({"Id": "level", "Text": "$gameParty.leader().level"}),
            ]),
        },
    }
    plugins = [{"status": True, "name": k, "parameters": v} for k, v in params.items()]
    plugins.append({"name": "Mano_InputConfig", "status": False, "parameters": {
        "keyConfigCommandText": '{"jp":"disabled"}',
    }})
    (root / "js/plugins.js").write_text("var $plugins = " + json.dumps(plugins) + ";")
    return root


def test_plugin_display_text_round_trips_without_sending_scripts(game, tmp_path):
    adapter = RpgMakerAdapter()
    units = adapter.extract(game)
    assert {u.source for u in units if u.needs_translation} == {
        "\\ac序章\n", "受付", r"こんにちは\P[1]", r"\C[2]案内", "つづき", "速さ", "公会",
    }
    assert next(u for u in units if u.source == r"\M[op]").status == Status.IGNORED
    context = TranslationContext(
        source_lang="ja", target_lang="zh-tw", engine="rpgmaker-mz", user_prompt="{entries_json}"
    )
    _, prompt = build_prompt([u for u in units if u.needs_translation], context, None)
    tokens = {t["token"] for row in json.loads(prompt) for t in row["protected_tokens"]}
    assert tokens == {r"\P[1]", r"\C[2]", r"\ac"}
    for u in units:
        u.target = {"受付": "櫃台", "\\ac序章\n": "\\ac前言\n", "公会": "公會"}.get(u.source, "")
    adapter.inject(units, game, tmp_path / "out")
    out = tmp_path / "out"
    registry = (out / "js/plugins.js").read_text()
    assert r"\u6ac3\u53f0" in registry
    assert r":name[\u6ac3\u53f0,face]" in registry
    assert r"\u516c\u6703" in registry and r"\\u516c\\u6703" not in registry
    assert "\\ac前言\n" in (out / "data/Map016.json").read_text(encoding="utf-8").replace(
        "\\\\", "\\"
    ).replace("\\n", "\n")


def test_bracketed_option_labels_round_trip_as_literal_text(game, tmp_path):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    plugin = next(p for p in payload[1] if p["name"] == "CustomizeConfigItem")
    option = {
        "Name": "[確認]",
        "StringItems": json.dumps(["{通常}", "[1]", "高速"]),
        "VariableID": "2",
    }
    plugin["parameters"]["StringOptions"] = json.dumps([json.dumps(option)])
    registry.write_text(dump_registry(payload), encoding="utf-8")

    adapter = RpgMakerAdapter()
    units = [u for u in adapter.extract(game) if "CustomizeConfigItem" in u.context.tags]
    assert [u.source for u in units] == ["[確認]", "{通常}", "[1]", "高速"]
    for unit in units:
        unit.target = {"[確認]": "[Confirm]", "{通常}": "{Normal}"}.get(unit.source, "")
    adapter.inject(units, game, tmp_path / "out")
    script = (tmp_path / "out/js/plugins.js").read_text(encoding="utf-8")
    changes, _ = json.JSONDecoder().raw_decode(script.split("var text = ", 1)[1])
    translated = json.loads(json.loads(changes["parameters"][0][3])[0])
    assert translated["Name"] == "[Confirm]"
    assert json.loads(translated["StringItems"]) == ["{Normal}", "[1]", "高速"]
    assert translated["VariableID"] == "2"


def _project(game, tmp_path):
    project = create_project(CreateProjectRequest(
        tmp_path / "project", "demo", "ja", "zh-tw", "rpgmaker-mz"
    ))
    engine = project.config.engine.model_copy(update={"game_path": str(game)})
    project.save_config(project.config.model_copy(update={"engine": engine}))
    return Project.load(project.root)


def _csv_files(game, name, *paths):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    loader = next(p for p in payload[1] if p["name"] == name)
    if name == "UskCsvLoader":
        loader["parameters"]["csvFiles"] = json.dumps(paths)
    else:
        loader["parameters"]["Csv File Path"] = json.dumps([p + ".csv" for p in paths])
    registry.write_text(dump_registry(payload), encoding="utf-8")


@pytest.mark.parametrize("loader", ["UskCsvLoader", "ExternMessage"])
def test_duplicate_keys_use_last_complete_entry(game, tmp_path, loader):
    _csv_files(game, loader, "unique/first", "unique/second")
    (game / "data/unique/first.csv").write_text(
        'shared,"First\nShadowed extra line"\nonly,Unique\n', encoding="utf-8"
    )
    key = " shared " if loader == "UskCsvLoader" else "shared"
    (game / "data/unique/second.csv").write_text(f"shared,Old\n{key},Second\n", encoding="utf-8")
    adapter = RpgMakerAdapter()
    units = [u for u in adapter.extract(game) if u.context.tags[:1] == [loader]]
    assert sorted((u.engine_ref["address"], u.source) for u in units) == [
        (f"{loader}:only:0", "Unique"),
        (f"{loader}:shared:0", "Second"),
    ]
    next(u for u in units if u.source == "Second").target = "Translated"
    adapter.inject(units, game, tmp_path / "out")
    registry = (tmp_path / "out/js/plugins.js").read_text(encoding="utf-8")
    assert '["shared", 0, "Second", "Translated"]' in registry


@pytest.mark.parametrize("broken", [None, 'broken,"unterminated'])
def test_reextract_keeps_translations_from_other_csv_files(game, tmp_path, broken):
    project = _project(game, tmp_path)
    adapter = RpgMakerAdapter()
    _csv_files(game, "UskCsvLoader", "unique/tips", "unique/bad", "unique/last")
    bad = game / "data/unique/bad.csv"
    bad.write_text("bad,Bad\n", encoding="utf-8")
    (game / "data/unique/last.csv").write_text("last,Last\n", encoding="utf-8")
    extract_text(project, adapter)
    file = next(f for f in project.load_string_files() if f.source_file == "PluginText")
    translations = {r"\C[2]案内": r"\C[2]指南", "Last": "最後", "つづき": "繼續"}
    for unit in file.units:
        if unit.source in translations:
            unit.target = translations[unit.source]
            unit.status = Status.MT
    project.save_string_file(file, file.source_file + ".json")

    if broken is None:
        bad.unlink()
    else:
        bad.write_text("bad,Bad\n" + broken, encoding="utf-8")
    events = []

    class Sink:
        publish = staticmethod(events.append)

    assert extract_text(project, adapter, sink=Sink()).gone == 1
    assert any(
        event.level is ProgressLevel.WARNING and "unique/bad" in event.detail for event in events
    )
    file = next(f for f in project.load_string_files() if f.source_file == "PluginText")
    assert {u.source: u.target for u in file.units if u.target and not u.missing} == translations


@pytest.mark.parametrize("broken, cause", [(None, FileNotFoundError), ('op,"bad', ValueError)])
def test_publish_reports_unreadable_csv_as_invalid_project(game, tmp_path, broken, cause):
    project = _project(game, tmp_path)
    extract_text(project, RpgMakerAdapter())
    file = next(f for f in project.load_string_files() if f.source_file == "PluginText")
    unit = next(u for u in file.units if u.source == "受付")
    unit.target = "Reception"
    unit.status = Status.MT
    project.save_string_file(file, file.source_file + ".json")
    csv = game / "data/unique/events.csv"
    if broken is None:
        csv.unlink()
    else:
        csv.write_text(broken, encoding="utf-8")
    stub = tmp_path / "stub.exe"
    stub.write_bytes(b"MZ")
    with pytest.raises(InvalidProject) as caught:
        build_patch(project, stub=stub)
    assert isinstance(caught.value.__cause__, cause)
    assert str(caught.value) == str(caught.value.__cause__)


def test_reextract_publish_install_restore(game, tmp_path):
    project = _project(game, tmp_path)
    adapter = RpgMakerAdapter()
    extract_text(project, adapter)
    for file in project.load_string_files():
        for unit in file.units:
            if unit.source in {"つづき", "速さ", r"こんにちは\P[1]"}:
                unit.target = {"つづき": "繼續", "速さ": "速度"}.get(unit.source, r"你好\P[1]")
                unit.status = Status.MT
        project.save_string_file(file, file.source_file + ".json")
    again = extract_text(project, adapter)
    assert again.added == again.gone == 0
    stub = tmp_path / "stub.exe"
    stub.write_bytes(b"MZ")
    patch = read_patch(build_patch(project, stub=stub).executable.read_bytes())
    with ZipFile(BytesIO(patch.mount)) as z:
        assert set(z.namelist()) == {"js/plugins/Bokucho.js", "mount.json"}
    registry = game / "js/plugins.js"
    before = registry.read_bytes()
    install_mount(game, patch)
    assert b"$plugins.unshift" in registry.read_bytes()
    script = (game / "js/plugins/Bokucho.js").read_text(encoding="utf-8")
    assert all(t in script for t in (r"\u7e7c\u7e8c", r"\u4f60\u597d", r"\u901f\u5ea6"))
    assert not restore_mount(game, patch)
    assert registry.read_bytes() == before
    assert not (game / "js/plugins/Bokucho.js").exists()
    (game / "data/unique/events.csv").write_text("op,new\n")
    with pytest.raises(InvalidProject, match="Missing plugin text: ExternMessage:op:6") as caught:
        build_patch(project, stub=stub)
    assert isinstance(caught.value.__cause__, RpgMakerWriteError)
