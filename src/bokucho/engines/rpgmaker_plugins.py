"""Display strings from enabled RPG Maker MZ plugins."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

from bokucho.engines.rpgmaker import RpgMakerWriteError, Slot
from bokucho.engines.rpgmaker_language import _NOTE_TAG, _NoteSlot, _ParameterSlot, load_registry

PLUGIN_TEXT = "PluginText"
_TEXT_TABLES = {
    "UskMiraTerms": ("TERMS",),
    "UskMiraStatusEX": ("TEXT_ACTION_STATE",),
    "UskMiraCoordinate": ("TEXT_WEAR", "TEXT_LEGCOLOR"),
}
# Where the game shows each plugin's display text.
_DISPLAY_PLUGINS = {
    "SceneCustomMenuEx": ("window",),
    "UskBattleWindowEx": ("window", "log"),
    "UskMiraStatusEX": ("log",),
}
# UskMiraStatusEX hands these to events, which show them in message windows.
_EVENT_MESSAGES = {"TEXT_LOW_STAMINA", "TEXT_LOWEST_STAMINA", "TEXT_DEDICATE_MESSAGE"}
_CONSTANT = re.compile(r'^\s*const (TEXT_\w+)\s*=\s*("(?:[^"\\\n]|\\.)+");?\s*$', re.M)
_LITERAL = re.compile(r'^\s*(\w+)\s*:\s*("(?:[^"\\]|\\.)*")\s*,?\s*(?://.*)?$', re.M)
_ID = re.compile(r"[\w.-]+", re.ASCII)
_SPEAKER = re.compile(r"(\s*:name\[)([^,\]\\]+)([,\]].*)", re.I)
_CODE = re.compile(r"\\[a-zA-Z]+(?:\[[^\]]*\])?")
_CJK = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u3400-\u9fff]")
_BEFORE_WORDS = re.compile(r"(?:\\*[A-Za-z]+\[[^\]]*\]?|[\W\d_])*")
_RETURN_LABEL = re.compile(r'(?:\breturn\s+|\+\s*)"((?:[^"\\\n]|\\.)*)"')
_COMPARED = re.compile(r"(?>\s+|/\*.*?\*/|//[^\n]*)*+(?:[=!]==?|[<>]|\?)", re.S)


_STRING = re.compile(r'"(?:[^"\\\r\n]|\\.)*"')
_DISPLAY_LINE = re.compile(
    r'(?:USKLOG\.addLog\(""\)|ES\.sv\(\d+,\s*(?:str \+ )?""(?: \+ decoStr \+ matStr)?\)'
    r'|let type = ES\.v\(\d+\) \? "" : ""'
    r'|(?P<condition>if\s*\((?:[^;{}"]|"")+\)\s*)?(?:(?:let|const)\s+)?'
    r'(?:str2?|text|decoStr|matStr|heatStr)'
    r'\s*\+?=\s*(?:str\s*\+\s*)?""(?:\s*\+\s*(?:id|str)\s*\+\s*"")?);?'
)
_DISPLAY_NOTES = {
    "Items": {"cond", "honorEffect", "skillNameVisible"},
    "Skills": {"skillNameVisible"},
    "Armors": {"special", "eroSpecial"},
}
_LOG_CALL = re.compile(
    rf"\s*USKLOG\.addLog\(\s*[A-Za-z_]\w*\s*\+\s*({_STRING.pattern})"
    rf"\s*\+\s*[A-Za-z_]\w*\s*\+\s*({_STRING.pattern})\s*\);?\s*"
)
_TOKEN = re.compile(
    r'''"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|//.*|/\*|[\w$]+|\s+|.'''
)
_REGEX = re.compile(r"/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/")
# What a template, comment or string is made of when it goes on past its line.
_TEXT_TOKENS = {
    "`": re.compile(r"`|\$\{|\\.?|\$|[^`\\$]+"),
    "/*": re.compile(r"\*/|\*|[^*]+"),
    '"': re.compile(r'"|\\.?|[^"\\]+'),
    "'": re.compile(r"'|\\.?|[^'\\]+"),
}
_CLOSED_BY = {
    "`": "`", "/*": "*/", '"': '"', "'": "'", "{": "}", "${": "}", "(": ")", "if (": ")",
}
_KEYWORDS = {
    "case", "delete", "do", "else", "in", "instanceof", "new", "of", "return", "throw",
    "typeof", "void",
}
_FORCED_LOG = re.compile(r'^\s*USKLOG\.forcedAddLog\(("(?:[^"\\]|\\.)+")\);?\s*$', re.M)
_STATUS_BLOCK = re.compile(
    r"^([ \t]*)const (TEXT_(?:PROFILE|PROVOKE|ONANI|SEX|TENTACLE|ORGASM(?:_AGAIN|_MORE|_LOG)?"
    r"|RELEASE|ENEMY_WEARBREAK|ENEMY_WEARTAKEOFF|ENEMY_EJECT))\s*=\s*[\[{](.*?)^\1[\]}];",
    re.M | re.S,
)
_STATUS_VALUE = re.compile(
    r'^[ \t]*(?:(?:"\w+"|\w+)\s*:\s*)?("(?:[^"\\\r\n]|\\.)+")[ \t]*,?[ \t]*(?://.*)?$', re.M
)
_STATUS_LIST = re.compile(r"\[[ \t]*(?://[^\n]*)?\n(.*?)^[ \t]*\]", re.M | re.S)
_STATUS_ENTRY = re.compile(r"^[ \t]*[^\s/].*$", re.M)
_TRAIT_LINE = re.compile(
    r"(?:else\s+)?(?:if\s*\([^;{}]*\)\s*)?"
    r"(exParamList|eroParamList|elementList|specialList|resistList)\.(?:push|unshift)\((.+)\);"
)
_TRAIT_VALUE = re.compile(
    rf"({_STRING.pattern})(?:\s*\+\s*(?:\w+|Math\.abs\(\w+\)|data\.name)"
    rf"(?:\s*\+\s*({_STRING.pattern}))?)?"
)


def _has_words(text: str) -> bool:
    """Whether anything is left to translate besides control codes, numbers and symbols."""
    return any(c.isalpha() for c in _CODE.sub("", text))


def display_notes(stem: str, record: dict) -> Iterator[Slot]:
    fields = _DISPLAY_NOTES.get(stem)
    note = record.get("note")
    if fields and isinstance(note, str):
        for tag, text in dict(_NOTE_TAG.findall(note)).items():
            if tag in fields and _has_words(text):
                yield _NoteSlot(
                    f"{record.get('id')}:note:{tag}", "term", text,
                    container=record, key="note", tag=tag,
                )


class _ScriptReader:
    """Reads a script line by line and tells its text from its code."""

    def __init__(self) -> None:
        self._open: list[str] = []
        self._last = ""

    def in_text(self) -> bool:
        """Whether the script is still inside a template, comment or string."""
        return any(mark in _TEXT_TOKENS for mark in self._open)

    def _token(self, line: str, at: int, inside: str) -> re.Match[str]:
        token = _TEXT_TOKENS.get(inside, _TOKEN).match(line, at)
        # A slash divides only after a value; anywhere else it opens a regular expression.
        value = self._last not in _KEYWORDS and re.search(r"[\w$)\]\"'`]$", self._last)
        if token[0] == "/" and inside not in _TEXT_TOKENS and not value:
            return _REGEX.match(line, at) or token
        return token

    def read(self, line: str) -> tuple[str, list[re.Match[str]]]:
        """The next line's code, with its strings emptied, and its double-quoted strings."""
        code, strings, at = "", [], 0
        while at < len(line):
            inside = self._open[-1] if self._open else ""
            token = self._token(line, at, inside)
            at, text = token.end(), token[0]
            if text == _CLOSED_BY.get(inside):
                self._open.pop()
                if inside != "/*":
                    code += text
                    self._last = "" if inside == "if (" else text
            elif inside in _TEXT_TOKENS:
                if text == "${":
                    self._open.append(text)
            elif text.isspace():
                code += text
            elif text == "/*":
                self._open.append(text)
            elif not text.startswith("//"):
                if text in _CLOSED_BY:
                    control = text == "(" and self._last in {"if", "for", "while", "with"}
                    self._open.append("if (" if control else text)
                elif text[0] == '"':
                    strings.append(token)
                quoted = len(text) > 1 and text[0] in "\"'/"
                code += text[0] + text[-1] if quoted else text
                self._last = text
        return code, strings


