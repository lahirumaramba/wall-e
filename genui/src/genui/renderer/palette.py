"""Spectra 6 e-ink color palette, daylight preview LUT, and 2x2 Bayer stippling."""

from __future__ import annotations

from enum import IntEnum

from PIL import Image, ImageChops

from genui.schema.catalog import ColorToken, ThemeSpec


class Ink(IntEnum):
    """Physical ink indices matching Pimoroni Inky Impression Spectra 6 (inky_e673)."""

    BLACK = 0
    WHITE = 1
    YELLOW = 2
    RED = 3
    BLUE = 4
    GREEN = 5


# Exact 6-color DESATURATED_PALETTE from inky_e673.py (indices 0..5).
# Passing this exact 18-byte flat palette to Image.putpalette() keeps
# len(img.palette.colors) == 6 and len(img.getpalette()) == 18 across PNG
# save/reload cycles so inky_e673 activates its zero-dither (Dither.NONE) path.
DESATURATED_PALETTE: tuple[tuple[int, int, int], ...] = (
    (0, 0, 0),  # 0 BLACK
    (255, 255, 255),  # 1 WHITE
    (255, 255, 0),  # 2 YELLOW
    (255, 0, 0),  # 3 RED
    (0, 0, 255),  # 4 BLUE  (remapped to hardware code 5 by inky_e673)
    (0, 255, 0),  # 5 GREEN (remapped to hardware code 6 by inky_e673)
)

DESATURATED_PALETTE_FLAT: tuple[int, ...] = tuple(
    channel for rgb in DESATURATED_PALETTE for channel in rgb
)

# Calibrated reflective daylight RGB targets for realistic preview output.
PREVIEW_PALETTE: tuple[tuple[int, int, int], ...] = (
    (0x1B, 0x1B, 0x1D),  # 0 BLACK  #1B1B1D
    (0xF2, 0xF1, 0xEA),  # 1 WHITE  #F2F1EA
    (0xDF, 0xC8, 0x3C),  # 2 YELLOW #DFC83C
    (0xA8, 0x32, 0x32),  # 3 RED    #A83232
    (0x2F, 0x4A, 0x7D),  # 4 BLUE   #2F4A7D
    (0x2F, 0x6B, 0x48),  # 5 GREEN  #2F6B48
)

PREVIEW_PALETTE_FLAT: tuple[int, ...] = tuple(channel for rgb in PREVIEW_PALETTE for channel in rgb)

TOKEN_TO_INK: dict[str, Ink] = {
    "black": Ink.BLACK,
    "white": Ink.WHITE,
    "yellow": Ink.YELLOW,
    "red": Ink.RED,
    "blue": Ink.BLUE,
    "green": Ink.GREEN,
}

LIGHT_INKS: frozenset[Ink] = frozenset({Ink.WHITE, Ink.YELLOW})
DARK_INKS: frozenset[Ink] = frozenset({Ink.BLACK, Ink.BLUE, Ink.RED, Ink.GREEN})

# Ordered 2x2 Bayer threshold matrix for crisp zero-blur stipple tones.
BAYER_2X2: tuple[tuple[int, int], tuple[int, int]] = (
    (0, 2),
    (3, 1),
)


def contrasting_ink(bg_ink: Ink) -> Ink:
    """Return high-contrast physical ink (BLACK on light inks, WHITE on dark inks)."""
    return Ink.BLACK if bg_ink in LIGHT_INKS else Ink.WHITE


def ensure_visible_ink(fg_ink: Ink, bg_ink: Ink) -> Ink:
    """Guard against invisible foreground by falling back to contrasting ink if equal to bg."""
    return contrasting_ink(bg_ink) if fg_ink == bg_ink else fg_ink


def resolve_ink(
    token: ColorToken | str | None,
    theme: ThemeSpec,
    bg_ink: Ink = Ink.WHITE,
    *,
    default: Ink | None = None,
) -> tuple[Ink, bool]:
    """Resolve a schema ColorToken to ``(physical_ink, is_stippled)``.

    ``"accent"`` resolves to ``theme.accent``.
    ``"muted"`` resolves to ``(contrasting_ink(bg_ink), True)`` for 2x2 Bayer stippling.
    ``None`` resolves to ``default`` if supplied, else ``contrasting_ink(bg_ink)``.
    """
    if token is None:
        return (default if default is not None else contrasting_ink(bg_ink), False)
    if token == "accent":
        token = theme.accent
    if token == "muted":
        return (contrasting_ink(bg_ink), True)
    ink = TOKEN_TO_INK.get(token)
    if ink is None:
        raise ValueError(f"Unknown Spectra 6 color token: {token!r}")
    return (ink, False)


def resolve_solid_ink(
    token: ColorToken | str | None,
    theme: ThemeSpec,
    bg_ink: Ink = Ink.WHITE,
    *,
    default: Ink | None = None,
    muted_fallback: Ink | None = None,
) -> Ink:
    """Resolve a ColorToken to a guaranteed solid physical ink (never stippled)."""
    if token == "muted" and muted_fallback is not None:
        return muted_fallback
    ink, _ = resolve_ink(token, theme, bg_ink, default=default)
    return ink


