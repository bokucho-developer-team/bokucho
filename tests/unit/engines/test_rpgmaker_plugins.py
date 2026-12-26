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
from bokucho.engines.rpgmaker_plugins import common_event_text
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


def test_common_event_notices_translate_only_the_leading_metadata(game, tmp_path):
    events = [None, {"id": 1, "list": [
        {"code": 108, "parameters": ["<eventType:good>"]},
        {"code": 408, "parameters": [r"<eventNotice:\C[14]Quiet><eventRandom:3>"]},
        {"code": 108, "parameters": ["<eventNotice:Example>"]},
    ]}, {"id": 2, "list": [
        {"code": 108, "parameters": ["<eventNotice:Danger>"]},
        {"code": 408, "parameters": ["developer comment"]},
    ]}]
    (game / "data/CommonEvents.json").write_text(json.dumps(events), encoding="utf-8")
    adapter = RpgMakerAdapter()
    project = _project(game, tmp_path)
    extract_text(project, adapter)
    file = next(f for f in project.load_string_files() if f.source_file == "CommonEvents")
    assert [u.source for u in file.units] == [r"\C[14]Quiet", "Danger"]
    file.units[0].target = r"\C[14]安靜"
    file.units[1].target = "危險"
    adapter.inject(file.units, game, tmp_path / "out")
    actual = json.loads((tmp_path / "out/data/CommonEvents.json").read_bytes())
    events[1]["list"][1]["parameters"][0] = r"<eventNotice:\C[14]安靜><eventRandom:3>"
    events[2]["list"][0]["parameters"][0] = "<eventNotice:危險>"
    assert actual == events
    project.save_string_file(file, "CommonEvents.json")
    stub = tmp_path / "stub.exe"
    stub.write_bytes(b"MZ")
    patch = read_patch(build_patch(project, stub=stub).executable.read_bytes())
    with ZipFile(BytesIO(patch.mount)) as z:
        script = z.read("js/plugins/Bokucho.js").decode()
    changes, _ = json.JSONDecoder().raw_decode(script.split("var translations = ", 1)[1])
    assert changes["CommonEvents.json"][0][0]["target"] == events[1]["list"][1]["parameters"][0]
    file.units[0].target = "bad><eventRandom:1"
    project.save_string_file(file, "CommonEvents.json")
    with pytest.raises(InvalidProject, match="eventNotice"):
        build_patch(project, stub=stub)


def test_battle_log_keeps_script_variables_and_plugin_control_codes(game, tmp_path):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    payload[1].append({"name": "UskUniqueLog", "status": True, "parameters": {}})
    registry.write_text(dump_registry(payload), encoding="utf-8")
    (game / "js/plugins/UskUniqueLog.js").write_text(
        'USKLOG.forcedAddLog("\\\\P[1] wins");\nUSKLOG.forcedAddLog(text);', encoding="utf-8"
    )
    commands = [
        {"code": 355, "parameters": ["const costMp = ES.v(412);"]},
        {"code": 655, "parameters": ['USKLOG.addLog(name + " used " + costMp + " MP");']},
    ]
    (game / "data/CommonEvents.json").write_text(json.dumps([None, {"id": 1, "list": commands}]))
    adapter = RpgMakerAdapter()
    units = [u for u in adapter.extract(game) if "UskUniqueLog" in u.context.tags
             or u.id.startswith("CommonEvents:")]
    assert {u.source for u in units} == {"%1 used %2 MP", r"\P[1] wins"}
    log = next(u for u in units if u.source.startswith("%1"))
    log.target = '%1 spent %2 "MP"'
    next(u for u in units if u is not log).target = r"\P[1] won"
    adapter.inject(units, game, tmp_path / "out")
    result = json.loads((tmp_path / "out/data/CommonEvents.json").read_bytes())
    assert result[1]["list"][0] == commands[0]
    line = result[1]["list"][1]["parameters"][0]
    assert line == r'USKLOG.addLog(name + " spent " + costMp + " \"MP\"");'
    script = (tmp_path / "out/js/plugins.js").read_text(encoding="utf-8")
    assert r'"\\P[1] wins", "\\P[1] won"' in script
    log.target = "%1 spent MP"
    with pytest.raises(RpgMakerWriteError, match="%2"):
        adapter.inject(units, game, tmp_path / "invalid")