@dataclass(kw_only=True)
class _LiteralSlot(Slot):
    position: int

    def write(self, target: str) -> None:
        line = self.container[self.key]
        literal = _ScriptReader().read(line)[1][self.position]
        if json.loads(literal[0]) != self.text:
            raise RpgMakerWriteError(f"Stale message: {self.address}")
        super().write(line[:literal.start()] + json.dumps(target) + line[literal.end():])


def _event_literals(
    params: list, address: str, code: str, strings: list[re.Match[str]]
) -> Iterator[Slot]:
    display = _DISPLAY_LINE.fullmatch(code.strip())
    if not display:
        return
    first = (display["condition"] or "").count('""')
    for i, literal in enumerate(strings[first:], first):
        text = _decode(literal[0])
        if text and _has_words(text):
            yield _LiteralSlot(
                f"{address}:literal:{i}", "dialogue", text, container=params, key=0, position=i
            )


@dataclass(kw_only=True)
class _LogSlot(Slot):
    call: re.Match[str]

    def write(self, target: str) -> None:
        match = self.call
        if not target.startswith("%1") or re.findall(r"%\d+", target) != ["%1", "%2"]:
            raise RpgMakerWriteError(f"{self.address}: expected %1 followed by %2")
        first, last = target[2:].split("%2")
        line = match.string
        super().write(
            line[:match.start(1)] + json.dumps(first) + line[match.end(1):match.start(2)]
            + json.dumps(last) + line[match.end(2):]
        )


