"""Cross-platform TrueType font loader, exact text metrics, wrapping, and crisp 1-bit drawer."""

from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw, ImageFont

from genui.renderer.palette import Ink, fill_stipple_mask
from genui.schema.catalog import ThemeSpec

FontFamily = Literal["sans", "serif", "mono"]
FontWeight = Literal["regular", "bold"]
TextVariant = Literal["display", "h1", "h2", "body", "caption", "mono"]
TextAlign = Literal["left", "center", "right"]
type FontLike = ImageFont.FreeTypeFont | ImageFont.ImageFont

# Ordered candidate paths across Linux / Raspberry Pi OS (DejaVu -> Liberation -> FreeFont -> Noto)
# and macOS. DejaVu and Liberation precede Noto because Linux devboxes often ship CJK-only Noto.
FONT_CANDIDATES: dict[tuple[FontFamily, FontWeight], tuple[str, ...]] = {
    ("sans", "regular"): (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/Library/Fonts/Arial.ttf",
    ),
    ("sans", "bold"): (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/Library/Fonts/Arial Bold.ttf",
    ),
    ("serif", "regular"): (
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSerif-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSerif.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    ),
    ("serif", "bold"): (
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSerif-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSerifBold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
    ),
    ("mono", "regular"): (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationMono-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeMono.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Courier New.ttf",
        "/System/Library/Fonts/Menlo.ttc",
    ),
    ("mono", "bold"): (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationMono-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeMonoBold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansMono-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
        "/System/Library/Fonts/Menlo.ttc",
    ),
}

# Base font pixel sizes at scale=1.0 (800x480 inky-7.3) and line-height multipliers.
VARIANT_BASE_SPEC: dict[TextVariant, tuple[int, float]] = {
    "display": (38, 1.12),
    "h1": (24, 1.18),
    "h2": (18, 1.22),
    "body": (14, 1.28),
    "caption": (11, 1.24),
    "mono": (13, 1.26),
}


def scale_px(base_px: int, scale: float, *, min_px: int = 1) -> int:
    """Scale a pixel dimension by display profile scale, preserving 0 as 0."""
    if base_px <= 0:
        return 0
    return max(min_px, int(round(base_px * scale)))


def scale_font_size(base_px: int, scale: float, *, min_px: int = 8) -> int:
    """Scale a font pixel size with a hard legibility floor (>= 8px)."""
    return max(min_px, int(round(base_px * scale)))


def _load_default_font(size: int) -> FontLike:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


@lru_cache(maxsize=16)
def resolve_font_path(family: FontFamily, weight: FontWeight) -> str | None:
    """Return the first existing system font path for ``(family, weight)``, or ``None``."""
    for candidate in FONT_CANDIDATES.get((family, weight), ()):
        if Path(candidate).is_file():
            return candidate
    return None


@lru_cache(maxsize=256)
def get_font(
    family: FontFamily = "sans",
    weight: FontWeight = "regular",
    size: int = 14,
) -> FontLike:
    """Load and cache a TrueType font for ``(family, weight, size)`` with safe fallback."""
    clamped_size = max(8, int(size))
    candidates = FONT_CANDIDATES.get((family, weight), ())
    # Try preferred resolved path first, then fall through remaining candidates on OSError.
    first = resolve_font_path(family, weight)
    ordered = (first, *(p for p in candidates if p != first)) if first is not None else candidates
    for path in ordered:
        if path and Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=clamped_size)
            except OSError:
                continue
    return _load_default_font(clamped_size)


def _variant_style_spec(
    variant: TextVariant, theme: ThemeSpec
) -> tuple[FontFamily, FontWeight, float]:
    """Return ``(family, weight, size_multiplier)`` for ``variant`` under ``theme.style``."""
    if theme.style == "editorial":
        if variant in ("display", "h1", "h2"):
            return ("serif", "bold", 1.0)
        if variant == "mono":
            return ("mono", "regular", 1.0)
        return ("sans", "regular", 1.0)
    if theme.style == "poster":
        if variant in ("display", "h1"):
            return ("sans", "bold", 1.10)
        if variant == "h2":
            return ("sans", "bold", 1.0)
        if variant == "caption":
            return ("sans", "bold", 1.0)
        if variant == "mono":
            return ("mono", "bold", 1.0)
        return ("sans", "regular", 1.0)
    # swiss_grid (crisp modernist sans hierarchy)
    if variant in ("display", "h1", "h2"):
        return ("sans", "bold", 1.0)
    if variant == "mono":
        return ("mono", "regular", 1.0)
    return ("sans", "regular", 1.0)