def test_battle_log_reads_and_writes_literals_with_escaped_control_codes():
    params = [r'USKLOG.addLog(name + " は \\C[2]" + costMp + " MP\\C[0]");']
    [log] = common_event_text([{"code": 355, "parameters": params}], "ev1")
    assert log.text == r"%1 は \C[2]%2 MP\C[0]"
    log.write(r"%1 消耗 \C[2]%2 MP\C[0]")
    [written] = common_event_text([{"code": 355, "parameters": params}], "ev1")
    assert written.text == r"%1 消耗 \C[2]%2 MP\C[0]"


@pytest.mark.parametrize("lines", [
    ["const html = `", 'text = "攻撃"', "`;"],
    ["/* old", 'text = "攻撃"', "*/"],
    ["const old = 'a\\", 'text = "攻撃"', "';"],
    ['if (mode == `a) text = "攻撃"', "`) run();"],
    ['const html = `${mode("`")} "', 'text = "攻撃"', "`;"],
    ["const quoted = /`/, html = `", 'text = "攻撃"', "`;"],
    ['if (/[) text = "攻撃"//]/.test(mode)) run();'],
    ['if (mode) /[) text = "攻撃"//]/.test(mode);'],
    ["""if (mark === '"' && /[")text = "攻撃"//]/.test(mode)) run();"""],
    ["const html = `${{ mode: '}' }.mode", 'text = "攻撃"', "}`;"],
])
def test_script_text_that_may_not_be_a_string_literal_is_not_offered(lines):
    commands = [
        {"code": 655 if i else 355, "parameters": [line]} for i, line in enumerate(lines)
    ]
    commands.append({"code": 355, "parameters": ['text = "防御"']})
    assert [slot.text for slot in common_event_text(commands, "ev1")] == ["防御"]


@pytest.mark.parametrize("lines", [
    ["/* setup */"], ["/*", " setup", "*/"], ["const html = `<b>${mode}</b>`; // don't"],
    ["const old = 'a\\", "b';"], ['const html = `<b>${"x"}</b>`;'],
    ["const html = `${open ? `<b>${{ id: '`' }.id}</b>` : ''}`;"], ["const mark = /[/`]/;"],
])
def test_script_text_after_a_closed_comment_template_or_string_is_offered(lines):
    commands = [
        {"code": 655 if i else 355, "parameters": [line]}
        for i, line in enumerate([*lines, 'text = "攻撃";'])
    ]
    assert [slot.text for slot in common_event_text(commands, "ev1")] == ["攻撃"]


@pytest.mark.parametrize("condition", [
    "hp / maxHp < 0.5", "(hp + mp) / 2 < rates[0] / 100", "mark === '\"'", """/["']/.test(name)""",
])
def test_script_text_behind_a_condition_is_offered_and_written(condition):
    params = [f'if ({condition}) text = "攻撃"; // "memo"']
    [slot] = common_event_text([{"code": 355, "parameters": params}], "ev1")
    assert slot.text == "攻撃"
    slot.write("Attack")
    assert params == [f'if ({condition}) text = "Attack"; // "memo"']


def test_dresser_tables_keep_single_character_colors_and_ignore_other_keys(game, tmp_path):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    payload[1].append({"name": "UskMiraCoordinate", "status": True, "parameters": {}})
    registry.write_text(dump_registry(payload), encoding="utf-8")
    (game / "js/plugins/UskMiraCoordinate.js").write_text(
        'const TEXT_WEAR = {\n    leg: "ソックス",\n    code: "\\x41"\n};\n'
        'const TEXT_LEGCOLOR = {\n    black: "黒",\n    naked: "なし"\n};\n'
        'const FILES = {\n    black: "画像"\n};', encoding="utf-8",
    )
    adapter = RpgMakerAdapter()
    units = [u for u in adapter.extract(game) if "UskMiraCoordinate" in u.context.tags]
    labels = {"ソックス": "Socks", "黒": "Black", "なし": "None"}
    assert {u.source for u in units} == labels.keys()
    for unit in units:
        unit.target = labels[unit.source]
    adapter.inject(units, game, tmp_path / "out")
    script = (tmp_path / "out/js/plugins.js").read_text(encoding="utf-8")
    assert "TEXT_WEAR:leg" in script and "TEXT_LEGCOLOR:black" in script
    assert all(label in script for label in labels.values())


