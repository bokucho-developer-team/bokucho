"""Unreal Engine ``.pak`` archives: every version read, and one written for a translation."""

from __future__ import annotations

import hashlib
import os
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from bokucho.engines.unreal_binary import (
    AES_BLOCK,
    Reader,
    aligned,
    decompress,
    decrypt,
    packed_string,
)

MOUNT = "../../../"
_MAGIC = 0x5A6F12E1
#: Compression methods of a version before 8, which numbers them.
_NUMBERED_METHODS = {1: "Zlib", 2: "Gzip", 4: "Oodle"}
_METHOD_NAME = 32
_DELETED = 2
_NO_ENTRY = -(2**31)


@dataclass(frozen=True)
class _Form:
    """How one group of versions ends its archives."""

    versions: range
    guid: bool
    index_flag: bool
    frozen: bool = False
    methods: int = 0

    @property
    def lead(self) -> int:
        return (16 if self.guid else 0) + (1 if self.index_flag else 0)

    @property
    def size(self) -> int:
        return self.lead + 44 + (1 if self.frozen else 0) + self.methods * _METHOD_NAME


#: Version 8 comes in two forms: 4.22 names four methods, 4.23 and later five.
_FORMS = (
    _Form(range(9, 10), True, True, frozen=True, methods=5),
    _Form(range(8, 13), True, True, methods=5),
    _Form(range(8, 9), True, True, methods=4),
    _Form(range(7, 8), True, True),
    _Form(range(4, 7), False, True),
    _Form(range(1, 4), False, False),
)
_LONGEST = max(form.size for form in _FORMS)


@dataclass(frozen=True)
class Footer:
    version: int
    form: _Form
    index_encrypted: bool
    index_offset: int
    index_size: int
    methods: tuple[str, ...]


@dataclass(frozen=True)
class Entry:
    """Where one file lies; ``blocks`` are its compressed pieces, counted from ``offset``."""

    offset: int
    stored: int
    size: int
    method: str
    encrypted: bool
    block_size: int
    blocks: tuple[tuple[int, int], ...]
    header: int
    deleted: bool = False


def read_footer(path: Path) -> Footer:
    """How ``path`` ends; ``ValueError`` when it is no Unreal archive."""
    with path.open("rb") as stream:
        length = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, length - _LONGEST))
        tail = stream.read()
    for form in _FORMS:
        if len(tail) < form.size:
            continue
        reader = Reader(tail, len(tail) - form.size)
        encrypted = bool(reader.take(form.lead)[-1:].strip(b"\0"))
        if reader.u32() != _MAGIC or (version := reader.u32()) not in form.versions:
            continue
        offset, size = reader.u64(), reader.u64()
        reader.take(20 + (1 if form.frozen else 0))
        names = [
            reader.take(_METHOD_NAME).rstrip(b"\0").decode("latin-1") for _ in range(form.methods)
        ]
        if offset + size > length:
            raise ValueError("the archive is cut short")
        return Footer(version, form, encrypted, offset, size, tuple(names))
    raise ValueError("this is not an Unreal Engine archive")


def index_sample(path: Path) -> bytes | None:
    """The first block of an encrypted index; None when the index is in the clear."""
    footer = read_footer(path)
    if not footer.index_encrypted:
        return None
    with path.open("rb") as stream:
        stream.seek(footer.index_offset)
        return stream.read(AES_BLOCK)


