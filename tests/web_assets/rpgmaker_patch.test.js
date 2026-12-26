import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const template = readFileSync(
  new URL("../../src/bokucho/resources/patches/rpgmaker.js", import.meta.url), "utf8",
);

test("MZ boot reads original plugin terms before the first scene uses translations", () => {
  const overlay = readFileSync(
    new URL("../../src/bokucho/resources/patches/rpgmaker_plugins.js", import.meta.url), "utf8",
  );
  const terms = { menu: "Menu", title: "Title" };
  class Boot {
    start() {
      this.original = terms.menu;
      terms.title = "Custom title";
    }
  }
  const changes = { UskMiraTerms: [["menu", "Menu", "選單"], ["title", "Title", "標題"]] };
  const context = {
    Scene_Boot: Boot,
    USKTERMS: terms,
    window: { addEventListener(event, run) { if (event === "load") run(); } },
  };
  runInNewContext(overlay.replace("__BOKUCHO_PLUGIN_TEXT__", JSON.stringify(changes)), context);
  const boot = new Boot();
  boot.start();
  expect(boot.original).toBe("Menu");
  expect(terms).toEqual({ menu: "選單", title: "Custom title" });
});

test("MZ dresser labels preserve switch and variable IDs and read the current color", () => {
  const overlay = readFileSync(
    new URL("../../src/bokucho/resources/patches/rpgmaker_plugins.js", import.meta.url), "utf8",
  );
  const mira = {
    color: "白",
    dresserList() {
      return [{ name: "ジャケット", id: 236 }, { name: "ソックス", id: 236, isVariable: true }];
    },
    textCurrentDresser(row) { return row.isVariable ? this.color : "ON"; },
  };
  const context = { MIRA: mira, window: { addEventListener(_, run) { run(); } } };
  const changes = { UskMiraCoordinate: [
    ["TEXT_WEAR:jacket", "ジャケット", "外套"], ["TEXT_WEAR:leg", "ソックス", "襪子"],
    ["TEXT_LEGCOLOR:white", "白", "白色"], ["TEXT_LEGCOLOR:black", "黒", "黑色"],
  ] };
  runInNewContext(overlay.replace("__BOKUCHO_PLUGIN_TEXT__", JSON.stringify(changes)), context);
  const rows = mira.dresserList();
  expect(rows).toEqual([{ name: "外套", id: 236 }, { name: "襪子", id: 236, isVariable: true }]);
  expect(mira.textCurrentDresser(rows[0])).toBe("ON");
  expect(mira.textCurrentDresser(rows[1])).toBe("白色");
  mira.color = "黒";
  expect(mira.textCurrentDresser(rows[1])).toBe("黑色");
  mira.color = "custom";
  expect(mira.textCurrentDresser(rows[1])).toBe("custom");
});

