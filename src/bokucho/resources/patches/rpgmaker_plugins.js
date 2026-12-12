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

    window.addEventListener("load", function () {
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
        if (text.UskMiraStatusEX && typeof MIRA !== "undefined" && MIRA.getTextAction) {
            var action = MIRA.getTextAction;
            MIRA.getTextAction = function () {
                var original = action.apply(this, arguments);
                var match = text.UskMiraStatusEX.find(function (entry) { return entry[1] === original; });
                return match ? match[2] : original;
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