def _script_text(
    params: list, address: str, code: str, strings: list[re.Match[str]]
) -> Iterator[Slot]:
    match = _LOG_CALL.fullmatch(params[0])
    if not match:
        yield from _event_literals(params, address, code, strings)
        return
    try:
        text = f"%1{json.loads(match[1])}%2{json.loads(match[2])}"
    except ValueError:
        return
    yield _LogSlot(f"{address}:addLog", "dialogue", text, container=params, key=0, call=match)


def common_event_text(commands: list[dict], address: str) -> Iterator[Slot]:
    """Display text in MZ common event metadata and battle messages."""
    header = True
    notice = None
    script = _ScriptReader()
    for i, command in enumerate(commands):
        code = command.get("code")
        header = header and code == (108 if i == 0 else 408)
        params = command.get("parameters")
        if not isinstance(params, list) or not params or not isinstance(params[0], str):
            continue
        if header:
            # Only the initial comment block becomes metadata; the last tag wins.
            for tag, value in _NOTE_TAG.findall(params[0]):
                if tag == "eventNotice":
                    notice = _NoteSlot(
                        f"{address}:c{i}:eventNotice", "dialogue", value,
                        container=params, key=0, tag=tag,
                    )
        elif code in (355, 655):
            # The game runs a 355 and the 655s after it as one script.
            if code == 355:
                script = _ScriptReader()
            in_text = script.in_text()
            line = script.read(params[0])
            if not in_text and not script.in_text():
                yield from _script_text(params, f"{address}:c{i}", *line)
    if notice and notice.text.strip():
        yield notice


def _array(value: str) -> list[str]:
    values = json.loads(value) if value.startswith("[") else [value]
    return [item for item in values if isinstance(item, str) and item]


