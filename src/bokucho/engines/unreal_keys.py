"""The AES-256 keys an Unreal Engine game's program may open its archives with.

A game's build writes its key into a function that stores it four bytes at a time:
eight ``mov dword ptr [register + offset], value`` with offsets that follow each other.
Other code looks the same, so a key counts only once it opens one of the game's archives.
"""

from __future__ import annotations

import mmap
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

_WORDS = 8
#: The most bytes of other instructions between two of the eight.
_GAP = 16
_REACH = _WORDS * (11 + _GAP)
#: The addressing forms of ``mov dword ptr [...], imm32``: no offset, one counted from the
#: end of the instruction, one of a byte and one of four.
_MODES = (
    rb"[\x00-\x03\x06\x07]|\x04.",
    rb"\x05",
    rb"[\x40-\x43\x45-\x47]|\x44.",
    rb"[\x80-\x83\x85-\x87]|\x84.",
)
_OFFSETS = (0, 4, 1, 4)
_RELATIVE = 1
_ANY_MOV = b"\xc7(?:%s).{4}" % b"|".join(
    b"(?:%s).{%d}" % form for form in zip(_MODES, _OFFSETS, strict=True)
)
_MOV = re.compile(
    b"\xc7(?:%s)(.{4})" % b"|".join(
        b"(%s)(.{%d})" % form for form in zip(_MODES, _OFFSETS, strict=True)
    ),
    re.DOTALL,
)
_RUN = re.compile(
    b"(?=%s(?:.{0,%d}?%s){%d})" % (_ANY_MOV, _GAP, _ANY_MOV, _WORDS - 1), re.DOTALL
)


def _stores(code: bytes) -> Iterator[tuple[bytes, int, bytes]]:
    """The register, offset and value of each instruction, in order."""
    at = 0
    while match := _MOV.search(code, at):
        *forms, value = match.groups()
        form = next(form for form in range(len(_MODES)) if forms[2 * form] is not None)
        mode, offset = forms[2 * form : 2 * form + 2]
        place = int.from_bytes(offset, "little", signed=True)
        if form == _RELATIVE:
            yield b"", match.end() + place, value
        else:
            # The same register whatever the size of its offset.
            yield bytes([mode[0] & 7]) + mode[1:], place, value
        at = match.start() + 1


def _keys(code: bytes) -> Iterator[bytes]:
    """The keys the first instruction of ``code`` takes part in storing."""
    stores = _stores(code)
    register, first, value = next(stores)
    words = {first: value}
    for other, offset, value in stores:
        if other == register:
            words.setdefault(offset, value)
    for start in range(first - 4 * (_WORDS - 1), first + 1, 4):
        places = range(start, start + 4 * _WORDS, 4)
        if all(place in words for place in places):
            yield b"".join(words[place] for place in places)


def candidate_keys(program: Path) -> list[bytes]:
    """Every 32 bytes ``program`` stores the way a key is stored, once each."""
    with program.open("rb") as stream:
        try:
            code = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:  # an empty file cannot be mapped
            return []
        with code:
            keys = [
                key
                for run in _RUN.finditer(code)
                for key in _keys(code[run.start() : run.start() + _REACH])
            ]
    return list(dict.fromkeys(keys))


def parse_key(text: str) -> bytes:
    """A key as written in project.toml: 64 hexadecimal digits, with or without ``0x``."""
    digits = text.strip().removeprefix("0x").removeprefix("0X")
    if not re.fullmatch(r"[0-9A-Fa-f]{64}", digits):
        raise ValueError("aes_key must be 64 hexadecimal digits")
    return bytes.fromhex(digits)


def game_programs(folders: Iterable[Path]) -> list[Path]:
    """The programs in ``folders``, the largest first: the game itself, not its launcher."""
    programs = {path for folder in folders for path in folder.glob("*.exe") if path.is_file()}
    return sorted(programs, key=lambda path: (-path.stat().st_size, path.name))

