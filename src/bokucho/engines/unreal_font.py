"""The fonts of an Unreal Engine game, and the characters a translation adds to them.

Slate draws nothing for a character that a game's own font lacks: only the engine's own
Roboto names a font to fall back to.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from io import BytesIO

from fontTools.ttLib import TTCollection, TTFont

from bokucho.application.proxy_font import merged_font
from bokucho.engines.unreal import UnrealGame

#: The faces of the engine's Roboto, and the font they fall back to.
_ENGINE_FACES = "engine/content/enginefonts/faces/"
_COLLECTION = b"ttcf"
_STARTS = (b"\0\1\0\0", b"OTTO", b"true", _COLLECTION)


def game_fonts(game: UnrealGame) -> list[str]:
    """The paths of the font files the game draws its own text in."""
    return [
        file.name
        for name, file in sorted(game.files.items())
        if name.endswith(".ufont") and not name.startswith(_ENGINE_FACES)
    ]


def font_file(data: bytes) -> bytes:
    """The font in a ``.ufont``: from UE 5.6 its size precedes it, and an empty array follows."""
    if data.startswith(_STARTS):
        return data
    size = int.from_bytes(data[:4], "little")
    if not data.startswith(_STARTS, 4) or size > len(data) - 4:
        raise ValueError("this is not a font")
    return data[4 : 4 + size]


def _wrapped(font: bytes, like: bytes) -> bytes:
    """``font`` as a ``.ufont`` of the same form as ``like``."""
    if like.startswith(_STARTS):
        return font
    size = int.from_bytes(like[:4], "little")
    return struct.pack("<I", len(font)) + font + like[4 + size :]


def face_count(font: bytes) -> int:
    return int.from_bytes(font[8:12], "big") if font.startswith(_COLLECTION) else 1


def _filled(base: TTFont, fill: bytes | None) -> TTFont:
    if fill is None:
        return base
    with TTFont(BytesIO(fill)) as add:
        merged = merged_font(base, add, base["name"].getBestFamilyName() or "Font")
        if "glyf" in merged:
            for most in ("maxPoints", "maxContours"):
                setattr(merged["maxp"], most, max(getattr(f["maxp"], most) for f in (merged, add)))
    return merged


def filled_font(ufont: bytes, fills: Sequence[bytes | None]) -> bytes:
    """``ufont`` with the characters each of its faces lacks, from the font in ``fills`` that
    is for that face."""
    data, out = font_file(ufont), BytesIO()
    if len(fills) != face_count(data):
        raise ValueError("the font has another number of faces")
    # Slate takes a line's height from the font's bounds, which stay the game's.
    if data.startswith(_COLLECTION):
        collection = TTCollection(BytesIO(data), recalcBBoxes=False)
        collection.fonts = list(map(_filled, collection.fonts, fills))
        collection.save(out)
    else:
        _filled(TTFont(BytesIO(data), recalcBBoxes=False), fills[0]).save(out)
    return _wrapped(out.getvalue(), ufont)