def _rows(text: str) -> Iterator[list[str]]:
    # ExternMessage permits literal pairs of quotes inside a multiline script.
    row: list[str] = []
    start = 0
    quoted = False
    for token in re.finditer(r'(?<!\\)"|,|\n', text + "\n"):
        if token[0] == '"':
            quoted = not quoted
        elif not quoted:
            value = text[start:token.start()]
            row.append(value[1:-1] if value.startswith('"') and value.endswith('"') else value)
            start = token.end()
            if token[0] == "\n":
                yield row
                row = []
    if quoted:
        raise ValueError("Unterminated plugin CSV field")


def _message_cells(
    data: Path, name: str, params: dict, on_error: Callable[[str], None] | None
) -> Iterator[tuple[str, str]]:
    tips = name == "UskCsvLoader"
    paths = _array(params.get("csvFiles" if tips else "Csv File Path", ""))
    column = 1 if tips else max(1, int(params.get("Default Reference Column Index") or 1))
    encoding = "utf-8" if tips else params.get("Csv File Encode", "utf-8").lower()
    if encoding not in {"utf-8", "utf8", "shift_jis", "shift-jis"}:
        raise ValueError(f"Unsupported CSV encoding: {encoding}")
    for path in paths:
        file = data / (path + ".csv" if tips else path)
        try:
            if file.suffix.lower() != ".csv" or not file.resolve().is_relative_to(data.resolve()):
                raise ValueError(f"Invalid plugin CSV path: {path}")
            text = file.read_text(encoding="utf-8-sig" if encoding.startswith("utf") else "cp932")
            rows = list(_rows(text))
        except (OSError, ValueError) as exc:
            if on_error is None:
                raise
            on_error(f"{name} ({path}): {exc}")
            continue
        for row in rows:
            key = row[0].strip() if tips else row[0]
            if len(row) < 2 or not _ID.fullmatch(key):
                continue
            yield key, row[column] if column < len(row) and row[column] else row[1]


def _messages(
    data: Path, name: str, params: dict, on_error: Callable[[str], None] | None
) -> Iterator[Slot]:
    tips = name == "UskCsvLoader"
    # Both loaders replace the whole message on each later assignment to a key.
    cells = dict(_message_cells(data, name, params, on_error))
    for key, cell in cells.items():
        lines = (cell.strip() if tips else cell).split("\n")
        script = False
        for i, line in enumerate(lines):
            raw = line.strip()
            if script:
                if raw == ":end":
                    script = False
                continue
            if raw.startswith(":script"):
                script = True
                continue
            speaker = _SPEAKER.fullmatch(line)
            if speaker:
                raw = speaker[2]
            elif not raw or raw.startswith((":", "//")):
                continue
            if not any(c.isalnum() for c in _CODE.sub("", raw)):
                continue
            yield Slot(
                f"{name}:{key}:{i}", "name" if speaker else "dialogue", raw,
                container=lines, key=i, tags=(name, key),
            )


def _decode(literal: str) -> str | None:
    """The text of a JavaScript string literal, or None when it uses an escape JSON lacks."""
    try:
        return json.loads(literal)
    except ValueError:
        return None


def _unused_values(body: str) -> set[int]:
    """Where a list by class holds its first two entries: no class and the player's."""
    return {
        entry.start()
        for entries in _STATUS_LIST.finditer(body)
        for entry in islice(_STATUS_ENTRY.finditer(body, *entries.span(1)), 2)
    }


def _status_text(source: str, name: str) -> Iterator[Slot]:
    age = re.search(rf'^[ \t]*const old = ({_STRING.pattern}) \+ TEXT_PROFILE\.old;', source, re.M)
    if age and (text := _decode(age[1])):
        yield Slot(f"{name}:TEXT_PROFILE:age", "term", text, key="age", tags=(name, "profile"))
    for _, block, body in _STATUS_BLOCK.findall(source):
        route = "profile" if block == "TEXT_PROFILE" else "display"
        unused = _unused_values(body) if block == "TEXT_RELEASE" else set()
        shown: dict[str, bool] = {}
        for value in _STATUS_VALUE.finditer(body):
            shown[value[1]] = shown.get(value[1], False) or value.start() not in unused
        for i, literal in enumerate(shown):
            text = _decode(literal)
            if text is not None and shown[literal] and _has_words(text):
                key = f"{block}:{i}"
                yield Slot(f"{name}:{key}", "term", text, key=key, tags=(name, route))