def test_status_arrays_and_equipment_traits_extract_only_display_values(game):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    scripts = {
        "UskMiraStatusEX": (
            'const TEXT_PROFILE = {\n    normal: [\n        "冒険者",\n    ],\n};\n'
            'const TEXT_PROVOKE = {\n    "normal": [\n        "挑発した！",\n'
            '        "\\\'挑発\\\'した",\n    ],\n};\n'
            'const INTERNAL = [\n    "内部キー",\n];'
        ),
        "SceneCustomMenuEx": (
            'resistList.push("『" + name + "』耐性が向上");\n'
            'exParamList.push("\\\\C[16]▶毎ターン " + Math.abs(rate) + "％ 回復");\n'
            'if (powerCharge >= 1) exParamList.unshift("\\\\C[16]▶防御時、攻撃力上昇");\n'
            'eroParamList.push("\\\\C[16]▶上限 " + limit + "％");\n'
            'elementList.push("\\\\C[16]▶『" + name + "』に弱い");\n'
            'elementList.push("\\\\C[16]▶『" + name + "』に弱い");\n'
            'exParamList.push("\\\\C[16]▶内部" + getKey());\n'
            'exParamList.push("\\\\C[16]▶\\\'特殊\\\' " + rate + "％");\n'
            'const TEXT_QUOTED = "\\\'名前\\\'";\n'
            '// resistList.push("『" + name + "』未使用");'
        ),
    }
    for name, script in scripts.items():
        payload[1].append({"name": name, "status": True, "parameters": {}})
        (game / f"js/plugins/{name}.js").write_text(script, encoding="utf-8")
    registry.write_text(dump_registry(payload), encoding="utf-8")
    units = [u for u in RpgMakerAdapter().extract(game) if set(u.context.tags) & scripts.keys()]
    assert len(units) == 7
    assert {u.source for u in units} == {
        "冒険者", "挑発した！", "『%1』耐性が向上", r"\C[16]▶毎ターン %1％ 回復",
        r"\C[16]▶防御時、攻撃力上昇", r"\C[16]▶上限 %1％", r"\C[16]▶『%1』に弱い",
    }


