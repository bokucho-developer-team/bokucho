"""What Unreal Engine's archives share: strings, AES encryption and compression."""

from __future__ import annotations

import struct
import sys
import zlib

from bokucho.application.errors import MissingDependency

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

AES_BLOCK = 16
#: Kraken, Mermaid with Selkie, Bitknit, Leviathan, and LZNA before them.
_OODLE_DECODERS = frozenset({5, 6, 10, 11, 12})
_MISSING = (
    'Unreal Engine games need {package}. Install it with: pip install "bokucho[unreal]"'
)


class Reader:
    """Little-endian fields of ``data`` in turn; reading past its end is a ``ValueError``."""

    def __init__(self, data: bytes, at: int = 0) -> None:
        self.data = data
        self.at = at

    def take(self, size: int) -> bytes:
        end = self.at + size
        if not 0 <= self.at <= end <= len(self.data):
            raise ValueError("the data ends too early")
        piece = self.data[self.at : end]
        self.at = end
        return piece

    def _number(self, form: str) -> int:
        return struct.unpack(form, self.take(struct.calcsize(form)))[0]

    def u8(self) -> int:
        return self._number("<B")

    def i32(self) -> int:
        return self._number("<i")

    def u32(self) -> int:
        return self._number("<I")

    def u64(self) -> int:
        return self._number("<Q")

    def string(self) -> str:
        """An ``FString``: a negative length counts UTF-16 units, a positive one bytes."""
        size = self.i32()
        if size == 0:
            return ""
        wide = size < 0
        text = self.take(-2 * size if wide else size).decode("utf-16-le" if wide else "utf-8")
        if not text.endswith("\0"):
            raise ValueError("a string has no end")
        return text[:-1]


def packed_string(text: str) -> bytes:
    """``text`` as an ``FString``."""
    if not text:
        return struct.pack("<i", 0)
    if text.isascii():
        return struct.pack("<i", len(text) + 1) + text.encode("ascii") + b"\0"
    wide = (text + "\0").encode("utf-16-le")
    return struct.pack("<i", -(len(wide) // 2)) + wide


def aligned(size: int) -> int:
    """The bytes ``size`` bytes take once encrypted."""
    return -(-size // AES_BLOCK) * AES_BLOCK


def decrypt(data: bytes, key: bytes) -> bytes:
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise MissingDependency(_MISSING.format(package="cryptography")) from exc
    # Unreal Engine encrypts each block on its own.
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()  # noqa: S305
    return decryptor.update(data) + decryptor.finalize()


def opens(key: bytes, sample: bytes) -> bool:
    """Whether ``key`` decrypts ``sample``, the first block of an archive's index.

    An index starts with its mount point, which climbs out of the program's folder.
    """
    size, start = struct.unpack("<i12s", decrypt(sample[:AES_BLOCK], key))
    climbs = "../".encode("utf-8" if size > 0 else "utf-16-le")
    return 0 < abs(size) < 1 << 16 and start.startswith(climbs)


def _oodle(data: bytes, size: int) -> bytes:
    # The decoder trusts its input, so what is not Oodle data never reaches it.
    if len(data) < 2 or data[0] & 0x3F != 0x0C or data[1] & 0x7F not in _OODLE_DECODERS:
        raise ValueError("this is not Oodle data")
    try:
        import ooz
    except ImportError as exc:
        raise MissingDependency(_MISSING.format(package="pyooz")) from exc
    try:
        return ooz.decompress(data, size)
    except Exception as exc:  # noqa: BLE001 - pyooz names no error type of its own
        raise ValueError(f"Oodle data cannot be read: {exc}") from exc


def decompress(method: str, data: bytes, size: int) -> bytes:
    """``data`` as it was before ``method`` made it smaller; ``size`` is what it was."""
    name = method.casefold()
    try:
        if name in ("zlib", "gzip"):
            stream = zlib.decompressobj(zlib.MAX_WBITS | 32)
            plain = stream.decompress(data, size + 1)
            if len(plain) == size and not stream.eof:
                raise ValueError(f"{method} data is cut short")
        elif name == "zstd":
            plain = zstd.decompress(data)
        elif name == "oodle":
            plain = _oodle(data, size)
        else:
            raise ValueError(f"{method} compression is not supported")
    except (zlib.error, zstd.ZstdError) as exc:
        raise ValueError(f"{method} data cannot be read: {exc}") from exc
    if len(plain) != size:
        raise ValueError(f"{method} data is not as long as its archive says")
    return plain