def _equipment_traits(source: str) -> Iterator[tuple[str, str]]:
    groups: dict[str, dict[str, None]] = {}
    bonus = ""
    for line in source.splitlines():
        line = line.strip()
        if bonus:
            if line == "elementList.push(text);":
                bonus = ""
            elif (suffix := re.fullmatch(rf"text = text \+ ({_STRING.pattern});", line)) and (
                tail := _decode(suffix[1])
            ) is not None:
                groups.setdefault("elementBonus", {})[bonus + tail] = None
        if match := _TRAIT_LINE.fullmatch(line):
            group, expression = match.groups()
        elif line.startswith("const text = ") and " + name + " in line:
            group, expression = "addStateList", line.removeprefix("const text = ").removesuffix(";")
        elif line.startswith("let text = ") and " + data.name + " in line:
            group, expression = "elementBonus", line.removeprefix("let text = ").removesuffix(";")
        else:
            continue
        value = _TRAIT_VALUE.fullmatch(expression)
        if not value:
            continue
        text = _decode(value[1])
        tail = _decode(value[2]) if value[2] else ""
        if text is None or tail is None:
            continue
        if value[1] != expression:
            text += "%1" + tail
        if group != "resistList" and not text.startswith(r"\C[16]▶"):
            continue
        if not _has_words(text):
            continue
        if group == "elementBonus":
            bonus = text
        else:
            groups.setdefault(group, {})[text] = None
    for group, values in groups.items():
        for i, text in enumerate(values):
            yield f"{group}:{i}", text


def _terms(data: Path, name: str) -> Iterator[Slot]:
    file = data.parent / "js" / "plugins" / f"{name}.js"
    if not file.is_file() or not file.resolve().is_relative_to(data.parent.resolve()):
        return
    source = file.read_text(encoding="utf-8-sig")
    if name in _DISPLAY_PLUGINS:
        if name == "UskMiraStatusEX":
            yield from _status_text(source, name)
        if name == "SceneCustomMenuEx":
            for key, text in _equipment_traits(source):
                yield Slot(f"{name}:{key}", "term", text, key=key, tags=(name, "traits"))
        labels = dict(_CONSTANT.findall(source))
        for block, body in re.findall(
            r"const (TEXT_(?:PREG_EFFECT|SP|ITEM|SKILL))\s*=\s*\{(.*?)^\s*\};", source, re.M | re.S
        ):
            labels.update((f"{block}:{k}", v) for k, v in _LITERAL.findall(body))
        for key, literal in labels.items():
            text = _decode(literal) or ""
            if len(text) > 1 and _has_words(text):
                route = "message" if key in _EVENT_MESSAGES else "display"
                yield Slot(f"{name}:{key}", "term", text, key=key, tags=(name, route))
        if name not in _TEXT_TABLES:
            return
    if name == "UskUniqueLog":
        for index, literal in enumerate(_FORCED_LOG.findall(source)):
            if (text := _decode(literal)) is not None:
                yield Slot(f"{name}:forcedAddLog:{index}", "term", text, key=index, tags=(name,))
        return
    for table_name in _TEXT_TABLES[name]:
        block = re.search(
            rf"\bconst\s+{table_name}\s*=\s*\{{(.*?)^\s*\}};", source, re.S | re.M
        )
        if not block:
            continue
        prefix = f"{table_name}:" if len(_TEXT_TABLES[name]) > 1 else ""
        table = {prefix + key: _decode(value) for key, value in _LITERAL.findall(block[1])}
        for key, text in table.items():
            if text:
                yield Slot(f"{name}:{key}", "term", text, container=table, key=key, tags=(name,))


