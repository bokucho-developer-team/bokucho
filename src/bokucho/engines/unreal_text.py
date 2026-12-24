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
_CONTROL = re.compile(r"[\0-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TEXT_FLAGS = 0xFF
_CULTURE_INVARIANT = 2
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
    return flags <= _TEXT_FLAGS and not flags & _CULTURE_INVARIANT and history == 0


def _text(data: bytes, at: int, namespace: bool) -> Found | None:
    """The text whose namespace, or whose key after an empty namespace, is at ``at``."""
    if not namespace and data[max(0, at - 4) : at] != bytes(4):
        return None
    if not _localizable(data, at if namespace else at - 4):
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


def asset_texts(data: bytes) -> Iterator[AssetText]:
    """Every localizable text of an asset, those of a string table included."""
    at = 0
    while match := _ASCII_STRING.search(data, at):
        # The pattern starts inside the string's length, whose last two bytes are zero.
        start = match.start() - 2
        at = match.start() + 1
        if start < 0 or data[start : start + 4] != struct.pack("<I", len(match[1])):
            continue
        if found := _found(data, start):
            texts, at = found
            yield from (text for text in texts if text.source.strip())
