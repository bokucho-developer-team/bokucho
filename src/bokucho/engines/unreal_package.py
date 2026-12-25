"""Packages as Unreal Engine 5.4 to 5.6 keep them in containers: one header, then the data
of each object the package holds."""

from __future__ import annotations

import struct
from collections.abc import Iterable
from typing import NamedTuple

from bokucho.engines.unreal_binary import Reader

_SUMMARY = struct.Struct("<4xI24xii")
_EXPORT = struct.Struct("<QQ16xQ32x")
#: The top two bits of an object's index say that it is a class of the program.
_IN_PROGRAM = 1
_NUMBER = 0x3FFFFFFF
_NO_OBJECT = 0xFFFFFFFFFFFFFFFF


class Export(NamedTuple):
    """One object of a package: where its data lies, and the index of its class."""

    start: int
    end: int
    class_index: int
    #: Where the header describes it.
    entry: int

    @property
    def native(self) -> bool:
        """Whether its class is the program's and not a Blueprint's."""
        return self.class_index >> 62 == _IN_PROGRAM


class Edit(NamedTuple):
    start: int
    end: int
    data: bytes


def exports(data: bytes) -> list[Export]:
    """The objects of a package in the order of their data; a ``ValueError`` when the package
    is laid out in a way that is not known."""
    if len(data) < _SUMMARY.size:
        raise ValueError("this is not a package")
    header, first, last = _SUMMARY.unpack_from(data)
    if not _SUMMARY.size <= first <= last <= header <= len(data) or (last - first) % _EXPORT.size:
        raise ValueError("the package's header is not known")
    found = []
    for entry in range(first, last, _EXPORT.size):
        offset, size, class_index = _EXPORT.unpack_from(data, entry)
        found.append(Export(header + offset, header + offset + size, class_index, entry))
    found.sort()
    at = header
    for export in found:
        if export.start != at:
            raise ValueError("the package's objects do not follow each other")
        at = export.end
    if at > len(data):
        raise ValueError("the package is cut short")
    return found


def rewritten(data: bytes, edits: Iterable[Edit]) -> bytes:
    """``data`` with each edit made inside the object that holds it, and the header told how
    long the objects are now."""
    waiting = sorted(edits, reverse=True)
    out = bytearray(data)
    objects = exports(data)
    header = objects[0].start if objects else len(data)
    body = [data[:header]]
    at = moved = header
    for export in objects:
        size = export.end - export.start
        while waiting and waiting[-1].end <= export.end:
            edit = waiting.pop()
            if edit.start < at:
                raise ValueError("two edits of a package overlap")
            body += [data[at : edit.start], edit.data]
            at = edit.end
            size += len(edit.data) - (edit.end - edit.start)
        body.append(data[at : export.end])
        at = export.end
        struct.pack_into("<QQ", out, export.entry, moved - header, size)
        moved += size
    if waiting:
        raise ValueError("an edit lies outside the package's objects")
    body[0] = bytes(out[:header])
    return b"".join(body) + data[at:]


def program_classes(data: bytes) -> dict[int, str]:
    """The path of each object of the program, such as ``/Script/Engine.DataTable``, by the
    index packages name it with; ``data`` is the global container's script objects."""
    reader = Reader(data)
    count = reader.u32()
    reader.take(12 + 8 * count)
    heads = reader.take(2 * count)
    names = []
    for at in range(0, len(heads), 2):
        head = int.from_bytes(heads[at : at + 2], "big")
        if wide := head >> 15:
            reader.take(reader.at & 1)
        name = reader.take((head & 0x7FFF) << wide)
        names.append(name.decode("utf-16-le" if wide else "latin-1"))
    objects = {}
    for _ in range(reader.u32()):
        name, number, index, outer, _ = struct.unpack("<IIQQQ", reader.take(32))
        text = names[name & _NUMBER] + (f"_{number - 1}" if number else "")
        objects[index] = (text, outer)

    def path(index: int) -> str:
        text, outer = objects[index]
        return text if outer == _NO_OBJECT else f"{path(outer)}.{text}"

    return {index: path(index) for index in objects}