def _labels(value: Any, path: tuple = ()) -> Iterator[tuple[tuple, str]]:
    if isinstance(value, str):
        if value and path and (
            path[-1] in {"Name", "OnText", "OffText", "jp", "en"}
            or (len(path) >= 2 and path[-2] == "StringItems" and isinstance(path[-1], int))
        ):
            yield path, value
            return
        if not value.startswith(("{", "[")):
            return
        try:
            value = json.loads(value)
        except ValueError:
            return
    if isinstance(value, (dict, list)):
        for key, child in (value.items() if isinstance(value, dict) else enumerate(value)):
            yield from _labels(child, (*path, key))


@dataclass
class _ReturnLabel(_ParameterSlot):
    script: str = ""
    start: int = 0
    end: int = 0

    def write(self, target: str) -> None:
        # TextScriptBase expands backslash codes before evaluating return labels.
        if re.search(r'["\\\r\n\x00-\x1f]', target):
            raise RpgMakerWriteError(f"Invalid script label: {self.address}")
        entries = json.loads(self.container[self.key])
        text = json.loads(entries[self.path[0]])["Text"]
        if text[:self.end] != self.script[:self.end]:
            raise RpgMakerWriteError(f"Stale script label: {self.address}")
        super().write(text[:self.start] + target + text[self.end:])


def _label_start(body: str) -> int:
    """Where the words of a script label begin, past its icon and color codes."""
    words = _CJK.search(body)
    return words.start() if words else _BEFORE_WORDS.match(body).end()


def _parameters(name: str, params: dict) -> Iterator[Slot]:
    for key, value in params.items():
        if name == "CustomizeConfigItem" and key not in {
            "NumberOptions", "StringOptions", "SwitchOptions", "VolumeOptions"
        }:
            continue
        if name in {"TextScriptBase", "ExtraWindow"}:
            if key != ("TextList" if name == "TextScriptBase" else "WindowList"):
                continue
            for i, item in enumerate(json.loads(value or "[]")):
                if not isinstance(item, str) or not item.startswith("{"):
                    continue
                entry = json.loads(item)
                text = entry.get("Text")
                if not text or not isinstance(text, str):
                    continue
                if name == "TextScriptBase" and text.startswith("(() => {"):
                    for match in reversed(list(_RETURN_LABEL.finditer(text))):
                        start = _label_start(match[1])
                        label = match[1][start:]
                        if label and "\\" not in label and not _COMPARED.match(text, match.end()):
                            yield _ReturnLabel(
                                f"{name}:{key}:{i}:return:{match.start()}", "term", label,
                                container=params, key=key, path=(i, "Text"), tags=(name,),
                                script=text, start=match.start(1) + start, end=match.end(1),
                            )
                    continue
                if re.search(r"[{};=()$]", text) or not _CODE.sub("", text).strip():
                    continue
                yield _ParameterSlot(
                    f"{name}:{key}:{i}:Text", "term", text, container=params, key=key,
                    path=(i, "Text"), tags=(name,),
                )
        else:
            for path, text in _labels(value):
                yield _ParameterSlot(
                    ":".join(map(str, (name, key, *path))), "term", text,
                    container=params, key=key, path=path, tags=(name,),
                )


def plugin_text(
    data: Path, *, on_error: Callable[[str], None] | None = None
) -> Iterator[Slot]:
    """Read enabled plugin text; extraction may report and skip unreadable sources."""
    for plugin in load_registry(data.parent / "js" / "plugins.js")[1]:
        if plugin.get("status") is not True:
            continue
        name = plugin.get("name")
        params = plugin.get("parameters") or {}
        try:
            if name in _TEXT_TABLES or name in _DISPLAY_PLUGINS or name == "UskUniqueLog":
                yield from _terms(data, name)
            elif name in {"ExternMessage", "UskCsvLoader"}:
                yield from _messages(data, name, params, on_error)
            elif name in {
                "CustomizeConfigItem", "Mano_InputConfig", "TextScriptBase", "ExtraWindow",
            }:
                yield from _parameters(name, params)
        except (OSError, ValueError) as exc:
            if on_error is None:
                raise
            on_error(f"{name}: {exc}")


