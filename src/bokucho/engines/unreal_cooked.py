"""Packages as Unreal Engine 4 keeps them in ``.pak`` archives, and the texts they store.

Each field of an object names its type and says how long it is, so a text is found by its
type, and every field around it is told its new length.
"""

from __future__ import annotations

import re
import struct
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from itertools import accumulate
from typing import NamedTuple

from bokucho.engines.unreal_binary import Reader, packed_string
from bokucho.engines.unreal_package import Edit
from bokucho.engines.unreal_strings import (
    CODE_STRING,
    MARKED,
    PLAIN,
    beyond_latin,
    readable,
)

_TAG = 0x9E2A83C1
_LEGACY_VERSION = -7
_COOKED = 0x80000000
#: Such a package leaves out the types and lengths of its fields.
_UNVERSIONED_FIELDS = 0x2000
_TABLES = struct.Struct("<13i")
_IMPORT = struct.Struct("<16xi2i")
_EXPORT = struct.Struct("<i24x2q60x")
_LENGTHS = struct.Struct("<2q")
_LENGTHS_AT = 28
_FUNCTION = "/Script/CoreUObject.Function"
_DATA_TABLES = ("/Script/Engine.DataTable", "/Script/Engine.CompositeDataTable")

_STRING, _TEXT, _STRUCT = "StrProperty", "TextProperty", "StructProperty"
_TEXTUAL = frozenset({_STRING, _TEXT, _STRUCT})
#: The bytes an item of a list takes, by its type.
_ITEM_SIZES = {
    "BoolProperty": 1, "ByteProperty": 1, "Int8Property": 1, "Int16Property": 2,
    "UInt16Property": 2, "IntProperty": 4, "UInt32Property": 4, "FloatProperty": 4,
    "ObjectProperty": 4, "Int64Property": 8, "UInt64Property": 8, "DoubleProperty": 8,
    "NameProperty": 8, "EnumProperty": 8,
}  # fmt: skip
#: The types a field names beside its own: of its enumeration, items, or keys and values.
_NAMED_TYPES = {
    "ByteProperty": 1, "EnumProperty": 1, "ArrayProperty": 1, "SetProperty": 1, "MapProperty": 2,
}  # fmt: skip
#: How a text came to be: spelled out, localizable, or an entry of a string table.
_SPELLED, _LOCALIZABLE, _TABLE_ENTRY = -1, 0, 11
#: Data kept inside an object says where it starts: the eight bytes before it.
_MAYBE_OFFSET = re.compile(rb"(?=[\0-\xff]{4}\0{4})")


class Stored(NamedTuple):
    """A text's place, its length included, and where the fields around it say how long
    they are."""

    start: int
    end: int
    form: str
    text: str
    lengths: tuple[int, ...]


class _Export(NamedTuple):
    start: int
    end: int
    #: The path of a class of the program; empty for a Blueprint's.
    class_path: str
    #: Where the header says how long the object is and where it lies.
    entry: int


class _Package(NamedTuple):
    names: list[str]
    exports: list[_Export]
    #: Where the header says where the objects end.
    end_at: int


def header_size(data: bytes) -> int:
    """How long the header of the package that starts with ``data`` is."""
    reader = Reader(data, 20)
    reader.take(20 * reader.u32())
    return reader.u32()


def may_store_text(header: bytes) -> bool:
    """Whether a package that starts with ``header`` has fields of text, or code that may
    spell one out."""
    return any(f"{kind}\0".encode() in header for kind in (_STRING, _TEXT, "\0Function"))


def _package(data: bytes) -> _Package:
    """The parts of a package; a ``ValueError`` when it is laid out in a way that is not
    known."""
    reader = Reader(data)
    if reader.u32() != _TAG or reader.i32() != _LEGACY_VERSION:
        raise ValueError("this is not an Unreal Engine 4 package")
    reader.take(12)
    reader.take(20 * reader.u32())
    start = reader.u32()
    reader.string()
    flags = reader.u32()
    if not flags & _COOKED or flags & _UNVERSIONED_FIELDS:
        raise ValueError("the package does not describe its fields")
    tables = _TABLES.unpack(reader.take(_TABLES.size))
    count, names_at, _, _, exports, exports_at, imports, imports_at, exports_end = tables[:9]
    names = _names(data, names_at, count, imports_at)
    if (
        imports_at + imports * _IMPORT.size != exports_at
        or exports_at + exports * _EXPORT.size != exports_end
        or not 0 <= exports_end <= start <= len(data)
    ):
        raise ValueError("the package's header is not known")
    end_at = _end_at(reader)
    paths = _import_paths(data[imports_at:exports_at], names)
    found = []
    for entry in range(exports_at, exports_end, _EXPORT.size):
        class_index, size, offset = _EXPORT.unpack_from(data, entry)
        if class_index < -imports:
            raise ValueError("the package's header is not known")
        path = paths[-class_index - 1] if class_index < 0 else ""
        found.append(_Export(offset, offset + size, path, entry))
    found.sort()
    at = start
    for export in found:
        if export.start != at or export.end < at:
            raise ValueError("the package's objects do not follow each other")
        at = export.end
    if Reader(data, end_at).u64() != at or at > len(data):
        raise ValueError("the package's objects do not end where it says")
    return _Package(names, found, end_at)


