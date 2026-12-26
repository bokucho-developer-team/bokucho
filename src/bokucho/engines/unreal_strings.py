"""Text that a game shows without looking a translation up: it changes only where it is stored.

That is text the developer marked as the same in every language, and plain strings.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Mapping
from typing import NamedTuple

from bokucho.engines.unreal_binary import Reader, packed_string
from bokucho.engines.unreal_package import Edit, Export, exports, rewritten
from bokucho.engines.unreal_text import CULTURE_INVARIANT, localizable_spans

#: Text marked as the same in every language, and a plain string.
MARKED, PLAIN = "marked", "plain"

#: The flags of a text that has no history and holds a string.
_MARKED = re.compile(rb"([\x01-\x1f])\0\0\0\xff\x01\0\0\0")
#: The length of a string of two-byte characters.
_WIDE = re.compile(rb"(?=[\0-\xff][\xc0-\xff]\xff\xff)")
#: A string of two-byte characters in a Blueprint's compiled code.
CODE_STRING = re.compile(rb"\x34((?:[^\0].|\0[^\0]){1,4096}+)\0\0", re.DOTALL)
_FUNCTION = "/Script/CoreUObject.Function"
#: The program's classes that hold strings a player reads. The others may hold pictures,
#: shapes or sound, where chance bytes look like text.
_TEXT_CLASSES = ("/Script/UMG.", "/Script/Engine.DataTable", "/Script/Engine.CompositeDataTable",
                 "/Script/Engine.TextRenderComponent")
#: The first letter after those of the Latin alphabet.
_BEYOND_LATIN = "\u0370"
#: Characters too rare to be a text of their own.
_RARE_HAN = ("\u3400", "\u4dbf")


class Stored(NamedTuple):
    """A text's place: the whole string, its length included."""

    start: int
    end: int
    form: str
    text: str


class Classes:
    """What the classes of a game's program say about the objects in its packages."""

    def __init__(self, paths: Mapping[int, str], project: str) -> None:
        self._functions = {index for index, path in paths.items() if path == _FUNCTION}
        starts = (*_TEXT_CLASSES, f"/Script/{project}.")
        # What a class holds is its own description, not text.
        self._texts = {
            index
            for index, path in paths.items()
            if path.startswith(starts) and not path.endswith("GeneratedClass")
        }

    def holds_text(self, export: Export) -> bool:
        return not export.native or export.class_index in self._texts

    def is_code(self, export: Export) -> bool:
        return export.class_index in self._functions


def readable(text: str) -> bool:
    """Whether ``text`` is one a player can read."""
    if len(text) == 1 and _RARE_HAN[0] <= text <= _RARE_HAN[1]:
        return False
    plain = text.translate({ord(space): " " for space in "\r\n\t"})
    return any(map(str.isalpha, text)) and not any(
        unicodedata.category(letter) in ("Cc", "Cn", "Co", "Cs") for letter in plain
    )


def beyond_latin(text: str) -> bool:
    return any(letter >= _BEYOND_LATIN and letter.isalpha() for letter in text)


def _string(data: bytes, at: int, end: int) -> tuple[int, str] | None:
    """The end and text of the string at ``at``, when it is one a player can read."""
    reader = Reader(data, at)
    try:
        text = reader.string()
    except ValueError:
        return None
    return (reader.at, text) if reader.at <= end and readable(text) else None


def _marked(data: bytes, export: Export) -> Iterator[int]:
    """Where the string of a text marked as the same in every language may start."""
    for match in _MARKED.finditer(data, export.start, export.end):
        if match[1][0] & CULTURE_INVARIANT:
            yield match.end()


def _plain(data: bytes, export: Export) -> Iterator[int]:
    for match in _WIDE.finditer(data, export.start, export.end):
        yield match.start()


class _Taken:
    """The stretches of a package that hold a text already, in order."""

    def __init__(self, spans: Iterable[tuple[int, int]]) -> None:
        ordered = sorted(spans)
        self._starts = [start for start, _ in ordered]
        self._ends = [end for _, end in ordered]

    def take(self, start: int, end: int) -> bool:
        """Take a stretch; False when part of it is taken."""
        at = bisect_left(self._starts, end)
        if at and self._ends[at - 1] > start:
            return False
        self._starts.insert(at, start)
        self._ends.insert(at, end)
        return True


def stored_texts(data: bytes, classes: Classes) -> list[Stored]:
    """The texts of a package that no translation file changes, in order."""
    taken = _Taken((start, end) for _, start, end in localizable_spans(data))
    found: list[Stored] = []
    for export in filter(classes.holds_text, exports(data)):
        for form, places in ((MARKED, _marked), (PLAIN, _plain)):
            for start in places(data, export):
                string = _string(data, start, export.end)
                if string is None or form == PLAIN and not beyond_latin(string[1]):
                    continue
                end, text = string
                if taken.take(start, end):
                    found.append(Stored(start, end, form, text))
    return sorted(found)


def code_strings(data: bytes, classes: Classes) -> Iterator[str]:
    """The strings that a package's Blueprint code spells out, and may compare others with."""
    for export in filter(classes.is_code, exports(data)):
        for match in CODE_STRING.finditer(data, export.start, export.end):
            yield match[1].decode("utf-16-le", "replace")


def retexted(data: bytes, classes: Classes, targets: Mapping[tuple[str, str], str]) -> bytes:
    """``data`` with each stored text that ``targets`` has, by form and text, replaced."""
    edits = []
    missing = set(targets)
    for start, end, form, text in stored_texts(data, classes):
        if (form, text) in targets:
            edits.append(Edit(start, end, packed_string(targets[form, text])))
            missing.discard((form, text))
    if missing:
        raise ValueError(f"{next(iter(missing))[1]!r} is no longer there")
    return rewritten(data, edits)
