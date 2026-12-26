"""Unreal Engine archives and programs laid out as the engine's own tools write them."""

from __future__ import annotations

import hashlib
import struct
import zlib
from collections.abc import Mapping, Sequence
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


def identity(name: str) -> bytes:
    """The identity of the package that the file ``name`` holds."""
    return hashlib.sha256(name.encode()).digest()[:8]


def container(
    files: Mapping[str, bytes],
    key: bytes | None = None,
    *,
    unnamed: Mapping[int, bytes] | None = None,
) -> tuple[bytes, bytes]:
    """A ``.utoc`` of version 5 and its ``.ucas``, one zlib block for each file; ``unnamed``
    are chunks its directory does not name, by their kind."""
    unnamed = unnamed or {}
    data = places = blocks = b""
    for number, content in enumerate((*files.values(), *unnamed.values())):
        assert len(content) <= _BLOCK
        block = zlib.compress(content)
        places += (number * _BLOCK).to_bytes(5, "big") + len(content).to_bytes(5, "big")
        blocks += len(data).to_bytes(5, "little") + len(block).to_bytes(3, "little")
        blocks += len(content).to_bytes(3, "little") + b"\1"
        data += encrypted(block, key) if key else block
    # Every file lies in one folder of its full path, and names follow the folders'.
    names = [part for name in files for part in name.rsplit("/", 1)]
    folders = [(_NONE, 1 if files else _NONE, _NONE, _NONE)]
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
    count = len(files) + len(unnamed)
    header = struct.pack(
        "<16sB3x9IQ16sB3xIQI", b"-==--==--==--==-", 5, 144, count, count, 12, 1, 32,
        _BLOCK, len(directory), 1, 1, bytes(16), 1 | (2 if key else 0) | 8, 0, 1 << 40, 0,
    ).ljust(144, b"\0")
    method = b"Zlib".ljust(32, b"\0")
    ids = b"".join(identity(name) + b"\0\0\0\1" for name in files)
    ids += b"".join(bytes(11) + bytes([kind]) for kind in unnamed)
    return header + ids + places + blocks + method + directory + bytes(33 * count), data


#: The indices of classes in a program: a data table's, a texture's, a function's.
TABLE, TEXTURE, FUNCTION = (number | 1 << 62 for number in (1, 2, 3))
#: The class of an object that a Blueprint made.
BLUEPRINT = 2 << 62


def program_objects() -> bytes:
    """The objects of a program, as the global container lists them."""
    names = ("/Script/Engine", "DataTable", "Texture2D", "/Script/CoreUObject", "Function")
    listed = struct.pack("<IIQ", len(names), sum(map(len, names)), 0) + bytes(8 * len(names))
    listed += b"".join(len(name).to_bytes(2, "big") for name in names)
    listed += "".join(names).encode()
    engine, core = 8 | 1 << 62, 9 | 1 << 62
    objects = [
        (0, engine, 2**64 - 1), (1, TABLE, engine), (2, TEXTURE, engine),
        (3, core, 2**64 - 1), (4, FUNCTION, core),
    ]
    listed += struct.pack("<I", len(objects))
    return listed + b"".join(struct.pack("<IIQQQ", n, 0, at, to, 0) for n, at, to in objects)


def package(objects: Sequence[tuple[int, bytes]]) -> bytes:
    """A package of ``objects``, each a class and its data."""
    first, at = 52, 0
    header = first + 72 * len(objects)
    entries = b""
    for class_index, data in objects:
        entries += struct.pack("<QQ16xQ32x", at, len(data), class_index)
        at += len(data)
    summary = struct.pack("<IIQIIiiii12x", 0, header, 0, 0, 0, first, first, first, header)
    return summary + entries + b"".join(data for _, data in objects) + bytes.fromhex("C1832A9E")


#: Where a cooked object holds the place of the data after it.
DATA_AFTER = b"\xff@place@"


