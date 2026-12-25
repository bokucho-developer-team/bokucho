"""The fonts of an Unreal Engine game, and the characters a translation adds to them.

Slate draws nothing for a character that a game's own font lacks: only the engine's own
Roboto names a font to fall back to.
"""

from __future__ import annotations

import struct
from io import BytesIO

from fontTools.ttLib import TTCollection, TTFont

from bokucho.application.proxy_font import merged_font
from bokucho.engines.unreal import UnrealGame

#: The faces of the engine's Roboto, and the font they fall back to.
_ENGINE_FACES = "engine/content/enginefonts/faces/"
_STARTS = (b"\0\1\0\0", b"OTTO", b"true", b"ttcf")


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


def _filled(base: TTFont, fill: bytes) -> TTFont:
    with TTFont(BytesIO(fill)) as add:
        merged = merged_font(base, add, base["name"].getBestFamilyName() or "Font")
        if "glyf" in merged:
            for most in ("maxPoints", "maxContours"):
                setattr(merged["maxp"], most, max(getattr(f["maxp"], most) for f in (merged, add)))
    return merged


def filled_font(ufont: bytes, fill: bytes) -> bytes:
    """``ufont`` with the characters of the font ``fill`` that it lacks."""
    data, out = font_file(ufont), BytesIO()
    # Slate takes a line's height from the font's bounds, which stay the game's.
    if data.startswith(b"ttcf"):
        collection = TTCollection(BytesIO(data), recalcBBoxes=False)
        collection.fonts = [_filled(font, fill) for font in collection.fonts]
        collection.save(out)
    else:
        _filled(TTFont(BytesIO(data), recalcBBoxes=False), fill).save(out)
    return _wrapped(out.getvalue(), ufont)