def font_for_variant(
    variant: TextVariant,
    theme: ThemeSpec,
    scale: float = 1.0,
    *,
    size_override: int | None = None,
) -> tuple[FontLike, int, int]:
    """Resolve ``(font, pixel_size, line_height_px)`` consistently for layout and painter."""
    base_px, lh_mult = VARIANT_BASE_SPEC[variant]
    family, weight, style_mult = _variant_style_spec(variant, theme)
    if size_override is not None:
        pixel_size = max(8, int(size_override))
    else:
        pixel_size = scale_font_size(int(round(base_px * style_mult)), scale, min_px=9)
    font = get_font(family, weight, pixel_size)
    lh = line_height(font, lh_mult)
    return (font, pixel_size, lh)


_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")


def _sanitize_single_line(text: str) -> str:
    """Collapse ASCII and Unicode line breaks to single spaces for safe Pillow single-line APIs."""
    if not text:
        return text
    return _LINE_BREAK_RE.sub(" ", text)


def measure_text(text: str, font: FontLike) -> tuple[int, int]:
    """Measure exact pixel ``(width, height)`` of single-line ``text`` in ``font``."""
    if hasattr(font, "getmetrics"):
        ascent, descent = font.getmetrics()
        height = max(1, int(ascent) + int(descent))
    else:
        bbox_sample = font.getbbox("Ag")
        height = max(1, int(math.ceil(bbox_sample[3] - bbox_sample[1])))

    clean = _sanitize_single_line(text)
    if not clean:
        return (0, height)

    if hasattr(font, "getlength"):
        width = max(0, int(math.ceil(font.getlength(clean))))
    else:
        bbox = font.getbbox(clean)
        width = max(0, int(math.ceil(bbox[2] - bbox[0])))
    return (width, height)


def line_height(font: FontLike, multiplier: float = 1.25) -> int:
    """Compute deterministic line height from font ascent + descent metrics."""
    if hasattr(font, "getmetrics"):
        ascent, descent = font.getmetrics()
        base = max(1, int(ascent) + int(descent))
    else:
        bbox = font.getbbox("Ag")
        base = max(1, int(math.ceil(bbox[3] - bbox[1])))
    return max(1, int(math.ceil(base * multiplier)))


def _text_width(text: str, font: FontLike) -> int:
    clean = _sanitize_single_line(text)
    if not clean:
        return 0
    if hasattr(font, "getlength"):
        return max(0, int(math.ceil(font.getlength(clean))))
    bbox = font.getbbox(clean)
    return max(0, int(math.ceil(bbox[2] - bbox[0])))


def truncate_line(
    text: str,
    font: FontLike,
    max_width: int,
    ellipsis: str = "…",
) -> tuple[str, bool]:
    """Truncate single-line ``text`` to fit within ``max_width`` pixels using binary search."""
    clean = _sanitize_single_line(text)
    clean_ellipsis = _sanitize_single_line(ellipsis)
    if not clean:
        return ("", False)
    if max_width <= 0:
        return ("", True)
    if _text_width(clean, font) <= max_width:
        return (clean, False)

    ellipsis_w = _text_width(clean_ellipsis, font)
    if ellipsis_w > max_width:
        # Even ellipsis does not fit; return a single fitting character if possible, else empty.
        if _text_width(clean[0], font) <= max_width:
            return (clean[0], True)
        return ("", True)

    lo = 0
    hi = len(clean)
    best = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = clean[:mid].rstrip() + clean_ellipsis
        if _text_width(candidate, font) <= max_width:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return (best if best else clean_ellipsis, True)


def _break_long_word(word: str, font: FontLike, max_width: int) -> list[str]:
    """Break a single overlong token across lines at character boundaries in O(k log n)."""
    chunks: list[str] = []
    pos = 0
    n = len(word)
    while pos < n:
        # Binary search largest slice word[pos:end] that fits max_width.
        lo = pos + 1
        hi = n
        best = pos + 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if _text_width(word[pos:mid], font) <= max_width:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        chunks.append(word[pos:best])
        pos = best
    return chunks