test("MZ display translations keep log values, control codes and drawing arguments", () => {
  const overlay = readFileSync(
    new URL("../../src/bokucho/resources/patches/rpgmaker_plugins.js", import.meta.url), "utf8",
  );
  class Window {
    drawText(text, x) { return [text, x]; }
  }
  const context = {
    Window_Base: Window,
    USKLOG: { forcedAddLog(text, type) { return [text, type]; } },
    window: { addEventListener(event, run) { if (event === "load") run(); } },
  };
  const changes = {
    display: [
      ["SceneCustomMenuEx", "【取得条件】", "【取得條件】"],
      ["SceneCustomMenuEx", "『%1』耐性が向上", "『%1』抗性提升"],
      ["UskMiraStatusEX", "Cost: %1 [%2].", "消耗 %2 點 %1。"],
      ["UskMiraStatusEX", "結果 %2 / %1。", "結果：%1，%2。"],
      ["UskMiraStatusEX", "消費 %1", "%1 消耗"],
      ["UskMiraStatusEX", "%1は倒れた", "倒下的是%1"],
      ["SceneCustomMenuEx", "状態", "狀態"],
      ["SceneCustomMenuEx", "状態異常", "異常狀態"],
      ["SceneCustomMenuEx", "特殊：名称", "特殊名稱"],
      ["SceneCustomMenuEx", "名称：%1。", "名稱：%1。"],
      ["SceneCustomMenuEx", "Gold", "金幣"],
      ["SceneCustomMenuEx", " times", "次"],
      ["SceneCustomMenuEx", "ml", "毫升"],
      ["SceneCustomMenuEx", "%1 left", "剩下 %1"],
    ],
    profile: [["UskMiraStatusEX", "冒険者", "冒險者"]],
    UskUniqueLog: [[0, "\\P[1] wins", "\\P[1]勝利"], [1, "戦闘開始", "消費 5"]],
  };
  runInNewContext(overlay.replace("__BOKUCHO_PLUGIN_TEXT__", JSON.stringify(changes)), context);
  expect(new Window().drawText("\\C[2]【取得条件】", 15)).toEqual(["\\C[2]【取得條件】", 15]);
  const log = context.USKLOG;
  expect(new Window().drawText("冒険者\n『毒』耐性が向上", 0)).toEqual(["冒險者\n『毒』抗性提升", 0]);
  expect(log.forcedAddLog("冒険者", "log")).toEqual(["冒険者", "log"]);
  expect(log.forcedAddLog("Cost: MP [13].", "log")).toEqual(["消耗 13 點 MP。", "log"]);
  expect(log.forcedAddLog("\\P[1] wins", "log")).toEqual(["\\P[1]勝利", "log"]);
  expect(log.forcedAddLog("Cost: MP [13]!", "log")).toEqual(["Cost: MP [13]!", "log"]);
  expect(log.forcedAddLog("結果 B / A。", "log")).toEqual(["結果：A，B。", "log"]);
  expect(log.forcedAddLog("消費 123", "log")).toEqual(["123 消耗", "log"]);
  expect(log.forcedAddLog("\\C[2]消費 5\\C[0]", "log")).toEqual(["\\C[2]5 消耗\\C[0]", "log"]);
  expect(new Window().drawText("特殊：名称：通常、名称：毒。", 0))
    .toEqual(["特殊名稱：通常、名稱：毒。", 0]);
  expect(new Window().drawText("状態異常と状態", 0)).toEqual(["異常狀態と狀態", 0]);
  expect(log.forcedAddLog("戦闘開始", "log")).toEqual(["消費 5", "log"]);
  expect(new Window().drawText("\\C[2]Gold\\C[0]: 5 times, 1,200ml", 0))
    .toEqual(["\\C[2]金幣\\C[0]: 5次, 1,200毫升", 0]);
  const unrelated = "Golden Goldé html \\js[Gold] \\js[1 + Gold] \\tx[c_Gold] \\js[\"5 left\"] 5 timestamps";
  expect(new Window().drawText(unrelated, 0)).toEqual([unrelated, 0]);
  expect(new Window().drawText("\\C[2]5 left", 0)).toEqual(["\\C[2]剩下 5", 0]);
  expect(new Window().drawText("\\C[2]5\\C[0] left", 0)).toEqual(["剩下 \\C[2]5\\C[0]", 0]);
  expect(new Window().drawText("\\C[2]5\\FS[20] left", 0)).toEqual(["\\C[2]剩下 5\\FS[20]", 0]);
  expect(new Window().drawText("\\C[2]\\FS[20]5\\C[0] left", 0))
    .toEqual(["\\FS[20]剩下 \\C[2]5\\C[0]", 0]);
  expect(new Window().drawText("\\js[\"5 left\"] left", 0)).toEqual(["剩下 \\js[\"5 left\"]", 0]);
  expect(new Window().drawText("Gold ".repeat(20000), 0)).toEqual(["金幣 ".repeat(20000), 0]);
  expect(new Window().drawText("\\P[1] left\n5 left", 0)).toEqual(["剩下 \\P[1]\n剩下 5", 0]);
  const story = "x".repeat(200000);
  expect(new Window().drawText(`${story}\n5 left`, 0)).toEqual([`${story}\n剩下 5`, 0]);
  const long = "長".repeat(100);
  expect(new Window().drawText(`『${long}』耐性が向上`, 0)).toEqual([`『${long}』抗性提升`, 0]);
  expect(log.forcedAddLog(`${long}は倒れた`, "log")).toEqual([`倒下的是${long}`, "log"]);
  expect(log.forcedAddLog(`消費 ${long}\\C[0]`, "log")).toEqual([`${long} 消耗\\C[0]`, "log"]);
});

