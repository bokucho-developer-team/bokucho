"""Unreal Engine ``.locres`` files: one language's text by namespace and key."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field

from bokucho.engines.unreal_binary import Reader, packed_string

_MAGIC = bytes.fromhex("0E147475674A03FC4A15909DC3377F1B")
LEGACY, COMPACT, HASHED = 0, 1, 2
_NEWEST = 3


@dataclass
class Text:
    namespace: str
    key: str
    #: The game shows an entry only for text whose source has this hash.
    source_hash: int
    text: str
    namespace_hash: int = 0
    key_hash: int = 0


@dataclass
class Locres:
    version: int = COMPACT
    texts: list[Text] = field(default_factory=list)


def source_hash(source: str) -> int:
    """The hash the engine compares a text's source by: CRC-32 of its UTF-16 units, each
    widened to 32 bits."""
    wide = source.encode("utf-16-le", "surrogatepass")
    return zlib.crc32(b"".join(wide[at : at + 2] + b"\0\0" for at in range(0, len(wide), 2)))


def read_locres(data: bytes) -> Locres:
    """Parse ``data``; ``ValueError`` when it is damaged or newer than this reader."""
    reader = Reader(data)
    version = LEGACY
    if data.startswith(_MAGIC):
        reader.take(len(_MAGIC))
        version = reader.u8()
        if version > _NEWEST:
            raise ValueError(f"locres version {version} is not supported")
    strings: list[str] = []
    if version >= COMPACT:
        table = Reader(data, reader.u64())
        for _ in range(table.u32()):
            strings.append(table.string())
            if version >= HASHED:
                table.i32()  # how many entries share the string
    if version >= HASHED:
        reader.u32()  # how many entries follow
    locres = Locres(version)
    for _ in range(reader.u32()):
        namespace_hash = reader.u32() if version >= HASHED else 0
        namespace = reader.string()
        for _ in range(reader.u32()):
            key_hash = reader.u32() if version >= HASHED else 0
            key, digest = reader.string(), reader.u32()
            if version == LEGACY:
                text = reader.string()
            elif (number := reader.u32()) < len(strings):
                text = strings[number]
            else:
                raise ValueError("an entry names no string")
            locres.texts.append(Text(namespace, key, digest, text, namespace_hash, key_hash))
    return locres


def packed_locres(locres: Locres) -> bytes:
    """``locres`` as the engine reads it, in its own version."""
    version = locres.version
    namespaces: dict[tuple[int, str], list[Text]] = {}
    for text in locres.texts:
        namespaces.setdefault((text.namespace_hash, text.namespace), []).append(text)
    strings: dict[str, int] = {}
    uses: list[int] = []
    body = bytearray(struct.pack("<I", len(namespaces)))
    for (digest, namespace), texts in namespaces.items():
        if version >= HASHED:
            body += struct.pack("<I", digest)
        body += packed_string(namespace) + struct.pack("<I", len(texts))
        for text in texts:
            if version >= HASHED:
                body += struct.pack("<I", text.key_hash)
            body += packed_string(text.key) + struct.pack("<I", text.source_hash)
            if version == LEGACY:
                body += packed_string(text.text)
                continue
            number = strings.setdefault(text.text, len(strings))
            if number == len(uses):
                uses.append(0)
            uses[number] += 1
            body += struct.pack("<I", number)
    if version == LEGACY:
        return bytes(body)
    if version >= HASHED:
        body[:0] = struct.pack("<I", len(locres.texts))
    table = bytearray(struct.pack("<I", len(strings)))
    for text, count in zip(strings, uses, strict=True):
        table += packed_string(text)
        if version >= HASHED:
            table += struct.pack("<i", count)
    head = _MAGIC + bytes([version])
    return head + struct.pack("<Q", len(head) + 8 + len(body)) + bytes(body) + bytes(table)
