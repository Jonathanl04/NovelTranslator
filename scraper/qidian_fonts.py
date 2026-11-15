"""Match Qidian's substituted glyphs to the open Source Han Sans outlines.

Matching uses rendered shapes, never the deliberately misleading Unicode cmap.
Unrecognized or ambiguous shapes fail the chapter rather than persisting guesses.
"""
from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

REFERENCE_FONT = Path(__file__).with_name("assets") / "source-han-sans-cn-1.004.woff2"


def _load_font(data: bytes):
    with TTFont(io.BytesIO(data)) as font:
        cmap = font.getBestCmap() or {}
        font.flavor = None
        output = io.BytesIO()
        font.save(output)
    return cmap, ImageFont.truetype(io.BytesIO(output.getvalue()), 64)


def _raster(font, char: str, flip: bool = False, *, detail: int = 1) -> bytes:
    # Keep bearings and proportions. Cropping/resizing each glyph separately
    # loses the distinctions between characters such as 未 and 末.
    if detail != 1:
        font = font.font_variant(size=64 * detail)
    image = Image.new("L", (80 * detail, 80 * detail))
    ImageDraw.Draw(image).text((8 * detail, 64 * detail), char, font=font, fill=255, anchor="ls")
    if flip:
        image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return image.resize((40 * detail, 40 * detail), Image.Resampling.LANCZOS).tobytes()


@lru_cache(maxsize=1)
def _reference():
    cmap, font = _load_font(REFERENCE_FONT.read_bytes())
    chars = [chr(code) for code in cmap if 0x3400 <= code <= 0x9FFF]
    matrix = np.array([np.frombuffer(_raster(font, c), dtype=np.uint8) for c in chars], dtype=np.float32)
    matrix /= np.maximum(np.linalg.norm(matrix, axis=1)[:, None], 1)
    return chars, matrix, font


def _identify_shapes(shapes: list[bytes], details: dict[bytes, bytes] | None = None) -> dict[bytes, str]:
    chars, reference, font = _reference()
    result = {}
    for start in range(0, len(shapes), 64):
        batch = shapes[start:start + 64]
        vectors = np.array([np.frombuffer(s, dtype=np.uint8) for s in batch], dtype=np.float32)
        vectors /= np.maximum(np.linalg.norm(vectors, axis=1)[:, None], 1)
        for shape, scores in zip(batch, vectors @ reference.T):
            indices = np.argpartition(scores, -2)[-2:]
            best, second = sorted(indices, key=lambda i: scores[i], reverse=True)
            if scores[best] < 0.92 or scores[best] - scores[second] < 0.015:
                if details is None:
                    raise ValueError("An encrypted glyph could not be identified confidently.")
                # Close variants need more pixels than the initial search.
                candidates = np.argpartition(scores, -8)[-8:]
                vector = np.frombuffer(details[shape], dtype=np.uint8).astype(np.float32)
                vector /= max(float(np.linalg.norm(vector)), 1)
                refined = []
                for i in candidates:
                    sample = np.frombuffer(_raster(font, chars[i], detail=4), dtype=np.uint8).astype(np.float32)
                    sample /= max(float(np.linalg.norm(sample)), 1)
                    refined.append((float(sample @ vector), i))
                refined.sort(reverse=True)
                if refined[0][0] < 0.94 or refined[0][0] - refined[1][0] < 0.01:
                    raise ValueError("An encrypted glyph could not be identified confidently.")
                best = refined[0][1]
            result[shape] = chars[best]
    return result


def decode_paragraphs(paragraphs: list[list[dict]], font_data: list[bytes]) -> str:
    fonts = [_load_font(data) for data in font_data]
    mapping: dict[tuple[str, bool], str] = {}
    shapes = {}
    details = {}
    for paragraph in paragraphs:
        for token in paragraph:
            char, flip = token["char"], token["flip"]
            key = char, flip
            if key not in mapping:
                for cmap, font in fonts:
                    if ord(char) in cmap:
                        shapes[key] = _raster(font, char, flip)
                        details[shapes[key]] = _raster(font, char, flip, detail=4)
                        mapping[key] = ""
                        break
                else:
                    if 0x3400 <= ord(char) < 0x3420:
                        # Reserved blank decoys interspersed in shuffled rows.
                        mapping[key] = ""
                    elif 0x3420 <= ord(char) <= 0x4DB5:
                        raise ValueError("An encrypted character is missing from the chapter fonts.")
                    else:
                        mapping[key] = char
    identified = _identify_shapes(list(dict.fromkeys(shapes.values())), details)
    mapping.update({key: identified[shape] for key, shape in shapes.items()})
    lines = []
    for paragraph in paragraphs:
        text = [mapping[t["char"], t["flip"]] for t in paragraph]
        line = "".join(text).replace("　", " ").strip()
        if line:
            lines.append(line)
    return "\n".join(lines)