def wrap_text(
    text: str,
    font: FontLike,
    max_width: int,
    max_lines: int | None = None,
    ellipsis: str = "…",
) -> tuple[list[str], bool]:
    """Wrap ``text`` into lines fitting ``max_width``, optionally capped at ``max_lines``.

    Preserves explicit ``\\n`` paragraph breaks and character-breaks overlong unspaced tokens.
    Returns ``(lines, was_truncated)``.
    """
    if not text:
        return ([], False)
    if max_width <= 0 or (max_lines is not None and max_lines <= 0):
        return ([], bool(text.strip()))

    all_lines: list[str] = []
    paragraphs = _LINE_BREAK_RE.split(text)
    if len(paragraphs) > 1 and paragraphs[-1] == "":
        paragraphs.pop()
    for para in paragraphs:
        if not para:
            all_lines.append("")
            continue
        words = para.split()
        if not words:
            all_lines.append("")
            continue

        current = ""
        for word in words:
            if not current:
                if _text_width(word, font) <= max_width:
                    current = word
                else:
                    chunks = _break_long_word(word, font, max_width)
                    all_lines.extend(chunks[:-1])
                    current = chunks[-1]
            else:
                candidate = f"{current} {word}"
                if _text_width(candidate, font) <= max_width:
                    current = candidate
                else:
                    all_lines.append(current)
                    if _text_width(word, font) <= max_width:
                        current = word
                    else:
                        chunks = _break_long_word(word, font, max_width)
                        all_lines.extend(chunks[:-1])
                        current = chunks[-1]
        if current:
            all_lines.append(current)

    if max_lines is not None and len(all_lines) > max_lines:
        kept = all_lines[: max_lines - 1]
        overflow_tail = " ".join(part for part in all_lines[max_lines - 1 :] if part)
        last_line, _ = truncate_line(overflow_tail, font, max_width, ellipsis=ellipsis)
        kept.append(last_line)
        return (kept, True)

    overflowed = any(bool(line) and _text_width(line, font) > max_width for line in all_lines)
    return (all_lines, overflowed)


def _font_pixel_size(font: FontLike) -> int:
    size_attr = getattr(font, "size", None)
    if isinstance(size_attr, (int, float)):
        return int(size_attr)
    return measure_text("A", font)[1]


def draw_crisp_text(
    img: Image.Image,
    xy: tuple[int, int],
    text: str,
    font: FontLike,
    ink: Ink,
    *,
    align: TextAlign = "left",
    box_width: int | None = None,
    stippled: bool = False,
    stipple_density: int | None = None,
    phase_x: int = 0,
    phase_y: int = 0,
) -> None:
    """Draw single-line text with 1-bit crisp glyphs (ZERO antialiasing fringe).

    Always sets ``draw.fontmode = "1"`` so palette-indexed ``'P'``-mode canvases never
    receive interpolated intermediate palette indices around glyph edges.
    """
    clean = _sanitize_single_line(text)
    if not clean:
        return

    x, y = xy
    tw, th = measure_text(clean, font)
    if box_width is not None:
        if align == "center":
            tx = x + max(0, (box_width - tw) // 2)
        elif align == "right":
            tx = x + max(0, box_width - tw)
        else:
            tx = x
    else:
        tx = x

    if not stippled:
        draw = ImageDraw.Draw(img)
        draw.fontmode = "1"
        try:
            draw.text((tx, y), clean, font=font, fill=int(ink), anchor="lt")
        except ValueError:
            draw.text((tx, y), clean, font=font, fill=int(ink))
        return

    # Stippled ("muted") text: render 1-bit glyph mask first, then intersect with 2x2 Bayer.
    density = stipple_density
    if density is None:
        density = 3 if _font_pixel_size(font) < 18 else 2

    mask_w = max(1, tw + 4)
    mask_h = max(1, th + 4)
    mask = Image.new("1", (mask_w, mask_h), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.fontmode = "1"
    try:
        mask_draw.text((0, 0), clean, font=font, fill=1, anchor="lt")
    except ValueError:
        mask_draw.text((0, 0), clean, font=font, fill=1)

    fill_stipple_mask(
        img,
        mask,
        (tx, y),
        ink,
        density=density,
        phase_x=phase_x,
        phase_y=phase_y,
    )