def test_plugin_text_is_offered_in_english_without_codes_and_numbers(game, tmp_path):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    scripts = {
        "UskMiraStatusEX": (
            'const TEXT_LOW_STAMINA = "Fatigue is starting to build...";\n'
            'const TEXT_RELEASE = {\n    "hold": "\\\\P[1] broke free!",\n'
            '    "mouth": [ // by class\n'
            '        "None", // no class\n        "Player character",\n'
            '        "She pulls away!", // goblin\n    ],\n    "anal": [\n        "",\n'
            '        "Free at last!",\n        "She slips out!",\n    ],\n'
            '    "milking": "Free at last!",\n};'
        ),
        "SceneCustomMenuEx": (
            'exParamList.push("\\\\C[16]▶\\\\C[0] Guard lasts " + turn + "turn(s)");\n'
            'exParamList.push("\\\\C[16]▶\\\\C[0] " + rate + "%");\n'
            'const TEXT_AMOUNT = "Owned";\nconst TEXT_UNIT_FLOOR = "F";\nconst TEXT_RATE = "100%";'
        ),
    }
    for name, script in scripts.items():
        payload[1].append({"name": name, "status": True, "parameters": {}})
        (game / f"js/plugins/{name}.js").write_text(script, encoding="utf-8")
    [labels] = [p for p in payload[1] if p["name"] == "TextScriptBase"]
    labels["parameters"]["TextList"] = json.dumps([json.dumps({
        "Id": "place",
        "Text": r'(() => { return home ? "" : "\\I[" + id + "]"; return "\\I[337]My Room"; })()',
    }), json.dumps({
        "Id": "town",
        "Text": (
            '(() => { if (open) return "Église" // open?\n'
            '; return "home" /* key */ === place ? id : "Город"; })()'
        ),
    }), json.dumps({"Id": "gate", "Text": '(() => { return "Город"; })()'})])
    registry.write_text(dump_registry(payload), encoding="utf-8")
    script = [
        'if (id == 0) str = "\\u200B";', 'if (id == 1) str = "\\\\c[18]red ";',
        r'str = "\\tx[c_pink]" + str + "\\c[0]";', 'if (id == "tutorial") str = "It feels light.";',
        'ES.sv(2042, str + "box");',
    ]
    (game / "data/CommonEvents.json").write_text(json.dumps([None, {"id": 1, "list": [
        {"code": 655 if i else 355, "parameters": [line]} for i, line in enumerate(script)
    ]}]), encoding="utf-8")
    (game / "data/Items.json").write_text(json.dumps([None, {
        "id": 1, "name": "", "description": "",
        "note": "<cond:Defeat the dragon.>\n<honorEffect:3>",
    }]), encoding="utf-8")
    targets = {
        "Fatigue is starting to build...": "累了……", r"\P[1] broke free!": r"\P[1]掙脫了！",
        "She pulls away!": "她掙開了！", "Free at last!": "終於自由了！",
        "She slips out!": "她溜走了！",
        "Église": "教堂", "Город": "城鎮",
        r"\C[16]▶\C[0] Guard lasts %1turn(s)": r"\C[16]▶\C[0] 防禦持續%1回合",
        "Owned": "持有", "My Room": "我的房間", r"\c[18]red ": r"\c[18]紅色",
        "Defeat the dragon.": "打倒龍。", "It feels light.": "感覺很輕。", "box": "箱子",
    }
    adapter = RpgMakerAdapter()
    offered = scripts.keys() | {"TextScriptBase"}
    units = [
        u for u in adapter.extract(game)
        if set(u.context.tags) & offered or u.id.startswith(("CommonEvents:", "Items:"))
    ]
    assert sorted(u.source for u in units) == sorted(targets)
    for unit in units:
        unit.target = targets[unit.source]
    adapter.inject(units, game, tmp_path / "out")
    script = (tmp_path / "out/js/plugins.js").read_text(encoding="utf-8")
    changes, _ = json.JSONDecoder().raw_decode(script.split("var text = ", 1)[1])
    place, *_ = json.loads(changes["parameters"][0][3])
    assert r'return "\\I[337]我的房間";' in json.loads(place)["Text"]


def test_status_messages_handed_to_events_are_kept_apart_from_log_text(game, tmp_path):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    payload[1].append({"name": "UskMiraStatusEX", "status": True, "parameters": {}})
    registry.write_text(dump_registry(payload), encoding="utf-8")
    (game / "js/plugins/UskMiraStatusEX.js").write_text(
        'const TEXT_LOW_STAMINA = "疲れてきた……";\n'
        'const TEXT_LOWEST_STAMINA = "動けない……！\\nもう限界……！";\n'
        'const TEXT_DEDICATE_MESSAGE = "%1の加護を得た！";\n'
        'const TEXT_TAKEOFF = "服を脱いだ";', encoding="utf-8",
    )
    messages = {
        "疲れてきた……": "累了……", "動けない……！\nもう限界……！": "動不了……！\n到極限了……！",
        "%1の加護を得た！": "獲得%1的祝福！",
    }
    logged = {"服を脱いだ": "脫下了衣服"}
    targets = messages | logged
    adapter = RpgMakerAdapter()
    units = [u for u in adapter.extract(game) if "UskMiraStatusEX" in u.context.tags]
    for unit in units:
        unit.target = targets[unit.source]
    adapter.inject(units, game, tmp_path / "out")
    script = (tmp_path / "out/js/plugins.js").read_text(encoding="utf-8")
    [changes] = [
        json.loads(line.strip().removeprefix("var text = ").removesuffix(";"))
        for line in script.splitlines() if line.strip().startswith("var text = ")
    ]
    routed = {(route, *row) for route, rows in changes.items() for row in rows}
    assert routed == {
        *(("display", "UskMiraStatusEX", *row) for row in logged.items()),
        *(("message", "UskMiraStatusEX", *row) for row in messages.items()),
    }