def new_hw_canvas(
    width: int,
    height: int,
    bg: Ink | ColorToken = Ink.WHITE,
    theme: ThemeSpec | None = None,
) -> Image.Image:
    """Create a Spectra 6 ``'P'``-mode canvas with the exact 18-byte DESATURATED_PALETTE."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Canvas dimensions must be positive, got {width}x{height}")

    resolved_theme = theme if theme is not None else ThemeSpec()
    stippled = False
    if isinstance(bg, Ink):
        bg_ink = bg
    elif bg == "muted":
        bg_ink = Ink.WHITE
        stippled = True
    else:
        bg_ink, stippled = resolve_ink(bg, resolved_theme, Ink.WHITE)

    img = Image.new("P", (width, height), color=int(bg_ink))
    img.putpalette(DESATURATED_PALETTE_FLAT)
    if stippled:
        fill_stipple_rect(img, (0, 0, width - 1, height - 1), Ink.BLACK, density=1)
    return img


def hw_to_preview(hw_image: Image.Image) -> Image.Image:
    """Convert a 6-color ``'P'``-mode hardware frame to a calibrated daylight ``'RGB'`` image."""
    if hw_image.mode != "P":
        raise ValueError(f"hw_image must be in 'P' mode, got {hw_image.mode!r}")
    clone = hw_image.copy()
    clone.putpalette(PREVIEW_PALETTE_FLAT)
    return clone.convert("RGB")


def make_bayer_mask(
    width: int,
    height: int,
    *,
    density: int = 2,
    phase_x: int = 0,
    phase_y: int = 0,
) -> Image.Image:
    """Build a crisp ``'1'``-mode 2x2 Bayer halftone mask.

    ``density`` controls coverage: ``0`` = 0%, ``1`` = 25%, ``2`` = 50%, ``3`` = 75%, ``4`` = 100%.
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Mask dimensions must be positive, got {width}x{height}")

    clamped = max(0, min(4, int(density)))
    if clamped == 0:
        return Image.new("1", (width, height), 0)
    if clamped == 4:
        return Image.new("1", (width, height), 1)

    px = phase_x & 1
    py = phase_y & 1
    # Precompute the two repeating 2-pixel patterns for even/odd rows.
    pair_rows: list[bytes] = []
    for row_mod in (0, 1):
        row_thresholds = BAYER_2X2[(row_mod + py) & 1]
        p0 = 255 if row_thresholds[px] < clamped else 0
        p1 = 255 if row_thresholds[px ^ 1] < clamped else 0
        pair = bytes((p0, p1))
        full = pair * ((width + 1) // 2)
        pair_rows.append(full[:width])

    raw = b"".join(pair_rows[y & 1] for y in range(height))
    return Image.frombytes("L", (width, height), raw).convert("1", dither=Image.Dither.NONE)


def fill_stipple_rect(
    img: Image.Image,
    box: tuple[int, int, int, int],
    ink: Ink,
    *,
    density: int = 2,
    phase_x: int = 0,
    phase_y: int = 0,
) -> None:
    """Fill an inclusive rectangle ``(x0, y0, x1, y1)`` with a 2x2 Bayer stippled physical ink."""
    x0, y0, x1, y1 = box
    cx0 = max(0, x0)
    cy0 = max(0, y0)
    cx1 = min(img.width - 1, x1)
    cy1 = min(img.height - 1, y1)
    if cx1 < cx0 or cy1 < cy0:
        return

    w = cx1 - cx0 + 1
    h = cy1 - cy0 + 1
    mask = make_bayer_mask(w, h, density=density, phase_x=phase_x + cx0, phase_y=phase_y + cy0)
    img.paste(int(ink), (cx0, cy0, cx0 + w, cy0 + h), mask)


def fill_stipple_mask(
    img: Image.Image,
    mask_1bit: Image.Image,
    xy: tuple[int, int],
    ink: Ink,
    *,
    density: int = 2,
    phase_x: int = 0,
    phase_y: int = 0,
) -> None:
    """Paste ``ink`` through ``mask_1bit`` intersected with a 2x2 Bayer pattern at ``xy``."""
    if mask_1bit.width <= 0 or mask_1bit.height <= 0:
        return
    shape_mask = (
        mask_1bit if mask_1bit.mode == "1" else mask_1bit.convert("1", dither=Image.Dither.NONE)
    )
    x, y = xy
    bayer = make_bayer_mask(
        shape_mask.width,
        shape_mask.height,
        density=density,
        phase_x=phase_x + x,
        phase_y=phase_y + y,
    )
    combined = ImageChops.logical_and(shape_mask, bayer)
    img.paste(int(ink), (x, y, x + shape_mask.width, y + shape_mask.height), combined)