class Cooked:
    """A package as Unreal Engine 4 cooks it for a ``.pak``."""

    def __init__(self) -> None:
        self._names = ["None"]
        self._imports: list[tuple[int, str]] = []
        self._objects: list[tuple[int, bytes]] = []

    def name(self, text: str) -> bytes:
        if text not in self._names:
            self._names.append(text)
        return struct.pack("<2i", self._names.index(text), 0)

    def field(self, name: str, kind: str, value: bytes, *types: str) -> bytes:
        """A field with its type and length; ``types`` are those it names beside its own."""
        extra = b"".join(map(self.name, types)) + bytes(
            {"StructProperty": 16, "BoolProperty": 1}.get(kind, 0)
        )
        head = self.name(name) + self.name(kind) + struct.pack("<2i", len(value), 0)
        return head + extra + b"\0" + value

    def structs(self, name: str, *values: bytes) -> bytes:
        """An array of structures, each its fields."""
        inner = self.field(name, "StructProperty", b"".join(values), "Line")
        return self.field(
            name, "ArrayProperty", struct.pack("<I", len(values)) + inner, "StructProperty"
        )

    def add(self, class_path: str, data: bytes) -> None:
        """An object of a class of the program, or of a Blueprint when there is no path."""
        index = 0
        if class_path:
            module, _, name = class_path.partition(".")
            self.name(module)
            self.name(name)
            self._imports += [(0, module), (-len(self._imports) - 1, name)]
            index = -len(self._imports)
        self._objects.append((index, data))

    def files(self) -> tuple[bytes, bytes]:
        """The ``.uasset`` and the ``.uexp``."""
        names = b"".join(packed_string(name) + bytes(4) for name in self._names)
        imports = b"".join(
            bytes(16) + struct.pack("<i", outer) + self.name(name) for outer, name in self._imports
        )
        front = 193
        imports_at = front + len(names)
        exports_at = imports_at + len(imports)
        depends_at = exports_at + 104 * len(self._objects)
        start = depends_at + 4 * len(self._objects)
        exports = data = b""
        for class_index, held in self._objects:
            at = start + len(data)
            if DATA_AFTER in held:
                place = at + held.index(DATA_AFTER) + len(DATA_AFTER)
                held = held.replace(DATA_AFTER, struct.pack("<q", place))
            exports += struct.pack("<i24x2q60x", class_index, len(held), at)
            data += held
        header = struct.pack("<Ii16xI", 0x9E2A83C1, -7, start) + packed_string("None")
        header += struct.pack(
            "<I13i16x", 0x80000000, len(self._names), front, 0, 0, len(self._objects), exports_at,
            len(self._imports), imports_at, depends_at, 0, 0, 0, 0,
        )
        header += struct.pack("<3I", 1, len(self._objects), len(self._names))
        header += (bytes(10) + packed_string("")) * 2 + bytes(20)
        header += struct.pack("<Q", start + len(data)) + bytes(16)
        assert len(header) == front
        tables = names + imports + exports + bytes(4 * len(self._objects))
        return header + tables, data + bytes.fromhex("C1832A9E")


def package_list(needs: Mapping[str, Sequence[bytes]]) -> bytes:
    """A container's list of the packages in the files ``needs`` names, and what each needs."""
    entries, rest = b"", b""
    for at, packages in enumerate(needs.values()):
        place = 16 * (len(needs) - at) + len(rest) if packages else 0
        entries += struct.pack("<4I", len(packages), place, 0, 0)
        rest += b"".join(packages)
    names = b"".join(identity(name) for name in needs)
    listed = struct.pack("<IIQI", 0x496F436E, 4, 1, len(needs)) + names
    return listed + struct.pack("<I", len(entries + rest)) + entries + rest + bytes(24)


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


def marked_field(text: str) -> bytes:
    """A text marked as the same in every language, as a cooked asset holds it."""
    return struct.pack("<IbI", 2, -1, 1) + packed_string(text)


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