def _matched_in(slot: Slot) -> tuple[str, ...]:
    """Where the running game knows this text by its source alone."""
    name, route = slot.tags[0], slot.tags[-1]
    if name == "UskUniqueLog":
        return ("log",)
    if name == "UskMiraCoordinate":
        return (str(slot.key).partition(":")[0],)
    if name not in _DISPLAY_PLUGINS:
        return ()
    return {"display": _DISPLAY_PLUGINS[name], "profile": ("window",)}.get(route, (route,))


def _check_messages(messages: dict[str, str], logs: dict[str, tuple[str, str]]) -> None:
    """Refuse a translated status message that can read like another log text."""
    # The log shows a message's first line break as a full-width space.
    logged = {
        source.replace("\n", "\u3000", 1): (address, target.replace("\n", "\u3000", 1))
        for source, (address, target) in logs.items()
    }
    for message, target in messages.items():
        words = re.split(r"%\d+", target.replace("\n", "\u3000", 1))
        shown = re.compile(".+".join(map(re.escape, words)))
        for source, (address, translation) in logged.items():
            if source != translation and shown.fullmatch(source):
                raise RpgMakerWriteError(
                    f"The translation of {message} can be the same text as {address} to the "
                    "game, which cannot tell them apart: word it differently"
                )


def plugin_script(data: Path, targets: dict[str, tuple[str, str]]) -> str:
    """Build a source-checked overlay for plugin-owned text."""
    changes: dict[str, list] = {}
    parameters: dict[tuple[str, str], tuple[dict, str]] = {}
    matched: dict[tuple[str, str], tuple[str, str]] = {}
    messages: dict[str, str] = {}
    pending = set(targets)
    for slot in plugin_text(data):
        if slot.address not in pending:
            continue
        pending.remove(slot.address)
        source, target = targets[slot.address]
        if source != slot.text:
            raise RpgMakerWriteError(f"Stale plugin text: {slot.address}")
        for place in _matched_in(slot):
            if place == "message" and source != target:
                messages[slot.address] = target
            address, other = matched.setdefault((place, source), (slot.address, target))
            if other != target:
                raise RpgMakerWriteError(
                    f"{address} and {slot.address} are the same text to the game, which "
                    "cannot tell them apart: give both the same translation"
                )
        if source == target:
            continue
        name = slot.tags[0]
        if isinstance(slot, _ParameterSlot):
            params = slot.container
            parameters.setdefault((name, slot.key), (params, params[slot.key]))
            slot.write(target)
        elif name in _DISPLAY_PLUGINS and len(slot.tags) == 2:
            if sorted(re.findall(r"%\d+", target)) != sorted(re.findall(r"%\d+", source)):
                raise RpgMakerWriteError(f"{slot.address}: placeholders must match the source")
            changes.setdefault(slot.tags[1], []).append([name, source, target])
        elif name in _TEXT_TABLES or name == "UskUniqueLog":
            changes.setdefault(name, []).append([slot.key, source, target])
        else:
            if ("\n" in target or "\r" in target or target.lstrip().startswith(":")
                    or (slot.kind == "name" and re.search(r"[\[\],\\]", target))):
                raise RpgMakerWriteError(f"Invalid message text: {slot.address}")
            line = slot.container[slot.key]
            speaker = _SPEAKER.fullmatch(line)
            translated = (speaker[1] + target + speaker[3] if speaker
                          else line.replace(source, target, 1))
            changes.setdefault(name, []).append([slot.tags[1], slot.key, line, translated])
    if pending:
        raise RpgMakerWriteError(f"Missing plugin text: {min(pending)}")
    _check_messages(messages, {text: at for (place, text), at in matched.items() if place == "log"})
    for (name, key), (params, original) in parameters.items():
        changes.setdefault("parameters", []).append([name, key, original, params[key]])
    if not changes:
        return ""
    template = Path(__file__).resolve().parents[1] / "resources" / "patches" / "rpgmaker_plugins.js"
    return template.read_text(encoding="utf-8").replace(
        "__BOKUCHO_PLUGIN_TEXT__", json.dumps(changes, ensure_ascii=True)
    )
