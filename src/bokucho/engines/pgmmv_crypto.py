"""Pixel Game Maker MV resource encryption: Twofish in CBC mode behind an ``enc`` header."""

from __future__ import annotations

import base64
import json
import struct
import sys
from array import array

try:
    import numpy as _np
except ImportError:  # pragma: no cover - a CLI install may lack numpy
    _np = None

MAGIC = b"enc"
IV = bytes.fromhex("A047E93D230A4C62A744B1A4EE857FBA")
_M = 0xFFFFFFFF
_BLOCK = 16
#: A key this short is never scheduled: the engine only rotates bytes and words.
_WEAK_KEY = 8

_Q_TABLES = (
    (
        (8, 1, 7, 13, 6, 15, 3, 2, 0, 11, 5, 9, 14, 12, 10, 4),
        (14, 12, 11, 8, 1, 2, 3, 5, 15, 4, 10, 6, 7, 0, 9, 13),
        (11, 10, 5, 14, 6, 13, 9, 0, 12, 8, 15, 3, 2, 4, 7, 1),
        (13, 7, 15, 4, 1, 2, 6, 14, 9, 11, 3, 0, 8, 5, 12, 10),
    ),
    (
        (2, 8, 11, 13, 15, 7, 6, 14, 3, 1, 9, 4, 0, 10, 12, 5),
        (1, 14, 2, 11, 4, 12, 3, 7, 6, 13, 10, 5, 15, 9, 0, 8),
        (4, 12, 7, 5, 1, 6, 9, 10, 0, 14, 13, 8, 2, 11, 3, 15),
        (11, 9, 5, 1, 12, 3, 13, 14, 6, 4, 7, 15, 2, 0, 8, 10),
    ),
)
_MDS = (
    (0x01, 0xEF, 0x5B, 0x5B),
    (0x5B, 0xEF, 0xEF, 0x01),
    (0xEF, 0x5B, 0x01, 0xEF),
    (0xEF, 0x01, 0xEF, 0x5B),
)
_RS = (
    (0x01, 0xA4, 0x55, 0x87, 0x5A, 0x58, 0xDB, 0x9E),
    (0xA4, 0x56, 0x82, 0xF3, 0x1E, 0xC6, 0x68, 0xE5),
    (0x02, 0xA1, 0xFC, 0xC1, 0x47, 0xAE, 0x3D, 0x19),
    (0xA4, 0x55, 0x87, 0x5A, 0x58, 0xDB, 0x9E, 0x03),
)


def _ror4(x: int) -> int:
    return ((x >> 1) | (x << 3)) & 0xF


def _permutation(tables: tuple[tuple[int, ...], ...]) -> bytes:
    out = bytearray(256)
    for x in range(256):
        a, b = x >> 4, x & 0xF
        a, b = tables[0][a ^ b], tables[1][a ^ _ror4(b) ^ (8 * a & 0xF)]
        a, b = tables[2][a ^ b], tables[3][a ^ _ror4(b) ^ (8 * a & 0xF)]
        out[x] = b << 4 | a
    return bytes(out)