def _names(data: bytes, at: int, count: int, end: int) -> list[str]:
    reader = Reader(data, at)
    names = []
    for _ in range(count):
        names.append(reader.string())
        reader.take(4)
    if reader.at != end:
        raise ValueError("the package's header is not known")
    return names


def _end_at(reader: Reader) -> int:
    """Where the header says where the objects end; ``reader`` is after the tables."""
    reader.take(16)
    reader.take(8 * reader.u32())
    for _ in range(2):  # the engine that made the package, and the oldest that reads it
        reader.take(10)
        reader.string()
    reader.take(4)
    if reader.u32():
        raise ValueError("the package is compressed")
    reader.take(4)
    for _ in range(reader.u32()):
        reader.string()
    reader.take(4)
    return reader.at


def _import_paths(table: bytes, names: list[str]) -> list[str]:
    """The path of each object that comes from the program, such as
    ``/Script/Engine.DataTable``; empty for one from another package."""
    imports = list(_IMPORT.iter_unpack(table))
    if any(not 0 <= name < len(names) for _, name, _ in imports):
        raise ValueError("the package's header is not known")
    paths = []
    for outer, name, _ in imports:
        parent = names[imports[-outer - 1][1]] if -len(imports) <= outer < 0 else ""
        paths.append(f"{parent}.{names[name]}" if parent.startswith("/Script/") else "")
    return paths


class _Fields:
    """The texts among the fields of a package's objects."""

    def __init__(self, data: bytes, names: list[str]) -> None:
        self._names = names
        self._reader = Reader(data)
        #: How a field, or a list, names that it holds text.
        self._kinds = [
            struct.pack("<2i", names.index(kind), 0) for kind in (_STRING, _TEXT) if kind in names
        ]
        self.found: list[Stored] = []

    def of(self, export: _Export) -> None:
        """Collect the texts of an object; what follows its fields is left alone, but for
        the rows of a data table."""
        reader = self._reader
        if all(reader.data.find(kind, export.start, export.end) < 0 for kind in self._kinds):
            return
        reader.at = export.start
        try:
            self._fields(export.end, ())
            if export.class_path not in _DATA_TABLES:
                return
            if reader.u32():
                reader.take(16)
            for _ in range(reader.u32()):
                self._name()
                self._fields(export.end, ())
        except ValueError:  # an object that does not start with its fields
            return

    def after(self, export: _Export) -> int:
        """Where the data after an object's fields starts; the object's own start when it
        does not start with fields."""
        reader = self._reader
        reader.at = export.start
        try:
            while self._name() != "None":
                *_, reader.at = self._head()
        except ValueError:
            return export.start
        return reader.at if reader.at <= export.end else export.start

    def _name(self) -> str:
        index, _ = self._reader.i32(), self._reader.i32()
        if not 0 <= index < len(self._names):
            raise ValueError("a field has no name")
        return self._names[index]

    def _fields(self, end: int, lengths: tuple[int, ...]) -> None:
        while self._name() != "None":
            kind, types, length_at, stop = self._head()
            if stop > end:
                raise ValueError("a field is longer than what holds it")
            known = len(self.found)
            try:
                self._value(kind, types, stop, (*lengths, length_at))
            except ValueError:  # a value in a form of its own
                del self.found[known:]
            self._reader.at = stop

    def _head(self) -> tuple[str, list[str], int, int]:
        """A field's type, the types it names beside it, where its length is, and its end."""
        reader = self._reader
        kind = self._name()
        length_at = reader.at
        length, _ = reader.i32(), reader.i32()
        if length < 0:
            raise ValueError("a field has no length")
        types = [self._name() for _ in range(_NAMED_TYPES.get(kind, 0))]
        if kind == _STRUCT:
            reader.take(24)
        elif kind == "BoolProperty":
            reader.take(1)
        if reader.u8():
            reader.take(16)
        return kind, types, length_at, reader.at + length

    def _value(self, kind: str, types: list[str], stop: int, lengths: tuple[int, ...]) -> None:
        if kind in _TEXTUAL:
            self._item(kind, stop, lengths)
        elif kind in ("ArrayProperty", "SetProperty", "MapProperty") and _TEXTUAL & {*types}:
            if kind != "ArrayProperty":
                self._items(types[:1], stop, lengths)  # the keys it takes away
            self._items(types, stop, lengths, tagged=kind == "ArrayProperty")
        else:
            return
        if self._reader.at != stop:
            raise ValueError("a field is not as long as it says")

    def _items(
        self, types: list[str], stop: int, lengths: tuple[int, ...], tagged: bool = False
    ) -> None:
        count = self._reader.u32()
        if tagged and types == [_STRUCT]:
            # An array describes its structures once, before the first.
            self._name()
            _, _, length_at, _ = self._head()
            lengths = (*lengths, length_at)
        for _ in range(count):
            for kind in types:
                self._item(kind, stop, lengths)

    def _item(self, kind: str, stop: int, lengths: tuple[int, ...]) -> None:
        if kind == _STRUCT:
            self._fields(stop, lengths)
        elif kind == _STRING:
            self._string(PLAIN, lengths)
        elif kind == _TEXT:
            self._text(stop, lengths)
        elif kind in _ITEM_SIZES:
            self._reader.take(_ITEM_SIZES[kind])
        elif kind == "SoftObjectProperty":
            self._name()
            self._reader.string()
        else:
            raise ValueError(f"the length of {kind} is not known")

    def _text(self, stop: int, lengths: tuple[int, ...]) -> None:
        reader = self._reader
        reader.take(4)
        history = struct.unpack("<b", reader.take(1))[0]
        if history == _SPELLED:
            # Before 4.23 nothing follows.
            if reader.at < stop and reader.u32():
                self._string(MARKED, lengths)
        elif history == _LOCALIZABLE:
            reader.string()
            if reader.string():
                reader.string()
            else:  # no translation can name it
                self._string(MARKED, lengths)
        elif history == _TABLE_ENTRY:
            self._name()
            reader.string()
        else:
            raise ValueError("a text is made of others")

    def _string(self, form: str, lengths: tuple[int, ...]) -> None:
        start = self._reader.at
        text = self._reader.string()
        if readable(text) and (form == MARKED or beyond_latin(text)):
            self.found.append(Stored(start, self._reader.at, form, text, lengths))


