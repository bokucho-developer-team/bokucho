"""Localizable text inside cooked Unreal Engine assets, found by its serialized shape.

A cooked asset does not say where its fields are without the game's own classes, but text
that can be localized always carries its namespace, key and source beside each other.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Iterator
from typing import NamedTuple

from bokucho.engines.unreal_binary import Reader

#: limit: a namespace, or the key of a text without one, is found only when it is ASCII;
#: search for UTF-16 strings too to find the others.
_ASCII_STRING = re.compile(rb"\0\0([\x21-\x7e][\x20-\x7e]*\0)")
#: The key the editor gives a text it creates.
_EDITOR_KEY = re.compile(rb"\x21\0\0\0[0-9A-F]{32}\0")
#: An empty namespace is written as no characters, or as its terminator alone.
_EMPTY = (bytes(4), b"\1\0\0\0\0")
#: A text literal in a Blueprint's compiled code: its source, key and namespace, each a string
#: of one-byte or two-byte characters.
_LITERAL_STRING = rb"(?:\x1f([\x01-\x7f]{0,65535}+)\0|\x34((?:[^\0].|\0[^\0]){0,65535}+)\0\0)"
_LITERAL = re.compile(rb"\x29\x01" + _LITERAL_STRING * 3, re.DOTALL)
_CONTROL = re.compile(r"[\0-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TEXT_FLAGS = 0xFF
CULTURE_INVARIANT = 2
_MOST_ENTRIES = 1 << 16


class AssetText(NamedTuple):
    namespace: str
    key: str
    source: str


Found = tuple[list[AssetText], int]


def _string(reader: Reader) -> str:
    text = reader.string()
    if _CONTROL.search(text):
        raise ValueError("this is not text")
    return text


def _localizable(data: bytes, at: int) -> bool:
    """Whether a text that has a namespace, key and source starts five bytes before ``at``."""
    if at < 5:
        return False
    flags, history = struct.unpack_from("<Ib", data, at - 5)
    return flags <= _TEXT_FLAGS and not flags & CULTURE_INVARIANT and history == 0


def _text(data: bytes, at: int, namespace: bool) -> Found | None:
    """The text whose namespace, or whose key after an empty namespace, is at ``at``."""
    starts = [at] if namespace else [at - len(e) for e in _EMPTY if data.endswith(e, 0, at)]
    if not any(_localizable(data, start) for start in starts):
        return None
    reader = Reader(data, at)
    text = AssetText(_string(reader) if namespace else "", _string(reader), _string(reader))
    return ([text], reader.at) if text.key and text.source.strip() else None


def _table(data: bytes, at: int) -> Found | None:
    """The entries of the string table whose namespace is at ``at``."""
    reader = Reader(data, at)
    namespace, count = _string(reader), reader.u32()
    if not 0 < count < _MOST_ENTRIES:
        return None
    texts = [AssetText(namespace, _string(reader), _string(reader)) for _ in range(count)]
    return (texts, reader.at) if all(text.key for text in texts) else None


def _found(data: bytes, at: int) -> Found | None:
    # The end of a text without a namespace reads as the start of one that has the key as
    # its namespace, and the other way round.
    order = (False, True) if _EDITOR_KEY.match(data, at) else (True, False)
    for parse in (*(lambda namespace=n: _text(data, at, namespace) for n in order),
                  lambda: _table(data, at)):
        try:
            if found := parse():
                return found
        except ValueError:  # the bytes only look like text
            continue
    return None


def _code_texts(data: bytes) -> Iterator[AssetText]:
    """The text literals of an asset's Blueprint code."""
    for match in _LITERAL.finditer(data):
        parts = match.groups(b"")
        try:
            source, key, namespace = (
                parts[at].decode("ascii") + parts[at + 1].decode("utf-16-le") for at in (0, 2, 4)
            )
        except UnicodeDecodeError:
            continue
        if key and source.strip() and not _CONTROL.search(source + key + namespace):
            yield AssetText(namespace, key, source)


def localizable_spans(data: bytes) -> Iterator[tuple[list[AssetText], int, int]]:
    """The localizable texts and string tables among an asset's fields, each with where its
    namespace starts and its last string ends."""
    at = 0
    while match := _ASCII_STRING.search(data, at):
        # The pattern starts inside the string's length, whose last two bytes are zero.
        start = match.start() - 2
        at = match.start() + 1
        if start < 0 or data[start : start + 4] != struct.pack("<I", len(match[1])):
            continue
        if found := _found(data, start):
            texts, at = found
            yield texts, start, at


def asset_texts(data: bytes) -> Iterator[AssetText]:
    """Every localizable text of an asset, those of string tables and code included."""
    yield from _code_texts(data)
    for texts, _, _ in localizable_spans(data):
        yield from (text for text in texts if text.source.strip())