test("MZ messages handed to events are translated before a message window or the log shows them", () => {
  const overlay = readFileSync(
    new URL("../../src/bokucho/resources/patches/rpgmaker_plugins.js", import.meta.url), "utf8",
  );
  const mira = {
    getTextLowStamina() { return "疲れてきた……"; },
    getTextLowestStamina() { return "動けない……！\nもう限界……！"; },
    applyDedicateEffect(id) { return id ? { atk: id, message: "攻撃力の加護を得た！" } : false; },
  };
  const context = {
    MIRA: mira,
    USKLOG: { forcedAddLog(text) { return text; } },
    window: { addEventListener(event, run) { if (event === "load") run(); } },
  };
  const changes = {
    display: [
      ["UskMiraStatusEX", "疲れてきた……", "疲れてきた……（累了）"],
      ["UskMiraStatusEX", "動けない……！", "動彈不得！"],
    ],
    message: [
      ["UskMiraStatusEX", "疲れてきた……", "疲れてきた……（累了）"],
      ["UskMiraStatusEX", "動けない……！\nもう限界……！", "動けない……！\n（到極限了）"],
      ["UskMiraStatusEX", "%1の加護を得た！", "獲得%1的祝福！"],
    ],
  };
  runInNewContext(overlay.replace("__BOKUCHO_PLUGIN_TEXT__", JSON.stringify(changes)), context);
  const log = context.USKLOG;
  expect(log.forcedAddLog("疲れてきた……")).toBe("疲れてきた……（累了）");
  expect(mira.getTextLowStamina()).toBe("疲れてきた……（累了）");
  expect(log.forcedAddLog(mira.getTextLowStamina())).toBe("疲れてきた……（累了）");
  expect(mira.getTextLowestStamina()).toBe("動けない……！\n（到極限了）");
  expect(log.forcedAddLog("動けない……！　（到極限了）")).toBe("動けない……！　（到極限了）");
  expect(mira.applyDedicateEffect(3)).toEqual({ atk: 3, message: "獲得攻撃力的祝福！" });
  expect(mira.applyDedicateEffect(0)).toBe(false);
});

test("MZ equipment traits match a whole row and preserve signed values and drawing coordinates", () => {
  const overlay = readFileSync(
    new URL("../../src/bokucho/resources/patches/rpgmaker_plugins.js", import.meta.url), "utf8",
  );
  class Menu {
    drawTrait(text, x, y, width) { return [text, x, y, width]; }
  }
  const context = {
    Window_CustomMenu: Menu,
    window: { addEventListener(event, run) { if (event === "load") run(); } },
  };
  const traits = [
    ["SceneCustomMenuEx", "上限 %1％", "上限值 %1％"],
    ["SceneCustomMenuEx", "上限 +%1％", "上限提高 %1％"],
    ["SceneCustomMenuEx", "回数 %1", "%1 次"],
  ];
  runInNewContext(overlay.replace("__BOKUCHO_PLUGIN_TEXT__", JSON.stringify({ traits })), context);
  const row = text => new Menu().drawTrait(text, 4, 12, 245);
  expect(row("上限 -5％")).toEqual(["上限值 -5％", 4, 12, 245]);
  expect(row("上限 +15％")[0]).toBe("上限提高 15％");
  expect(row("回数 12")[0]).toBe("12 次");
  expect(row("回数 12\\C[0]")[0]).toBe("12 次\\C[0]");
  expect(row("other 回数 12")[0]).toBe("other 回数 12");
});

