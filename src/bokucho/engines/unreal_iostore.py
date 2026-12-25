"""Unreal Engine IoStore containers: a ``.utoc`` table and the ``.ucas`` data beside it."""

from __future__ import annotations

import struct
from collections.abc import Sequence
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

from bokucho.engines.unreal_binary import AES_BLOCK, Reader, aligned, decompress, decrypt
from bokucho.engines.unreal_pak import MOUNT

_MAGIC = b"-==--==--==--==-"
_HEADER = struct.Struct("<16sB3x9IQ16sB3xIQI")
_ENCRYPTED, _SIGNED, _INDEXED = 2, 4, 8
_NONE = 0xFFFFFFFF
#: The identity of a container that holds no packages.
NO_CONTAINER = 0xFFFFFFFFFFFFFFFF
#: The partition size of data that is one file.
_WHOLE = 0xFFFFFFFFFFFFFFFF
_BLOCK = 1 << 16
#: The newest container that can be written, and the first whose files have 20-byte hashes.
_NEWEST = _SHORT_HASHES = 8
#: The kinds of chunk that hold a package, the program's objects and the list of packages.
PACKAGE, PROGRAM_OBJECTS, PACKAGE_LIST = 1, 5, 6
_LIST_MAGIC = 0x496F436E
#: The package lists of UE 5.4 to 5.6. Those before them also count a package's objects.
_LISTS = range(3, 6)
_ENTRY = struct.Struct("<4I")
_SHADER_HASH = 20


class Package(NamedTuple):
    """One package, and what a container's list says about it."""

    identity: bytes
    data: bytes
    #: The identities of the packages it needs, then the hashes of its shaders.
    needs: tuple[bytes, bytes]


class _List:
    """A container's list of its packages."""

    def __init__(self, data: bytes) -> None:
        reader = Reader(data)
        if reader.u32() != _LIST_MAGIC or (version := reader.u32()) not in _LISTS:
            raise ValueError("the container's list of packages is not of a known version")
        self.version = version
        reader.take(8)
        count = reader.u32()
        identities = reader.take(8 * count)
        self._places = {identities[8 * at : 8 * at + 8]: at for at in range(count)}
        self._entries = reader.take(reader.u32())

    def needs(self, identity: bytes) -> tuple[bytes, bytes]:
        at = _ENTRY.size * self._places[identity]
        packages, packages_at, shaders, shaders_at = _ENTRY.unpack_from(self._entries, at)
        # Each place is counted from the two numbers that give it.
        return (
            Reader(self._entries, at + packages_at if packages else 0).take(8 * packages),
            Reader(self._entries, at + 8 + shaders_at if shaders else 0).take(
                _SHADER_HASH * shaders
            ),
        )


