"""Unreal Engine IoStore containers: a ``.utoc`` table and the ``.ucas`` data beside it."""

from __future__ import annotations

import struct
from pathlib import Path

from bokucho.engines.unreal_binary import AES_BLOCK, Reader, aligned, decompress, decrypt
from bokucho.engines.unreal_pak import MOUNT

_MAGIC = b"-==--==--==--==-"
_HEADER = struct.Struct("<16sB3x9IQ16sB3xIQI")
_ENCRYPTED, _SIGNED, _INDEXED = 2, 4, 8
_NONE = 0xFFFFFFFF


class _Table:
    """The fields of a ``.utoc`` that find a file, its directory still encrypted."""

    def __init__(self, data: bytes) -> None:
        if len(data) < _HEADER.size or not data.startswith(_MAGIC):
            raise ValueError("this is not an Unreal Engine container")
        (
            _, version, header, chunks, blocks, block_entry, methods, method_name,
            self.block_size, directory, _, _, _, flags, seeds, partition, unhashed,
        ) = _HEADER.unpack_from(data)
        self.encrypted = bool(flags & _ENCRYPTED)
        # Before version 3 the data is one file.
        self.partition = partition if version >= 3 and partition else 1 << 63
        reader = Reader(data, header)
        reader.take(12 * chunks)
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
        except IndexError as exc:
            raise ValueError("the container's directory is damaged") from exc
        self.removed: frozenset[str] = frozenset()

    def names(self) -> list[str]:
        return list(self._files)

    def read(self, name: str) -> bytes:
        table = self._table
        place = table.places[10 * self._files[name] :][:10]
        offset, size = int.from_bytes(place[:5], "big"), int.from_bytes(place[5:], "big")
        first = offset // table.block_size
        last = -(-(offset + size) // table.block_size)
        return b"".join(self._block(number) for number in range(first, last))[:size]

    def _block(self, number: int) -> bytes:
        table = self._table
        entry = table.blocks[table.block_entry * number :][:12]
        offset, stored = int.from_bytes(entry[:5], "little"), int.from_bytes(entry[5:8], "little")
        size, method = int.from_bytes(entry[8:11], "little"), entry[11]
        part, offset = divmod(offset, table.partition)
        suffix = f"_s{part}.ucas" if part else ".ucas"
        with self.path.with_name(self.path.stem + suffix).open("rb") as stream:
            stream.seek(offset)
            data = stream.read(aligned(stored) if table.encrypted else stored)
        if table.encrypted:
            data = decrypt(data, self.key)[:stored]
        return decompress(table.methods[method - 1], data, size) if method else data


def _files(reader: Reader) -> dict[str, int]:
    """Each file of a container's directory, with its number in the table."""
    mount = reader.string()
    folders = [struct.unpack("<4I", reader.take(16)) for _ in range(reader.u32())]
    entries = [struct.unpack("<3I", reader.take(12)) for _ in range(reader.u32())]
    strings = [reader.string() for _ in range(reader.u32())]
    files = {}
    pending = [(0, mount)] if folders else []
    while pending:
        number, path = pending.pop()
        name, child, sibling, entry = folders[number]
        if sibling != _NONE:
            pending.append((sibling, path))
        if name != _NONE:
            path = f"{path}{strings[name]}/"
        if child != _NONE:
            pending.append((child, path))
        while entry != _NONE:
            name, following, place = entries[entry]
            files[f"{path}{strings[name]}".removeprefix(MOUNT)] = place
            entry = following
    return files