def _stored(data: bytes, package: _Package) -> list[Stored]:
    fields = _Fields(data, package.names)
    for export in package.exports:
        fields.of(export)
    return fields.found


def stored_texts(data: bytes) -> list[Stored]:
    """The texts of a package that no translation file changes, in order."""
    return _stored(data, _package(data))


def code_strings(data: bytes) -> Iterator[str]:
    """The strings that a package's Blueprint code spells out, and may compare others with."""
    for export in _package(data).exports:
        if export.class_path == _FUNCTION:
            for match in CODE_STRING.finditer(data, export.start, export.end):
                yield match[1].decode("utf-16-le", "replace")


def retexted(data: bytes, targets: Mapping[tuple[str, str], str]) -> bytes:
    """``data`` with each stored text that ``targets`` has, by form and text, replaced."""
    package = _package(data)
    edits = []
    grown: Counter[int] = Counter()
    missing = set(targets)
    for start, end, form, text, lengths in _stored(data, package):
        if (form, text) in targets:
            edit = Edit(start, end, packed_string(targets[form, text]))
            edits.append(edit)
            grown.update(dict.fromkeys(lengths, _growth(edit)))
            missing.discard((form, text))
    if missing:
        raise ValueError(f"{next(iter(missing))[1]!r} is no longer there")
    for at, more in grown.items():
        length = struct.unpack_from("<i", data, at)[0]
        edits.append(Edit(at, at + 4, struct.pack("<i", length + more)))
    return _rewritten(data, package, sorted(edits))


def _growth(edit: Edit) -> int:
    return len(edit.data) - (edit.end - edit.start)


def _offsets(data: bytes, package: _Package) -> Iterator[int]:
    """Where an object says at which byte of the package the data after it starts: never
    among its fields, nor in the rows of a data table."""
    fields = _Fields(data, package.names)
    for export in package.exports:
        if export.class_path in _DATA_TABLES:
            continue
        for match in _MAYBE_OFFSET.finditer(data, fields.after(export) + 12, export.end):
            at = match.start()
            if struct.unpack_from("<q", data, at)[0] == at + 8:
                count, size = struct.unpack_from("<2i", data, at - 8)
                if count > 0 and 0 < size <= export.end - at - 8:
                    yield at


def _rewritten(data: bytes, package: _Package, edits: list[Edit]) -> bytes:
    """``data`` with ``edits`` made, and everything that says where something lies updated."""
    ends = [edit.end for edit in edits]
    moves = [0, *accumulate(map(_growth, edits))]

    def moved(at: int) -> int:
        return at + moves[bisect_right(ends, at)]

    out = bytearray(data)
    for at in _offsets(data, package):
        struct.pack_into("<q", out, at, moved(at) + 8)
    for start, end, _, entry in package.exports:
        _LENGTHS.pack_into(out, entry + _LENGTHS_AT, moved(end) - moved(start), moved(start))
    end = package.exports[-1].end if package.exports else 0
    struct.pack_into("<Q", out, package.end_at, moved(end))
    return b"".join(_pieces(bytes(out), edits))


def _pieces(data: bytes, edits: Iterable[Edit]) -> Iterator[bytes]:
    at = 0
    for start, end, new in edits:
        yield data[at:start]
        yield new
        at = end
    yield data[at:]