function plugin(translations, pictures = {}, extra = {}, loadsFirst = false) {
  const seen = [];
  const context = {
    ...extra,
    DataManager: {
      loadDataFile(name, source) { seen.push([name, source]); },
      onLoad(object) { seen.push(JSON.parse(JSON.stringify(object))); },
    },
    ImageManager: { loadBitmap(...args) { return args; } },
  };
  context.window = context;
  const values = {
    __BOKUCHO_TRANSLATIONS__: translations,
    __BOKUCHO_PICTURES__: pictures,
    __BOKUCHO_LOADS_FIRST__: loadsFirst,
  };
  runInNewContext(template.replace(/__BOKUCHO_(?:TRANSLATIONS|PICTURES|LOADS_FIRST)__/g,
    (token) => JSON.stringify(values[token])), context);
  return { context, seen };
}

test("database and map text is mounted before the original onLoad handler", () => {
  const { context, seen } = plugin({
    "Actors.json": [[{ path: [1, "name"], source: "Hero", target: "勇者" }]],
    "Map001.json": [[{ path: ["displayName"], source: "Town", target: "村莊" }]],
  });
  context.DataManager.loadDataFile("$dataActors", "Actors.json");
  context.$dataActors = [null, { name: "Hero", note: "script data" }];
  context.DataManager.onLoad(context.$dataActors);
  expect(seen[1]).toEqual([null, { name: "勇者", note: "script data" }]);
  context.DataManager.loadDataFile("$dataMap", "Map001.json");
  context.$dataMap = { displayName: "Town" };
  context.DataManager.onLoad(context.$dataMap);
  expect(context.$dataMap.displayName).toBe("村莊");
});

test("a changed line keeps its whole message and unrelated data unchanged", () => {
  const { context } = plugin({ "Map001.json": [[
    { path: ["lines", 0], source: "first", target: "第一行" },
    { path: ["lines", 1], source: "second", target: "第二行" },
  ]] });
  context.DataManager.loadDataFile("$dataMap", "Map001.json");
  context.$dataMap = { lines: ["first", "other version"], id: 3 };
  context.DataManager.onLoad(context.$dataMap);
  expect(context.$dataMap).toEqual({ lines: ["first", "other version"], id: 3 });
});

test("translated pictures load beside originals through the existing image loader", () => {
  const { context } = plugin({}, { "img/pictures/sign": true });
  expect(context.ImageManager.loadBitmap("img/pictures/", "sign", 0, true)).toEqual(
    ["bokucho/img/pictures/", "sign", 0, true],
  );
  expect(context.ImageManager.loadBitmap("img/pictures/", "other")).toEqual(
    ["img/pictures/", "other"],
  );
});

test("MV keeps its unencrypted system-image exception after mounting", () => {
  const { context } = plugin({}, { "img/system/Window": true }, {
    Decrypter: { checkImgIgnore(url) { return url === "img/system/Window.png"; } },
  });
  expect(context.Decrypter.checkImgIgnore("bokucho/img/system/Window.png")).toBe(true);
  expect(context.Decrypter.checkImgIgnore("bokucho/img/pictures/sign.png")).toBe(false);
  expect(context.Decrypter.checkImgIgnore("img/system/Window.png")).toBe(true);
});

test("loaded before other plugins, text and pictures survive a plugin that replaces the loaders", () => {
  const listeners = [];
  const { context } = plugin(
    { "Actors.json": [[{ path: [1, "name"], source: "Hero", target: "勇者" }]] },
    { "img/pictures/sign": true },
    { addEventListener(event, run) { if (event === "load") listeners.push(run); } },
    true,
  );
  const seen = [];
  context.DataManager.loadDataFile = (name, source) => { seen.push([name, source]); };
  context.DataManager.onLoad = (object) => { seen.push(object[1].name); };
  context.ImageManager.loadBitmap = (...args) => ["replaced", ...args];
  listeners.forEach((run) => run());
  context.DataManager.loadDataFile("$dataActors", "Actors.json");
  context.$dataActors = [null, { name: "Hero" }];
  context.DataManager.onLoad(context.$dataActors);
  expect(seen).toEqual([["$dataActors", "Actors.json"], "勇者"]);
  expect(context.ImageManager.loadBitmap("img/pictures/", "sign")).toEqual(
    ["replaced", "bokucho/img/pictures/", "sign"],
  );
});