def _gf_mul(a: int, b: int, poly: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a <<= 1
        if a & 0x100:
            a ^= poly
        b >>= 1
    return r


_Q0 = _permutation(_Q_TABLES[0])
_Q1 = _permutation(_Q_TABLES[1])
#: For byte i of h's input, the permutations applied before each key word, L[3] first.
_CHAINS = (
    (_Q1, _Q1, _Q0, _Q0, _Q1),
    (_Q0, _Q1, _Q1, _Q0, _Q0),
    (_Q0, _Q0, _Q0, _Q1, _Q1),
    (_Q1, _Q0, _Q1, _Q1, _Q0),
)
_MDS_COLUMNS = tuple(
    tuple(sum(_gf_mul(_MDS[row][col], y, 0x169) << 8 * row for row in range(4)) for y in range(256))
    for col in range(4)
)


def _h_byte(i: int, y: int, words: list[bytes]) -> int:
    chain = _CHAINS[i]
    for step in range(4 - len(words), 4):
        y = chain[step][y] ^ words[3 - step][i]
    return chain[4][y]


def _h(x: int, words: list[bytes]) -> int:
    z = 0
    for i in range(4):
        z ^= _MDS_COLUMNS[i][_h_byte(i, x >> 8 * i & 0xFF, words)]
    return z


def _rol(x: int, n: int) -> int:
    return (x << n | x >> 32 - n) & _M


class Twofish:
    """Twofish with a key of up to 32 bytes, zero-padded to the next key size."""

    def __init__(self, key: bytes) -> None:
        size = 16 if len(key) <= 16 else 24 if len(key) <= 24 else 32
        key = key.ljust(size, b"\0")[:32]
        k = size // 8
        words = struct.unpack(f"<{2 * k}I", key)
        even = [w.to_bytes(4, "little") for w in words[0::2]]
        odd = [w.to_bytes(4, "little") for w in words[1::2]]
        sbox = []
        for i in range(k):
            chunk = key[8 * i : 8 * i + 8]
            value = 0
            for row in range(4):
                byte = 0
                for coefficient, b in zip(_RS[row], chunk, strict=True):
                    byte ^= _gf_mul(coefficient, b, 0x14D)
                value |= byte << 8 * row
            sbox.append(value.to_bytes(4, "little"))
        sbox.reverse()
        self.subkeys: list[int] = []
        for i in range(20):
            a = _h(2 * i * 0x01010101, even)
            b = _rol(_h((2 * i + 1) * 0x01010101, odd), 8)
            self.subkeys += [(a + b) & _M, _rol((a + 2 * b) & _M, 9)]
        self.tables = tuple(
            [_MDS_COLUMNS[i][_h_byte(i, y, sbox)] for y in range(256)] for i in range(4)
        )

    def encrypt_cbc(self, data: bytes, iv: bytes) -> bytes:
        """``data``, a whole number of blocks, enciphered in CBC mode."""
        t0, t1, t2, t3 = self.tables
        k = self.subkeys
        w0, w1, w2, w3 = k[:4]
        o0, o1, o2, o3 = k[4:8]
        rounds = [k[i : i + 4] for i in range(8, 40, 4)]
        words = _words(data)
        p0, p1, p2, p3 = _words(iv)
        for i in range(0, len(words), 4):
            a = words[i] ^ p0 ^ w0
            b = words[i + 1] ^ p1 ^ w1
            c = words[i + 2] ^ p2 ^ w2
            d = words[i + 3] ^ p3 ^ w3
            for k0, k1, k2, k3 in rounds:
                x = t0[a & 255] ^ t1[a >> 8 & 255] ^ t2[a >> 16 & 255] ^ t3[a >> 24]
                y = t0[b >> 24] ^ t1[b & 255] ^ t2[b >> 8 & 255] ^ t3[b >> 16 & 255]
                c ^= (x + y + k0) & _M
                c = c >> 1 | (c & 1) << 31
                d = (d << 1 & _M | d >> 31) ^ ((x + 2 * y + k1) & _M)
                x = t0[c & 255] ^ t1[c >> 8 & 255] ^ t2[c >> 16 & 255] ^ t3[c >> 24]
                y = t0[d >> 24] ^ t1[d & 255] ^ t2[d >> 8 & 255] ^ t3[d >> 16 & 255]
                a ^= (x + y + k2) & _M
                a = a >> 1 | (a & 1) << 31
                b = (b << 1 & _M | b >> 31) ^ ((x + 2 * y + k3) & _M)
            p0, p1, p2, p3 = c ^ o0, d ^ o1, a ^ o2, b ^ o3
            words[i], words[i + 1], words[i + 2], words[i + 3] = p0, p1, p2, p3
        return _bytes(words)

    def decrypt_cbc(self, data: bytes, iv: bytes) -> bytes:
        """``data``, a whole number of blocks, deciphered in CBC mode."""
        if _np is not None and data:
            return self._decrypt_all(data, iv)
        t0, t1, t2, t3 = self.tables
        k = self.subkeys
        w0, w1, w2, w3 = k[:4]
        o0, o1, o2, o3 = k[4:8]
        rounds = [k[i : i + 4] for i in range(36, 7, -4)]
        words = _words(data)
        p0, p1, p2, p3 = _words(iv)
        for i in range(0, len(words), 4):
            e0, e1, e2, e3 = words[i], words[i + 1], words[i + 2], words[i + 3]
            c, d, a, b = e0 ^ o0, e1 ^ o1, e2 ^ o2, e3 ^ o3
            for k0, k1, k2, k3 in rounds:
                x = t0[c & 255] ^ t1[c >> 8 & 255] ^ t2[c >> 16 & 255] ^ t3[c >> 24]
                y = t0[d >> 24] ^ t1[d & 255] ^ t2[d >> 8 & 255] ^ t3[d >> 16 & 255]
                a = (a << 1 & _M | a >> 31) ^ ((x + y + k2) & _M)
                b ^= (x + 2 * y + k3) & _M
                b = b >> 1 | (b & 1) << 31
                x = t0[a & 255] ^ t1[a >> 8 & 255] ^ t2[a >> 16 & 255] ^ t3[a >> 24]
                y = t0[b >> 24] ^ t1[b & 255] ^ t2[b >> 8 & 255] ^ t3[b >> 16 & 255]
                c = (c << 1 & _M | c >> 31) ^ ((x + y + k0) & _M)
                d ^= (x + 2 * y + k1) & _M
                d = d >> 1 | (d & 1) << 31
            words[i] = a ^ w0 ^ p0
            words[i + 1] = b ^ w1 ^ p1
            words[i + 2] = c ^ w2 ^ p2
            words[i + 3] = d ^ w3 ^ p3
            p0, p1, p2, p3 = e0, e1, e2, e3
        return _bytes(words)

    def _decrypt_all(self, data: bytes, iv: bytes) -> bytes:
        """CBC decryption of every block at once: a block needs only its own and the
        previous ciphertext."""
        import numpy as np

        t0, t1, t2, t3 = (np.array(t, dtype=np.uint32) for t in self.tables)
        k = [np.uint32(v) for v in self.subkeys]
        blocks = np.frombuffer(data, dtype="<u4").astype(np.uint32).reshape(-1, 4)
        c, d, a, b = (blocks[:, i] ^ k[4 + i] for i in range(4))
        for i in range(36, 7, -4):
            k0, k1, k2, k3 = k[i : i + 4]
            x = t0[c & 255] ^ t1[c >> 8 & 255] ^ t2[c >> 16 & 255] ^ t3[c >> 24]
            y = t0[d >> 24] ^ t1[d & 255] ^ t2[d >> 8 & 255] ^ t3[d >> 16 & 255]
            a = (a << 1 | a >> 31) ^ (x + y + k2)
            b = b ^ (x + 2 * y + k3)
            b = b >> 1 | b << 31
            x = t0[a & 255] ^ t1[a >> 8 & 255] ^ t2[a >> 16 & 255] ^ t3[a >> 24]
            y = t0[b >> 24] ^ t1[b & 255] ^ t2[b >> 8 & 255] ^ t3[b >> 16 & 255]
            c = (c << 1 | c >> 31) ^ (x + y + k0)
            d = d ^ (x + 2 * y + k1)
            d = d >> 1 | d << 31
        previous = np.vstack((np.frombuffer(iv, dtype="<u4").astype(np.uint32), blocks[:-1]))
        plain = np.stack((a ^ k[0], b ^ k[1], c ^ k[2], d ^ k[3]), axis=1) ^ previous
        return plain.astype("<u4").tobytes()


def _words(data: bytes) -> array:
    words = array("I", data)
    if sys.byteorder == "big":
        words.byteswap()
    return words


def _bytes(words: array) -> bytes:
    if sys.byteorder == "big":
        words.byteswap()
    return words.tobytes()


def _weak(block: bytes, decrypt: bool) -> bytes:
    """The byte rotations the engine runs in place of Twofish for a short key."""
    if decrypt:
        block = b"".join(
            w[-1:] + w[:-1] if i % 2 == 0 else w[1:] + w[:1]
            for i, w in enumerate(block[j : j + 4] for j in range(0, 16, 4))
        )
        return block[8:] + block[:8]
    block = block[8:] + block[:8]
    return b"".join(
        w[1:] + w[:1] if i % 2 == 0 else w[-1:] + w[:-1]
        for i, w in enumerate(block[j : j + 4] for j in range(0, 16, 4))
    )


def _weak_cbc(data: bytes, decrypt: bool) -> bytes:
    out, previous = bytearray(), IV
    for i in range(0, len(data), _BLOCK):
        block = data[i : i + _BLOCK]
        if decrypt:
            out += bytes(x ^ y for x, y in zip(_weak(block, True), previous, strict=True))
            previous = block
        else:
            previous = _weak(bytes(x ^ y for x, y in zip(block, previous, strict=True)), False)
            out += previous
    return bytes(out)


def game_key(info: bytes) -> bytes | None:
    """The resource key ``info.json`` holds, or None when the game is not encrypted."""
    encoded = json.loads(info.decode("utf-8-sig")).get("key")
    if not encoded:
        return None
    sealed = base64.b64decode(encoded)
    if not sealed or len(sealed) % _BLOCK:
        raise ValueError("info.json holds a key that is not whole cipher blocks.")
    return _weak_cbc(sealed, True).split(b"\0", 1)[0]


def _cipher_key(key: bytes, size: int) -> bytes:
    """The key one file is enciphered with: the game key mixed with the file's length."""
    key = key.ljust(_WEAK_KEY, b"\0")
    length = size.to_bytes(8, "little").rstrip(b"\0")
    mixed = bytes(a ^ b for a, b in zip(length, key, strict=False)).replace(b"\0", b"\1")
    return mixed + key[len(mixed) :]


def is_encrypted(data: bytes) -> bool:
    return data[:3] == MAGIC


def decrypt(data: bytes, key: bytes | None) -> bytes:
    """The real content of a resource file, which is ``data`` itself when not encrypted."""
    if not is_encrypted(data):
        return data
    if len(data) < 4 or (len(data) - 4) % _BLOCK or data[3] >= _BLOCK:
        raise ValueError("The encrypted resource is truncated.")
    size = len(data) - 4 - data[3]
    if key is None or len(key) <= _WEAK_KEY:
        return _weak_cbc(data[4:], True)[:size]
    return Twofish(_cipher_key(key, size)).decrypt_cbc(data[4:], IV)[:size]


def encrypt(plain: bytes, key: bytes | None) -> bytes:
    """``plain`` as the engine reads an encrypted resource."""
    pad = -len(plain) % _BLOCK
    body = plain + b"\0" * pad
    if key is None or len(key) <= _WEAK_KEY:
        sealed = _weak_cbc(body, False)
    else:
        sealed = Twofish(_cipher_key(key, len(plain))).encrypt_cbc(body, IV)
    return MAGIC + bytes([pad]) + sealed