class Pak:
    """The files of one archive, by path from the game folder."""

    def __init__(self, path: Path, key: bytes | None = None) -> None:
        self.path = path
        self.key = key
        self.footer = read_footer(path)
        index = Reader(self._index_part(self.footer.index_offset, self.footer.index_size))
        self.mount = index.string()
        count = index.u32()
        #: The files the archive takes away from those under it.
        self.removed: set[str] = set()
        self._entries: dict[str, Entry | int] = {}
        if self.footer.version >= 10:
            self._read_hashed_index(index)
        else:
            for _ in range(count):
                self._add(self._name(index.string()), self._entry(index))

    def names(self) -> list[str]:
        return list(self._entries)

    def encrypted_file(self, endings: tuple[str, ...]) -> str | None:
        """The first encrypted file whose name has one of ``endings``."""
        return next(
            (
                name for name in self._entries
                if name.lower().endswith(endings) and self._found(name).encrypted
            ),
            None,
        )

    def _add(self, name: str, entry: Entry) -> None:
        if entry.deleted:
            self.removed.add(name)
        else:
            self._entries[name] = entry

    def _found(self, name: str) -> Entry:
        found = self._entries[name]
        return found if isinstance(found, Entry) else self._packed_entry(found)

    def read(self, name: str, most: int | None = None) -> bytes:
        """The file ``name``, or its first ``most`` bytes."""
        entry = self._found(name)
        if entry.encrypted and self.key is None:
            raise ValueError("the file is encrypted and no key opens it")
        size = entry.size if most is None else min(most, entry.size)
        data = self._unpacked(entry, size)
        if len(data) < size or most is None and len(data) != size:
            raise ValueError("the file is not as long as its archive says")
        return data[:size]

    def _unpacked(self, entry: Entry, most: int) -> bytes:
        """At least the first ``most`` bytes of a file, when it has them."""
        with self.path.open("rb") as stream:
            if not entry.method:
                return self._stored(stream, entry, entry.header, most)
            pieces = []
            left = entry.size
            for start, end in entry.blocks:
                if entry.size - left >= most:
                    break
                stored = self._stored(stream, entry, start, end - start)
                size = min(left, entry.block_size)
                pieces.append(decompress(entry.method, stored, size))
                left -= size
        return b"".join(pieces)

    def _stored(self, stream: BinaryIO, entry: Entry, start: int, length: int) -> bytes:
        """``length`` bytes of a file as the archive holds them, decrypted."""
        stream.seek(entry.offset + start)
        size = aligned(length) if entry.encrypted else length
        data = stream.read(size)
        if len(data) != size:
            raise ValueError("the archive is cut short")
        return decrypt(data, self.key)[:length] if entry.encrypted and self.key else data

    def _name(self, name: str) -> str:
        return f"{self.mount}{name}".replace("//", "/").removeprefix(MOUNT)

    def _index_part(self, offset: int, size: int) -> bytes:
        with self.path.open("rb") as stream:
            stream.seek(offset)
            data = stream.read(size)
        if not self.footer.index_encrypted:
            return data
        if self.key is None:
            raise ValueError("the index is encrypted and no key opens it")
        return decrypt(data, self.key)

    def _read_hashed_index(self, index: Reader) -> None:
        index.u64()  # the seed of the path hashes
        if index.u32():
            index.take(36)  # where the path hashes are
        if not index.u32():
            raise ValueError("the archive does not name its files")
        directory = Reader(self._index_part(index.u64(), index.u64()))
        index.take(20)
        self._encoded = index.take(index.u32())
        loose = [self._entry(index) for _ in range(index.u32())]
        for _ in range(directory.u32()):
            folder = directory.string().lstrip("/")
            for _ in range(directory.u32()):
                # From version 12 a file's name is UTF-8 and has no terminator.
                file = (
                    directory.take(directory.u32()).decode("utf-8")
                    if self.footer.version >= 12
                    else directory.string()
                )
                name = self._name(folder + file)
                at = directory.i32()
                if at == _NO_ENTRY:
                    self.removed.add(name)
                elif at >= 0:
                    self._entries[name] = at
                else:
                    self._add(name, loose[-at - 1])

    def _method(self, number: int) -> str:
        if number == 0:
            return ""
        names = self.footer.methods
        name = names[number - 1] if number <= len(names) else _NUMBERED_METHODS.get(number)
        if not name:
            raise ValueError(f"compression method {number} is not named")
        return name

    def _header(self, method: int, blocks: int) -> int:
        """The bytes of the entry that is repeated before a file's data."""
        version = self.footer.version
        size = 48 if self.footer.form.methods != 4 else 45
        if version == 1:
            size += 8
        if version >= 3:
            size += 5 + (4 + 16 * blocks if method else 0)
        return size

    def _entry(self, index: Reader) -> Entry:
        version = self.footer.version
        offset, stored, size = index.u64(), index.u64(), index.u64()
        method = index.u8() if self.footer.form.methods == 4 else index.u32()
        if version == 1:
            index.u64()  # when the file was packed
        index.take(20)
        blocks: list[tuple[int, int]] = []
        flags = block_size = 0
        if version >= 3:
            if method:
                blocks = [(index.u64(), index.u64()) for _ in range(index.u32())]
            flags, block_size = index.u8(), index.u32()
        # Before version 5 a block is counted from the start of the archive.
        base = offset if version < 5 else 0
        return Entry(
            offset, stored, size, self._method(method), bool(flags & 1), block_size,
            tuple((start - base, end - base) for start, end in blocks),
            self._header(method, len(blocks)), bool(flags & _DELETED),
        )

    def _packed_entry(self, at: int) -> Entry:
        reader = Reader(self._encoded, at)
        bits = reader.u32()
        method = bits >> 23 & 0x3F
        count = bits >> 6 & 0xFFFF
        encrypted = bool(bits >> 22 & 1)
        block_size = bits & 0x3F
        block_size = reader.u32() if block_size == 0x3F else block_size << 11
        offset = reader.u32() if bits >> 31 & 1 else reader.u64()
        size = reader.u32() if bits >> 30 & 1 else reader.u64()
        stored = size
        if method:
            stored = reader.u32() if bits >> 29 & 1 else reader.u64()
        start = header = self._header(method, count)
        blocks = []
        if count == 1 and not encrypted:
            blocks = [(start, start + stored)]
        else:
            for _ in range(count):
                length = reader.u32()
                blocks.append((start, start + length))
                start += aligned(length) if encrypted else length
        # One block may be shorter than the size the archive cuts files into.
        return Entry(
            offset, stored, size, self._method(method), encrypted,
            size if count == 1 else block_size, tuple(blocks), header,
        )


def packed_pak(files: Mapping[str, bytes], like: Footer) -> bytes:
    """An archive of ``files``, by path from the game folder, for the game ``like`` is from.

    An engine reads every version up to its own, and version 8 is the last with a plain index.
    """
    if like.version < 3:
        raise ValueError(f"archives of version {like.version} cannot be written")
    form, version = like.form, like.version
    if version > 8:
        form, version = next(form for form in _FORMS if form.methods == 5 and not form.frozen), 8
    number = "<B" if form.methods == 4 else "<I"

    def entry(offset: int, data: bytes) -> bytes:
        return (
            struct.pack("<QQQ", offset, len(data), len(data))
            + struct.pack(number, 0)
            + hashlib.sha1(data, usedforsecurity=False).digest()
            + struct.pack("<BI", 0, 0)
        )

    body = bytearray()
    index = packed_string(MOUNT) + struct.pack("<I", len(files))
    for name, data in sorted(files.items()):
        index += packed_string(name) + entry(len(body), data)
        # The copy before the data does not know where it is.
        body += entry(0, data) + data
    lead = bytes(form.lead)
    footer = struct.pack("<IIQQ", _MAGIC, version, len(body), len(index))
    digest = hashlib.sha1(index, usedforsecurity=False).digest()
    return bytes(body) + index + lead + footer + digest + bytes(form.methods * _METHOD_NAME)
