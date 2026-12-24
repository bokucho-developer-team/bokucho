(function () {
    "use strict";
    var text = __BOKUCHO_PLUGIN_TEXT__;
    (text.parameters || []).forEach(function (change) {
        $plugins.forEach(function (plugin) {
            if (plugin.status && plugin.name === change[0] && plugin.parameters[change[1]] === change[2]) {
                plugin.parameters[change[1]] = change[3];
            }
        });
    });

    function rewrite(rows, changes, external) {
        var messages = Object.create(null);
        changes.forEach(function (change) {
            var id = change[0];
            if (!Object.prototype.hasOwnProperty.call(rows, id)) return;
            var index = external ? $externMessage.ValueReferenceColumnIndex - 1 : 0;
            var row = external ? rows[id] : [rows[id]];
            if (!row[index]) index = 0;
            if (typeof row[index] !== "string") return;
            var lines = messages[id] || (messages[id] = row[index].split("\n"));
            if (lines[change[1]] === change[2]) lines[change[1]] = change[3];
        });
        Object.keys(messages).forEach(function (id) {
            var value = messages[id].join("\n");
            if (external) {
                var index = $externMessage.ValueReferenceColumnIndex - 1;
                rows[id][rows[id][index] ? index : 0] = value;
            } else {
                rows[id] = value;
            }
        });
    }

    // These alphabets separate words, so a word is not matched inside a longer one.
    var LETTER = "[\\p{sc=Latn}\\p{sc=Cyrl}\\p{sc=Grek}\\p{M}_]";
    var STARTS_WITH_LETTER = new RegExp("^" + LETTER, "u"), ENDS_WITH_LETTER = new RegExp(LETTER + "$", "u");
    var STYLE_CODE = "\\\\(?:[Cc]|[Tt][Xx]|[Ff][Ss])\\[[^\\]\\r\\n]*\\]", STYLES = new RegExp(STYLE_CODE, "g");
    var COLOR = /\\(?:C|TX)\[/i, FONT_SIZE = /\\FS\[/i;

    // A control code's argument is a name or a script, never shown text: marked, it matches no label.
    function markArguments(value) {
        return value.replace(/(\\[A-Za-z]+\[)([^\]\r\n]+)/g, function (code, name, argument) {
            return name + argument.replace(/%\d+|[^]/gu, function (s) {
                return /^%\d/.test(s) ? s : "\uffff" + s;
            });
        });
    }

    function textPattern(s, first, last) {
        var part = s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        if (first && STARTS_WITH_LETTER.test(s)) part = "(?<!" + LETTER + ")" + part;
        return last && ENDS_WITH_LETTER.test(s) ? part + "(?!" + LETTER + ")" : part;
    }

    function displayRules(entries, wholeRow) {
        return entries.map(function (entry) {
            var texts = markArguments(entry[1]).split(/%\d+/), end = texts.length - 1;
            var parts = texts.map(function (s, i) {
                return textPattern(s, !wholeRow && i === 0, !wholeRow && i === end);
            });
            // Style codes before a value that opens the text are kept apart from it.
            parts[0] = "(" + (texts[0] ? "" : "(?:" + STYLE_CODE + ")*") + ")" + parts[0];
            var pattern = parts.reduce(function (head, next, i) {
                // A placeholder holds the text up to the first occurrence of what follows it.
                if (i < end || next && !wholeRow) {
                    return head + "([^\\r\\n](?:(?!" + next + ")[^\\r\\n])*)" + next;
                }
                // One that ends the source holds the rest of the line before trailing control codes.
                return head + "([^\\r\\n]+?)"
                    + (next || "(?=(?:\\\\[A-Za-z]+(?:\\[[^\\]\\r\\n]*\\])?)*(?:[\\r\\n]|$))");
            });
            // A trailing placeholder's lookahead already ends the row before its reset codes.
            if (wholeRow) pattern = "^" + pattern + (texts[end] ? "$" : "");
            // A value that opens the text starts with its line, or right after the previous match.
            var opens = !wholeRow && !texts[0];
            return {
                texts: texts,
                pattern: new RegExp(opens ? "(?<![^\\r\\n])" + pattern : pattern, "gu"),
                next: opens && new RegExp(pattern, "yu"),
                numbers: (entry[1].match(/%\d+/g) || []).map(function (t) { return t.slice(1); }),
                target: entry[2],
            };
        });
    }

    function translateDisplay(owner, method, entries) {
        var original = owner[method];
        if (!original || !entries.length) return;
        var rules = displayRules(entries, method === "drawTrait");
        owner[method] = function (value) {
            if (typeof value === "string") arguments[0] = translateText(rules, value);
            return original.apply(this, arguments);
        };
    }

    // `found` is the rule's match from an earlier search; it stands until the text passes it.
    function search(rule, value, at, found) {
        if (rule.next) {
            rule.next.lastIndex = at;
            var match = rule.next.exec(value);
            if (match) return match;
        }
        if (found === null || found && found.index >= at) return found;
        rule.pattern.lastIndex = at;
        return rule.pattern.exec(value);
    }

    // Rules match the original text only; among overlapping matches the earliest, then the longest, wins.
    function translateText(rules, value) {
        var out = "", at = 0, found = [];
        value = markArguments(value);
        rules = rules.filter(function (rule) {
            return rule.texts.every(function (s) { return value.indexOf(s) >= 0; });
        });
        for (;;) {
            var best = null;
            rules.forEach(function (rule, i) {
                var match = found[i] = search(rule, value, at, found[i]);
                if (match && match[0] && (!best || match.index < best.match.index
                        || match.index === best.match.index && match[0].length > best.match[0].length)) {
                    best = { rule: rule, match: match };
                }
            });
            if (!best) return (out + value.slice(at)).replace(/\uffff/g, "");
            var values = best.match.slice(2), own = "";
            // A color or font size that changes again inside the value is the value's own.
            var style = best.match[1].replace(STYLES, function (code) {
                if (!(COLOR.test(code) ? COLOR : FONT_SIZE).test(values[0])) return code;
                own += code;
                return "";
            });
            if (own) values[0] = own + values[0];
            out += value.slice(at, best.match.index) + style;
            out += best.rule.target.replace(/%(\d+)/g, function (token, n) {
                var i = best.rule.numbers.indexOf(n);
                return i < 0 ? token : values[i];
            });
            at = best.match.index + best.match[0].length;
        }
    }

    window.addEventListener("load", function () {
        var rawLog = typeof USKLOG !== "undefined" && USKLOG.forcedAddLog;
        if (text.traits && typeof Window_CustomMenu !== "undefined") {
            // Prefer the explicit positive sign over a placeholder that also matches signed values.
            text.traits.sort(function (a, b) { return b[1].length - a[1].length; });
            translateDisplay(Window_CustomMenu.prototype, "drawTrait", text.traits);
        }
        if (text.display || text.profile) {
            var display = text.display || [];
            var labels = display.filter(function (e) { return e[0] !== "UskMiraStatusEX"; })
                .concat(text.profile || []);
            if (typeof Window_Base !== "undefined") {
                translateDisplay(Window_Base.prototype, "drawText", labels);
                translateDisplay(Window_Base.prototype, "createTextState", labels);
            }
            if (typeof USKLOG !== "undefined") {
                translateDisplay(USKLOG, "forcedAddLog", display.filter(function (e) {
                    return e[0] !== "SceneCustomMenuEx";
                }));
            }
        }
        var handed = Object.create(null);
        if (text.message && typeof MIRA !== "undefined") {
            // Events copy these into a variable and show it in a message window.
            var messages = displayRules(text.message);
            var handOver = function (message) {
                var translated = translateText(messages, message);
                // The log shows a message's first line break as a full-width space.
                if (translated !== message) {
                    handed[translated] = handed[translated.replace("\n", "\u3000")] = true;
                }
                return translated;
            };
            ["getTextLowStamina", "getTextLowestStamina"].forEach(function (method) {
                var original = MIRA[method];
                if (original) MIRA[method] = function () {
                    return handOver(original.apply(this, arguments));
                };
            });
            var dedicate = MIRA.applyDedicateEffect;
            if (dedicate) MIRA.applyDedicateEffect = function () {
                var result = dedicate.apply(this, arguments);
                if (result) result.message = handOver(result.message);
                return result;
            };
        }
        if (text.UskMiraTerms && typeof USKTERMS !== "undefined") {
            // Other plugins read the original terms during boot before any scene displays them.
            var start = Scene_Boot.prototype.start;
            Scene_Boot.prototype.start = function () {
                var result = start.apply(this, arguments);
                text.UskMiraTerms.forEach(function (change) {
                    if (USKTERMS[change[0]] === change[1]) USKTERMS[change[0]] = change[2];
                });
                return result;
            };
        }
        if (text.UskMiraCoordinate && typeof MIRA !== "undefined") {
            var dresserLabel = function (prefix, value) {
                var match = text.UskMiraCoordinate.find(function (entry) {
                    return entry[0].indexOf(prefix) === 0 && entry[1] === value;
                });
                return match ? match[2] : value;
            };
            var list = MIRA.dresserList;
            if (list) MIRA.dresserList = function () {
                var rows = list.apply(this, arguments);
                rows.forEach(function (row) {
                    row.name = dresserLabel("TEXT_WEAR:", row.name);
                });
                return rows;
            };
            var current = MIRA.textCurrentDresser;
            if (current) MIRA.textCurrentDresser = function (row) {
                var value = current.apply(this, arguments);
                return row.isVariable ? dresserLabel("TEXT_LEGCOLOR:", value) : value;
            };
        }
        if (text.UskMiraStatusEX && typeof MIRA !== "undefined" && MIRA.getTextAction) {
            var action = MIRA.getTextAction;
            MIRA.getTextAction = function () {
                var original = action.apply(this, arguments);
                var match = text.UskMiraStatusEX.find(function (entry) { return entry[1] === original; });
                return match ? match[2] : original;
            };
        }
        if ((text.UskUniqueLog || text.message) && rawLog) {
            var log = USKLOG.forcedAddLog, lines = text.UskUniqueLog || [];
            USKLOG.forcedAddLog = function (message) {
                // Display rules apply only to the original text, never to a finished translation.
                if (handed[message]) return rawLog.apply(this, arguments);
                var match = lines.find(function (entry) { return entry[1] === message; });
                if (!match) return log.apply(this, arguments);
                arguments[0] = match[2];
                return rawLog.apply(this, arguments);
            };
        }
        if (text.ExternMessage && typeof $externMessage !== "undefined") {
            var setup = $externMessage.setup;
            $externMessage.setup = function () {
                var previous = this._map;
                var result = setup.apply(this, arguments);
                if (this._map && previous !== this._map) rewrite(this._map, text.ExternMessage, true);
                return result;
            };
        }
        if (text.UskCsvLoader && typeof USKCSV !== "undefined" && Scene_Boot.prototype.parseUskCsv) {
            var parse = Scene_Boot.prototype.parseUskCsv;
            Scene_Boot.prototype.parseUskCsv = function () {
                var result = parse.apply(this, arguments);
                rewrite(USKCSV, text.UskCsvLoader, false);
                return result;
            };
        }
    });
}());