def test_text_the_game_cannot_tell_apart_takes_one_translation(game, tmp_path):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    scripts = {
        "UskUniqueLog": 'USKLOG.forcedAddLog("勝利");\nUSKLOG.forcedAddLog("勝利");',
        "UskMiraStatusEX": 'const TEXT_TAKEOFF = "状態";',
        "SceneCustomMenuEx": 'const TEXT_STATE = "状態";',
    }
    for name, script in scripts.items():
        payload[1].append({"name": name, "status": True, "parameters": {}})
        (game / f"js/plugins/{name}.js").write_text(script, encoding="utf-8")
    registry.write_text(dump_registry(payload), encoding="utf-8")
    adapter = RpgMakerAdapter()
    units = [u for u in adapter.extract(game) if set(u.context.tags) & scripts.keys()]
    # The log and the menu windows look their text up separately.
    first, second, log, menu = units
    first.target, second.target, log.target, menu.target = "勝利了", "贏了", "狀態紀錄", "狀態"
    with pytest.raises(RpgMakerWriteError, match="cannot tell them apart"):
        adapter.inject(units, game, tmp_path / "invalid")
    second.target = first.target
    adapter.inject(units, game, tmp_path / "out")


@pytest.mark.parametrize("logged, source, clashing, distinct", [
    ("もう　限界", "疲れた", "もう\n限界", "累了"),
    ("Blessed Attack", "%1 blessed", "Blessed %1", "%1 got blessed"),
])
def test_a_status_message_may_not_become_another_log_text(
    game, tmp_path, logged, source, clashing, distinct
):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    scripts = {
        "UskUniqueLog": f'USKLOG.forcedAddLog("{logged}");',
        "UskMiraStatusEX": f'const TEXT_DEDICATE_MESSAGE = "{source}";',
    }
    for name, script in scripts.items():
        payload[1].append({"name": name, "status": True, "parameters": {}})
        (game / f"js/plugins/{name}.js").write_text(script, encoding="utf-8")
    registry.write_text(dump_registry(payload), encoding="utf-8")
    adapter = RpgMakerAdapter()
    log, message = [u for u in adapter.extract(game) if set(u.context.tags) & scripts.keys()]
    log.target, message.target = "到極限了", clashing
    with pytest.raises(RpgMakerWriteError, match="cannot tell them apart"):
        adapter.inject([log, message], game, tmp_path / "invalid")
    message.target = distinct
    adapter.inject([log, message], game, tmp_path / "out")


def test_display_translations_keep_the_source_placeholders(game, tmp_path):
    registry = game / "js/plugins.js"
    payload = load_registry(registry)
    payload[1].append({"name": "SceneCustomMenuEx", "status": True, "parameters": {}})
    registry.write_text(dump_registry(payload), encoding="utf-8")
    (game / "js/plugins/SceneCustomMenuEx.js").write_text(
        'eroParamList.push("\\\\C[16]▶上限 " + limit + "％");', encoding="utf-8"
    )
    adapter = RpgMakerAdapter()
    [unit] = [u for u in adapter.extract(game) if "SceneCustomMenuEx" in u.context.tags]
    unit.target = r"\C[16]▶Limit ％"
    with pytest.raises(RpgMakerWriteError, match="placeholders"):
        adapter.inject([unit], game, tmp_path / "invalid")
    unit.target = r"\C[16]▶Limit %1％"
    adapter.inject([unit], game, tmp_path / "out")
    assert "Limit %1" in (tmp_path / "out/js/plugins.js").read_text(encoding="utf-8")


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
    assert "__BOKUCHO_" not in script
    assert 'if (true) window.addEventListener("load", mount);' in script
    assert all(t in script for t in (r"\u7e7c\u7e8c", r"\u4f60\u597d", r"\u901f\u5ea6"))
    assert not restore_mount(game, patch)
    assert registry.read_bytes() == before
    assert not (game / "js/plugins/Bokucho.js").exists()
    (game / "data/unique/events.csv").write_text("op,new\n")
    with pytest.raises(InvalidProject, match="Missing plugin text: ExternMessage:op:6") as caught:
        build_patch(project, stub=stub)
    assert isinstance(caught.value.__cause__, RpgMakerWriteError)
