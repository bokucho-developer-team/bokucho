"""Unreal Engine archives and programs laid out as the engine's own tools write them."""

from __future__ import annotations

import hashlib
import struct
import zlib
from collections.abc import Mapping
from pathlib import Path

from bokucho.engines.unreal_binary import packed_string

KEY = bytes.fromhex("94d25b11a73ce8601fb47902cd568a33f10e6bd725984cba7307ee518d3ac619")
_BLOCK = 0x10000
_NONE = 0xFFFFFFFF


def encrypted(data: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(data + bytes(-len(data) % 16)) + encryptor.finalize()


def hashed_pak(
    files: Mapping[str, bytes], key: bytes | None = None, *, index_encrypted: bool = True
) -> bytes:
    """A version 11 archive, as 4.26 and later write it: zlib in blocks, a directory index.

    ``key`` encrypts the files, and the index unless ``index_encrypted`` is false.
    """
    sealed = key is not None and index_encrypted

    def seal(data: bytes) -> bytes:
        return encrypted(data, key) if sealed else data

    body = b""
    encoded = b""
    folders: dict[str, dict[str, int]] = {}
    for name, data in files.items():
        blocks = [zlib.compress(data[at : at + _BLOCK]) for at in range(0, len(data), _BLOCK)]
        stored = sum(-(-len(block) // 16) * 16 if key else len(block) for block in blocks)
        folder, _, file = name.rpartition("/")
        folders.setdefault(f"{folder}/", {})[file] = len(encoded)
        bits = (
            (_BLOCK >> 11) | len(blocks) << 6 | bool(key) << 22 | 1 << 23 | 7 << 29
        )
        encoded += struct.pack("<4I", bits, len(body), len(data), stored)
        if len(blocks) > 1 or key:
            encoded += b"".join(struct.pack("<I", len(block)) for block in blocks)
        header = struct.pack("<QQQI", 0, stored, len(data), 1) + bytes(20)
        header += struct.pack("<I", len(blocks)) + bytes(16 * len(blocks))
        header += struct.pack("<BI", bool(key), _BLOCK)
        body += header + b"".join(encrypted(block, key) if key else block for block in blocks)
    directory = struct.pack("<I", len(folders))
    for folder, names in folders.items():
        directory += packed_string(folder) + struct.pack("<I", len(names))
        for file, at in names.items():
            directory += packed_string(file) + struct.pack("<i", at)
    directory = seal(directory)
    index = packed_string("../../../") + struct.pack("<IQII", len(files), 0, 0, 1)
    index += struct.pack("<QQ", len(body), len(directory)) + bytes(20)
    index = seal(index + struct.pack("<I", len(encoded)) + encoded + struct.pack("<I", 0))
    footer = bytes(16) + bytes([sealed]) + struct.pack("<II", 0x5A6F12E1, 11)
    footer += struct.pack("<QQ", len(body) + len(directory), len(index))
    footer += hashlib.sha1(index).digest() + b"Zlib".ljust(32, b"\0") + bytes(4 * 32)
    return body + directory + index + footer


def container(files: Mapping[str, bytes], key: bytes | None = None) -> tuple[bytes, bytes]:
    """A ``.utoc`` of version 5 and its ``.ucas``, one zlib block for each file."""
    data = places = blocks = b""
    for number, content in enumerate(files.values()):
        assert len(content) <= _BLOCK
        block = zlib.compress(content)
        places += (number * _BLOCK).to_bytes(5, "big") + len(content).to_bytes(5, "big")
        blocks += len(data).to_bytes(5, "little") + len(block).to_bytes(3, "little")
        blocks += len(content).to_bytes(3, "little") + b"\1"
        data += encrypted(block, key) if key else block
    # Every file lies in one folder of its full path, and names follow the folders'.
    names = [part for name in files for part in name.rsplit("/", 1)]
    folders = [(_NONE, 1, _NONE, _NONE)]
    for at in range(len(files)):
        following = at + 2 if at + 1 < len(files) else _NONE
        folders.append((2 * at, _NONE, following, at))
    directory = packed_string("../../../") + struct.pack("<I", len(folders))
    directory += b"".join(struct.pack("<4I", *folder) for folder in folders)
    directory += struct.pack("<I", len(files))
    directory += b"".join(struct.pack("<3I", 2 * n + 1, _NONE, n) for n in range(len(files)))
    directory += struct.pack("<I", len(names)) + b"".join(packed_string(name) for name in names)
    if key:
        directory = encrypted(directory, key)
    header = struct.pack(
        "<16sB3x9IQ16sB3xIQI", b"-==--==--==--==-", 5, 144, len(files), len(files), 12, 1, 32,
        _BLOCK, len(directory), 1, 1, bytes(16), 1 | (2 if key else 0) | 8, 0, 1 << 40, 0,
    ).ljust(144, b"\0")
    method = b"Zlib".ljust(32, b"\0")
    toc = header + bytes(12 * len(files)) + places + blocks + method + directory
    return toc + bytes(33 * len(files)), data


def program(key: bytes) -> bytes:
    """Code that stores ``key`` as MSVC 14.44 compiles the engine's key registration: eight
    stores to the stack, a load of the first half between them."""
    words = [key[at : at + 4] for at in range(0, 32, 4)]
    code = [b"\xc7\x45" + bytes([0xD0 + 4 * at]) + word for at, word in enumerate(words)]
    code.insert(4, b"\x0f\x10\x45\xd0")
    decoy = b"".join(b"\xc7\x41" + bytes([4 * at]) + b"\1\0\0\0" for at in range(8))
    return b"MZ" + bytes(62) + decoy + b"\xc3" + b"".join(code) + b"\x0f\x11\x01\xc3"


def text_field(namespace: str, key: str, source: str) -> bytes:
    """A localizable text as a cooked asset holds it."""
    return bytes(5) + b"".join(packed_string(part) for part in (namespace, key, source))


def write_game(
    root: Path, archives: Mapping[str, bytes], key: bytes | None = None
) -> Path:
    """A game folder with ``archives`` in ``Content/Paks`` and ``key`` in its program."""
    paks = root / "MyGame" / "Content" / "Paks"
    paks.mkdir(parents=True)
    for name, data in archives.items():
        (paks / name).write_bytes(data)
    binaries = root / "MyGame" / "Binaries" / "Win64"
    binaries.mkdir(parents=True)
    (binaries / "MyGame-Win64-Shipping.exe").write_bytes(program(key) if key else b"MZ")
    return root