def _packed_list(version: int, identity: bytes, packages: Sequence[Package]) -> bytes:
    entries, rest = b"", b""
    end = _ENTRY.size * len(packages)
    for at, package in enumerate(packages):
        numbers = []
        for part, size in zip(package.needs, (8, _SHADER_HASH), strict=True):
            place = end + len(rest) - _ENTRY.size * at - 4 * len(numbers)
            numbers += [len(part) // size, place if part else 0]
            rest += part + bytes(-len(part) % 8)
        entries += _ENTRY.pack(*numbers)
    out = struct.pack("<II", _LIST_MAGIC, version) + identity + struct.pack("<I", len(packages))
    out += b"".join(package.identity for package in packages)
    # No optional packages, cultures or redirects follow.
    out += struct.pack("<I", len(entries + rest)) + entries + rest + bytes(20)
    if version >= 5:
        out += struct.pack("<QQ", len(out) + 16, 4)
    return out + (bytes(4) if version >= 4 else b"")


class _Table:
    """The fields of a ``.utoc`` that find a file, its directory still encrypted."""

    def __init__(self, data: bytes) -> None:
        if len(data) < _HEADER.size or not data.startswith(_MAGIC):
            raise ValueError("this is not an Unreal Engine container")
        (
            _, version, header, chunks, blocks, block_entry, methods, method_name,
            self.block_size, directory, _, _, _, flags, seeds, partition, unhashed,
        ) = _HEADER.unpack_from(data)
        if not self.block_size:
            raise ValueError("the container's blocks have no size")
        self.version = version
        self.encrypted = bool(flags & _ENCRYPTED)
        # Before version 3 the data is one file.
        self.partition = partition if version >= 3 and partition else 1 << 63
        reader = Reader(data, header)
        self.ids = reader.take(12 * chunks)
        self.places = reader.take(10 * chunks)
        reader.take(4 * ((seeds if version >= 4 else 0) + (unhashed if version >= 5 else 0)))
        self.blocks = reader.take(block_entry * blocks)
        self.block_entry = block_entry
        self.methods = [
            reader.take(method_name).rstrip(b"\0").decode("latin-1") for _ in range(methods)
        ]
        if flags & _SIGNED:
            signature = reader.u32()
            reader.take(2 * signature + 20 * blocks)
        self.directory = reader.take(directory) if flags & _INDEXED else b""


def empty_container(like: Path) -> bytes:
    """The ``.utoc`` of a container without files, of the same version as ``like``."""
    with like.open("rb") as stream:
        data = stream.read(_HEADER.size)
    if len(data) < _HEADER.size or not data.startswith(_MAGIC):
        raise ValueError("this is not an Unreal Engine container")
    _, version, header, _, _, block_entry, _, method_name, block_size, *_ = _HEADER.unpack(data)
    return _HEADER.pack(
        _MAGIC, version, header, 0, 0, block_entry, 0, method_name, block_size,
        0, 1, NO_CONTAINER, bytes(16), 0, 0, _WHOLE, 0,
    ).ljust(header, b"\0")


def packed_container(
    like: Path, version: int, identity: bytes, packages: Sequence[Package]
) -> tuple[bytes, bytes]:
    """The ``.utoc`` and ``.ucas`` of a container of ``packages``, for the game the container
    ``like`` is from; ``version`` is that of its package lists."""
    empty = _HEADER.unpack_from(empty_container(like))
    header, form = empty[2], empty[1]
    if form > _NEWEST:
        raise ValueError(f"containers of version {form} cannot be written")
    chunks = [(package.identity + bytes([0, 0, 0, PACKAGE]), package.data) for package in packages]
    listed = _packed_list(version, identity, packages)
    chunks.append((identity + bytes([0, 0, 0, PACKAGE_LIST]), listed))
    data, places, blocks = bytearray(), b"", b""
    for _, content in chunks:
        # A file starts a block of its own.
        places += (len(blocks) // 12 * _BLOCK).to_bytes(5, "big") + len(content).to_bytes(5, "big")
        for at in range(0, len(content), _BLOCK):
            size = min(_BLOCK, len(content) - at).to_bytes(3, "little")
            blocks += (len(data) + at).to_bytes(5, "little") + size + size + b"\0"
        data += content + bytes(-len(content) % AES_BLOCK)
    toc = _HEADER.pack(
        _MAGIC, form, header, len(chunks), len(blocks) // 12, 12, 0, empty[7], _BLOCK,
        0, 1, int.from_bytes(identity, "little"), bytes(16), 0, 0, _WHOLE, 0,
    ).ljust(header, b"\0")
    # The engine checks no file against its hash, so all are left out.
    hashes = bytes((24 if form >= _SHORT_HASHES else 33) * len(chunks))
    return toc + b"".join(name for name, _ in chunks) + places + blocks + hashes, bytes(data)


def index_sample(path: Path) -> bytes | None:
    """The first block of an encrypted directory; None when it is in the clear or absent."""
    table = _Table(path.read_bytes())
    return table.directory[:AES_BLOCK] if table.encrypted and table.directory else None


class Container:
    """The files of one container, by path from the game folder."""

    def __init__(self, path: Path, key: bytes | None = None) -> None:
        self.path = path
        self.key = key
        self._table = table = _Table(path.read_bytes())
        if table.encrypted and key is None:
            raise ValueError("the container is encrypted and no key opens it")
        directory = table.directory
        if table.encrypted and directory:
            directory = decrypt(directory, key)
        try:
            self._files = _files(Reader(directory)) if directory else {}
        except LookupError as exc:
            raise ValueError("the container's directory is damaged") from exc
        self.removed: frozenset[str] = frozenset()

    def names(self) -> list[str]:
        return list(self._files)

    def read(self, name: str) -> bytes:
        return self._chunk(self._files[name])

    @cached_property
    def _list(self) -> _List:
        return _List(self.only(PACKAGE_LIST))

    @property
    def list_version(self) -> int:
        """The version of the list of packages; a ``ValueError`` when a container like this
        one cannot be written."""
        if self._table.version > _NEWEST:
            raise ValueError(f"containers of version {self._table.version} cannot be written")
        return self._list.version

    def package(self, name: str, data: bytes) -> Package:
        """The package that the file ``name`` holds, with ``data`` for its own."""
        identity = Reader(self._table.ids, 12 * self._files[name]).take(8)
        return Package(identity, data, self._list.needs(identity))

    def packages(self) -> list[Package]:
        """Every package in the container, those its directory does not name included."""
        ids = self._table.ids
        return [
            Package(ids[at : at + 8], self._chunk(at // 12), self._list.needs(ids[at : at + 8]))
            for at in range(0, len(ids), 12)
            if ids[at + 11] == PACKAGE
        ]

    def only(self, kind: int) -> bytes:
        """The one chunk of ``kind`` in the container."""
        kinds = self._table.ids[11::12]
        if kind not in kinds:
            raise ValueError(f"the container has no chunk of kind {kind}")
        return self._chunk(kinds.index(kind))

    def _chunk(self, number: int) -> bytes:
        table = self._table
        place = Reader(table.places, 10 * number).take(10)
        offset, size = int.from_bytes(place[:5], "big"), int.from_bytes(place[5:], "big")
        first, skipped = divmod(offset, table.block_size)
        last = -(-(offset + size) // table.block_size)
        blocks = b"".join(self._block(number) for number in range(first, last))
        return Reader(blocks, skipped).take(size)

    def _block(self, number: int) -> bytes:
        table = self._table
        entry = Reader(table.blocks, table.block_entry * number).take(12)
        offset, stored = int.from_bytes(entry[:5], "little"), int.from_bytes(entry[5:8], "little")
        size, method = int.from_bytes(entry[8:11], "little"), entry[11]
        if method > len(table.methods):
            raise ValueError(f"compression method {method} is not named")
        part, offset = divmod(offset, table.partition)
        suffix = f"_s{part}.ucas" if part else ".ucas"
        with self.path.with_name(self.path.stem + suffix).open("rb") as stream:
            stream.seek(offset)
            data = stream.read(aligned(stored) if table.encrypted else stored)
        if table.encrypted:
            data = decrypt(data, self.key)[:stored]
        if len(data) < stored:
            raise ValueError("the container's data is cut short")
        return decompress(table.methods[method - 1], data, size) if method else data


def _files(reader: Reader) -> dict[str, int]:
    """Each file of a container's directory, with its number in the table; a ``LookupError``
    when a link leads nowhere, or back to where one led before."""
    mount = reader.string()
    folders = {at: struct.unpack("<4I", reader.take(16)) for at in range(reader.u32())}
    entries = {at: struct.unpack("<3I", reader.take(12)) for at in range(reader.u32())}
    strings = [reader.string() for _ in range(reader.u32())]
    files = {}
    pending = [(0, mount)] if folders else []
    while pending:
        number, path = pending.pop()
        name, child, sibling, entry = folders.pop(number)
        if sibling != _NONE:
            pending.append((sibling, path))
        if name != _NONE:
            path = f"{path}{strings[name]}/"
        if child != _NONE:
            pending.append((child, path))
        while entry != _NONE:
            name, following, place = entries.pop(entry)
            files[f"{path}{strings[name]}".removeprefix(MOUNT)] = place
            entry = following
    return files
