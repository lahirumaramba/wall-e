"""Procedural multi-ink vector icons for Spectra 6 e-ink (11 weather + 15 UI)."""

from __future__ import annotations

import math
from collections.abc import Callable

from PIL import Image, ImageDraw

from genui.renderer.palette import (
    DESATURATED_PALETTE_FLAT,
    LIGHT_INKS,
    Ink,
    contrasting_ink,
    fill_stipple_mask,
)
from genui.schema.catalog import IconName


class _IconCtx:
    """Normalized [0, 1] -> integer pixel drawing helper scoped to a square sub-canvas."""

    def __init__(
        self,
        canvas: Image.Image,
        size: int,
        fg: Ink,
        bg: Ink,
        accent: Ink,
        phase_x: int,
        phase_y: int,
    ) -> None:
        self.canvas = canvas
        self.draw = ImageDraw.Draw(canvas)
        self.draw.fontmode = "1"
        self.size = size
        self.fg = fg
        self.bg = bg
        self.accent = accent
        self.phase_x = phase_x
        self.phase_y = phase_y
        self.sw = max(1, int(round(size / 14)))
        self.sw_thin = max(1, int(round(size / 20)))
        self.is_light_bg = bg in LIGHT_INKS

    def pick(self, preferred: Ink, fallback: Ink | None = None) -> Ink:
        """Choose ``preferred`` ink unless it matches background, else fall back cleanly."""
        if preferred != self.bg:
            return preferred
        if fallback is not None and fallback != self.bg:
            return fallback
        return self.fg if self.fg != self.bg else contrasting_ink(self.bg)

    def p(self, fx: float, fy: float) -> tuple[int, int]:
        """Map normalized ``[0, 1]`` coordinates to clamped integer pixel coordinates."""
        limit = self.size - 1
        x = max(0, min(limit, int(round(fx * limit))))
        y = max(0, min(limit, int(round(fy * limit))))
        return (x, y)

    def box(self, fx0: float, fy0: float, fx1: float, fy1: float) -> tuple[int, int, int, int]:
        """Build a clamped, ordered inclusive Pillow box ``(x0, y0, x1, y1)``."""
        x0, y0 = self.p(fx0, fy0)
        x1, y1 = self.p(fx1, fy1)
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        return (x0, y0, x1, y1)

    def circle_box(self, fcx: float, fcy: float, fr: float) -> tuple[int, int, int, int]:
        """Build an inclusive bounding box for a circle centered at ``(fcx, fcy)``."""
        return self.box(fcx - fr, fcy - fr, fcx + fr, fcy + fr)

    def draw_cloud(
        self,
        cx: float,
        cy: float,
        cw: float,
        ch: float,
        *,
        fill_ink: Ink | None = None,
        stipple_ink: Ink | None = None,
        stipple_density: int = 2,
    ) -> None:
        """Draw a plump 3-lobe cloud with crisp perimeter outline and optional stippled interior."""
        body_ink = fill_ink if fill_ink is not None else Ink.WHITE
        outline_ink = self.fg if self.fg != self.bg else contrasting_ink(self.bg)

        left_r = ch * 0.38
        mid_r = ch * 0.50
        right_r = ch * 0.34
        base_y = cy + ch * 0.44

        left_c = (cx - cw * 0.25, base_y - left_r)
        mid_c = (cx - cw * 0.02, base_y - mid_r * 1.12)
        right_c = (cx + cw * 0.25, base_y - right_r)

        lobes = (
            self.circle_box(left_c[0], left_c[1], left_r),
            self.circle_box(mid_c[0], mid_c[1], mid_r),
            self.circle_box(right_c[0], right_c[1], right_r),
        )
        base_rect = self.box(
            left_c[0],
            base_y - left_r * 0.95,
            right_c[0],
            base_y,
        )

        # Draw crisp perimeter outline first using slightly expanded shapes, then fill interior.
        pad = max(1, self.sw)
        for bx0, by0, bx1, by1 in (*lobes, base_rect):
            outer = (
                max(0, bx0 - pad),
                max(0, by0 - pad),
                min(self.size - 1, bx1 + pad),
                min(self.size - 1, by1 + pad),
            )
            if (bx0, by0, bx1, by1) == base_rect:
                self.draw.rectangle(outer, fill=int(outline_ink))
            else:
                self.draw.ellipse(outer, fill=int(outline_ink))

        for bx0, by0, bx1, by1 in lobes:
            self.draw.ellipse((bx0, by0, bx1, by1), fill=int(body_ink))
        self.draw.rectangle(base_rect, fill=int(body_ink))

        if stipple_ink is not None and stipple_ink != body_ink:
            mask = Image.new("1", (self.size, self.size), 0)
            md = ImageDraw.Draw(mask)
            for bx0, by0, bx1, by1 in lobes:
                md.ellipse((bx0, by0, bx1, by1), fill=1)
            md.rectangle(base_rect, fill=1)
            fill_stipple_mask(
                self.canvas,
                mask,
                (0, 0),
                stipple_ink,
                density=stipple_density,
                phase_x=self.phase_x,
                phase_y=self.phase_y,
            )


# ---------------------------------------------------------------------------
# 11 Weather Icons
# ---------------------------------------------------------------------------


def _draw_sun(c: _IconCtx) -> None:
    sun_fill = c.pick(Ink.YELLOW, c.accent)
    ray_primary = c.pick(Ink.RED, c.accent) if c.is_light_bg else sun_fill
    ray_secondary = c.fg if c.is_light_bg else sun_fill

    # 8 radial rays
    for i in range(8):
        angle = i * (math.pi / 4.0)
        p0 = c.p(0.50 + 0.32 * math.cos(angle), 0.50 + 0.32 * math.sin(angle))
        p1 = c.p(0.50 + 0.45 * math.cos(angle), 0.50 + 0.45 * math.sin(angle))
        ink = ray_primary if i % 2 == 0 else ray_secondary
        c.draw.line([p0, p1], fill=int(ink), width=max(1, c.sw))

    disc = c.circle_box(0.50, 0.50, 0.23)
    outline = c.fg if c.is_light_bg else sun_fill
    c.draw.ellipse(disc, fill=int(sun_fill), outline=int(outline), width=max(1, c.sw_thin))


def _draw_partly_cloudy(c: _IconCtx) -> None:
    sun_fill = c.pick(Ink.YELLOW, c.accent)
    ray_ink = c.pick(Ink.RED, c.fg) if c.is_light_bg else sun_fill
    sx, sy = 0.67, 0.31
    for deg in (-135, -90, -45, 0, 45):
        rad = math.radians(deg)
        p0 = c.p(sx + 0.21 * math.cos(rad), sy + 0.21 * math.sin(rad))
        p1 = c.p(sx + 0.30 * math.cos(rad), sy + 0.30 * math.sin(rad))
        c.draw.line([p0, p1], fill=int(ray_ink), width=max(1, c.sw_thin))

    sun_box = c.circle_box(sx, sy, 0.16)
    outline = c.fg if c.is_light_bg else sun_fill
    c.draw.ellipse(sun_box, fill=int(sun_fill), outline=int(outline), width=1)
    c.draw_cloud(0.45, 0.63, 0.72, 0.38, fill_ink=Ink.WHITE)


def _draw_cloud(c: _IconCtx) -> None:
    tint = c.pick(Ink.BLUE, c.fg)
    c.draw_cloud(
        0.50,
        0.55,
        0.80,
        0.44,
        fill_ink=Ink.WHITE,
        stipple_ink=tint if c.size >= 24 else None,
        stipple_density=1,
    )


def _draw_fog(c: _IconCtx) -> None:
    c.draw_cloud(0.50, 0.36, 0.72, 0.34, fill_ink=Ink.WHITE)
    blue = c.pick(Ink.BLUE, c.fg)
    bars = (
        (0.14, 0.67, 0.78, c.fg),
        (0.24, 0.78, 0.88, blue),
        (0.16, 0.89, 0.74, c.fg),
    )
    for x0, y, x1, ink in bars:
        c.draw.line([c.p(x0, y), c.p(x1, y)], fill=int(ink), width=max(1, c.sw))


def _draw_drizzle(c: _IconCtx) -> None:
    c.draw_cloud(0.50, 0.36, 0.76, 0.35, fill_ink=Ink.WHITE)
    drop_ink = c.pick(Ink.BLUE, c.accent)
    drops = ((0.28, 0.66), (0.46, 0.74), (0.64, 0.66), (0.76, 0.76))
    for dx, dy in drops:
        p0 = c.p(dx, dy)
        p1 = c.p(dx - 0.04, dy + 0.11)
        c.draw.line([p0, p1], fill=int(drop_ink), width=max(1, c.sw))


def _draw_rain(c: _IconCtx) -> None:
    c.draw_cloud(0.50, 0.34, 0.78, 0.35, fill_ink=Ink.WHITE)
    rain_ink = c.pick(Ink.BLUE, c.accent)
    for rx in (0.30, 0.50, 0.70):
        c.draw.line(
            [c.p(rx, 0.61), c.p(rx - 0.08, 0.88)],
            fill=int(rain_ink),
            width=max(2, c.sw),
        )


def _draw_heavy_rain(c: _IconCtx) -> None:
    cloud_tint = c.pick(Ink.BLUE, c.fg)
    c.draw_cloud(
        0.50,
        0.31,
        0.80,
        0.35,
        fill_ink=Ink.WHITE,
        stipple_ink=cloud_tint,
        stipple_density=2,
    )
    rain_ink = c.pick(Ink.BLUE, c.accent)
    streaks = (
        (0.24, 0.58, 0.16, 0.82),
        (0.40, 0.64, 0.31, 0.91),
        (0.56, 0.58, 0.48, 0.82),
        (0.72, 0.64, 0.63, 0.91),
        (0.84, 0.58, 0.76, 0.82),
    )
    for x0, y0, x1, y1 in streaks:
        c.draw.line([c.p(x0, y0), c.p(x1, y1)], fill=int(rain_ink), width=max(2, c.sw))


def _draw_snow(c: _IconCtx) -> None:
    c.draw_cloud(0.50, 0.34, 0.78, 0.34, fill_ink=Ink.WHITE)
    flake_ink = c.pick(Ink.BLUE, c.fg)
    centers = ((0.28, 0.74), (0.52, 0.84), (0.74, 0.73))
    r = 0.085
    for fx, fy in centers:
        c.draw.line(
            [c.p(fx - r, fy), c.p(fx + r, fy)], fill=int(flake_ink), width=max(1, c.sw_thin)
        )
        c.draw.line(
            [c.p(fx, fy - r), c.p(fx, fy + r)], fill=int(flake_ink), width=max(1, c.sw_thin)
        )
        d = r * 0.72
        c.draw.line(
            [c.p(fx - d, fy - d), c.p(fx + d, fy + d)],
            fill=int(flake_ink),
            width=max(1, c.sw_thin),
        )
        c.draw.line(
            [c.p(fx - d, fy + d), c.p(fx + d, fy - d)],
            fill=int(flake_ink),
            width=max(1, c.sw_thin),
        )


def _draw_thunderstorm(c: _IconCtx) -> None:
    cloud_tint = c.pick(Ink.BLUE, c.fg)
    c.draw_cloud(
        0.50,
        0.30,
        0.80,
        0.34,
        fill_ink=Ink.WHITE,
        stipple_ink=cloud_tint,
        stipple_density=2,
    )
    rain_ink = c.pick(Ink.BLUE, c.fg)
    c.draw.line([c.p(0.24, 0.62), c.p(0.18, 0.84)], fill=int(rain_ink), width=max(1, c.sw))
    c.draw.line([c.p(0.78, 0.62), c.p(0.72, 0.84)], fill=int(rain_ink), width=max(1, c.sw))

    bolt_fill = c.pick(Ink.YELLOW, c.accent)
    bolt_outline = c.pick(Ink.RED, c.fg) if c.is_light_bg else bolt_fill
    bolt_pts = [
        c.p(0.52, 0.45),
        c.p(0.36, 0.68),
        c.p(0.49, 0.68),
        c.p(0.41, 0.93),
        c.p(0.67, 0.61),
        c.p(0.53, 0.61),
        c.p(0.61, 0.45),
    ]
    c.draw.polygon(bolt_pts, fill=int(bolt_fill), outline=int(bolt_outline))


def _draw_wind(c: _IconCtx) -> None:
    blue = c.pick(Ink.BLUE, c.accent)
    w = max(2, c.sw)
    # Top ribbon curling up
    c.draw.line([c.p(0.12, 0.34), c.p(0.66, 0.34)], fill=int(blue), width=w)
    c.draw.arc(c.box(0.56, 0.16, 0.76, 0.34), start=180, end=90, fill=int(blue), width=w)
    # Middle longest ribbon curling up
    c.draw.line([c.p(0.08, 0.54), c.p(0.80, 0.54)], fill=int(c.fg), width=w)
    c.draw.arc(c.box(0.70, 0.34, 0.90, 0.54), start=180, end=90, fill=int(c.fg), width=w)
    # Bottom ribbon curling down
    c.draw.line([c.p(0.18, 0.72), c.p(0.62, 0.72)], fill=int(blue), width=w)
    c.draw.arc(c.box(0.52, 0.72, 0.72, 0.90), start=270, end=180, fill=int(blue), width=w)


def _draw_moon_clear(c: _IconCtx) -> None:
    moon_fill = c.pick(Ink.YELLOW, c.accent)
    rim = c.fg if c.is_light_bg else moon_fill
    # Outer moon disc + background cutout to form a crisp crescent.
    outer = c.circle_box(0.46, 0.52, 0.34)
    c.draw.ellipse(outer, fill=int(moon_fill), outline=int(rim), width=max(1, c.sw_thin))
    cut = c.circle_box(0.62, 0.42, 0.28)
    c.draw.ellipse(cut, fill=int(c.bg))
    if c.is_light_bg:
        # Subtle inner edge arc to keep crescent crisp on white paper.
        c.draw.arc(cut, start=105, end=250, fill=int(rim), width=1)

    star_ink = c.pick(Ink.BLUE, c.fg) if c.is_light_bg else moon_fill
    for sx, sy, sr in ((0.76, 0.22, 0.08), (0.84, 0.46, 0.06)):
        c.draw.line(
            [c.p(sx - sr, sy), c.p(sx + sr, sy)], fill=int(star_ink), width=max(1, c.sw_thin)
        )
        c.draw.line(
            [c.p(sx, sy - sr), c.p(sx, sy + sr)], fill=int(star_ink), width=max(1, c.sw_thin)
        )


# ---------------------------------------------------------------------------
# 15 UI Icons
# ---------------------------------------------------------------------------


def _draw_alert(c: _IconCtx) -> None:
    tri_fill = c.pick(Ink.YELLOW, c.pick(Ink.RED))
    outline = c.fg if c.is_light_bg else tri_fill
    pts = [c.p(0.50, 0.10), c.p(0.92, 0.88), c.p(0.08, 0.88)]
    c.draw.polygon(pts, fill=int(tri_fill), outline=int(outline))
    mark_ink = contrasting_ink(tri_fill)
    c.draw.line([c.p(0.50, 0.34), c.p(0.50, 0.62)], fill=int(mark_ink), width=max(2, c.sw))
    c.draw.ellipse(c.circle_box(0.50, 0.75, 0.05), fill=int(mark_ink))


def _draw_check(c: _IconCtx) -> None:
    check_ink = c.pick(Ink.GREEN, c.accent)
    pts = [c.p(0.16, 0.54), c.p(0.40, 0.78), c.p(0.86, 0.24)]
    c.draw.line(pts, fill=int(check_ink), width=max(2, int(round(c.size / 8))), joint="curve")


def _draw_clock(c: _IconCtx) -> None:
    c.draw.ellipse(c.box(0.10, 0.10, 0.90, 0.90), outline=int(c.fg), width=max(1, c.sw))
    # Cardinal ticks
    for p0, p1 in (
        (c.p(0.50, 0.15), c.p(0.50, 0.23)),
        (c.p(0.85, 0.50), c.p(0.77, 0.50)),
        (c.p(0.50, 0.85), c.p(0.50, 0.77)),
        (c.p(0.15, 0.50), c.p(0.23, 0.50)),
    ):
        c.draw.line([p0, p1], fill=int(c.fg), width=max(1, c.sw_thin))
    # Hands
    c.draw.line([c.p(0.50, 0.50), c.p(0.50, 0.27)], fill=int(c.fg), width=max(1, c.sw))
    c.draw.line([c.p(0.50, 0.50), c.p(0.70, 0.58)], fill=int(c.fg), width=max(1, c.sw))
    pivot = c.pick(Ink.RED, c.accent)
    c.draw.ellipse(c.circle_box(0.50, 0.50, 0.06), fill=int(pivot))


def _draw_calendar(c: _IconCtx) -> None:
    header_ink = c.pick(Ink.RED, c.accent)
    c.draw.rectangle(c.box(0.12, 0.22, 0.88, 0.42), fill=int(header_ink))
    c.draw.rounded_rectangle(
        c.box(0.12, 0.22, 0.88, 0.88),
        radius=max(1, c.size // 12),
        outline=int(c.fg),
        width=max(1, c.sw),
    )
    # Binding rings
    c.draw.line([c.p(0.32, 0.11), c.p(0.32, 0.28)], fill=int(c.fg), width=max(2, c.sw))
    c.draw.line([c.p(0.68, 0.11), c.p(0.68, 0.28)], fill=int(c.fg), width=max(2, c.sw))
    # 2x3 date cells
    for ry in (0.52, 0.70):
        for rx in (0.26, 0.48, 0.70):
            c.draw.rectangle(c.box(rx - 0.05, ry - 0.04, rx + 0.05, ry + 0.04), fill=int(c.fg))


def _draw_umbrella(c: _IconCtx) -> None:
    canopy_ink = c.pick(Ink.BLUE, c.accent)
    c.draw.pieslice(
        c.box(0.10, 0.14, 0.90, 0.86),
        start=180,
        end=360,
        fill=int(canopy_ink),
        outline=int(c.fg),
        width=max(1, c.sw_thin),
    )
    # Finial + shaft + J-hook
    c.draw.line([c.p(0.50, 0.08), c.p(0.50, 0.16)], fill=int(c.fg), width=max(1, c.sw))
    c.draw.line([c.p(0.50, 0.50), c.p(0.50, 0.82)], fill=int(c.fg), width=max(1, c.sw))
    c.draw.arc(
        c.box(0.50, 0.72, 0.68, 0.90),
        start=0,
        end=180,
        fill=int(c.fg),
        width=max(1, c.sw),
    )


def _draw_coffee(c: _IconCtx) -> None:
    steam_ink = c.pick(Ink.RED, c.accent)
    c.draw.line([c.p(0.34, 0.12), c.p(0.38, 0.26)], fill=int(steam_ink), width=max(1, c.sw_thin))
    c.draw.line([c.p(0.50, 0.12), c.p(0.54, 0.26)], fill=int(steam_ink), width=max(1, c.sw_thin))
    # Mug body
    c.draw.rounded_rectangle(
        c.box(0.16, 0.34, 0.68, 0.80),
        radius=max(1, c.size // 10),
        outline=int(c.fg),
        width=max(1, c.sw),
    )
    # Handle
    c.draw.arc(
        c.box(0.56, 0.42, 0.84, 0.68),
        start=270,
        end=90,
        fill=int(c.fg),
        width=max(1, c.sw),
    )
    # Saucer
    c.draw.line([c.p(0.10, 0.87), c.p(0.76, 0.87)], fill=int(c.fg), width=max(1, c.sw))


def _draw_bolt(c: _IconCtx) -> None:
    bolt_fill = c.pick(Ink.YELLOW, c.accent)
    outline = c.fg if c.is_light_bg else bolt_fill
    pts = [
        c.p(0.58, 0.08),
        c.p(0.20, 0.54),
        c.p(0.48, 0.54),
        c.p(0.38, 0.92),
        c.p(0.80, 0.44),
        c.p(0.52, 0.44),
    ]
    c.draw.polygon(pts, fill=int(bolt_fill), outline=int(outline))


def _draw_compass(c: _IconCtx) -> None:
    c.draw.ellipse(c.box(0.10, 0.10, 0.90, 0.90), outline=int(c.fg), width=max(1, c.sw))
    north_ink = c.pick(Ink.RED, c.accent)
    north_pts = [c.p(0.50, 0.20), c.p(0.61, 0.50), c.p(0.39, 0.50)]
    south_pts = [c.p(0.50, 0.80), c.p(0.61, 0.50), c.p(0.39, 0.50)]
    c.draw.polygon(north_pts, fill=int(north_ink), outline=int(c.fg))
    c.draw.polygon(south_pts, fill=int(c.fg))


def _draw_book(c: _IconCtx) -> None:
    left_page = [c.p(0.10, 0.22), c.p(0.49, 0.28), c.p(0.49, 0.82), c.p(0.10, 0.76)]
    right_page = [c.p(0.51, 0.28), c.p(0.90, 0.22), c.p(0.90, 0.76), c.p(0.51, 0.82)]
    c.draw.polygon(left_page, outline=int(c.fg))
    c.draw.polygon(right_page, outline=int(c.fg))
    c.draw.line([c.p(0.50, 0.26), c.p(0.50, 0.84)], fill=int(c.fg), width=max(1, c.sw))
    # Page lines + red ribbon bookmark
    c.draw.line([c.p(0.18, 0.42), c.p(0.42, 0.46)], fill=int(c.fg), width=1)
    c.draw.line([c.p(0.18, 0.58), c.p(0.42, 0.62)], fill=int(c.fg), width=1)
    ribbon = c.pick(Ink.RED, c.accent)
    c.draw.line([c.p(0.66, 0.25), c.p(0.66, 0.54)], fill=int(ribbon), width=max(2, c.sw))


def _draw_train(c: _IconCtx) -> None:
    c.draw.rounded_rectangle(
        c.box(0.22, 0.14, 0.78, 0.74),
        radius=max(2, c.size // 9),
        outline=int(c.fg),
        width=max(1, c.sw),
    )
    glass_ink = c.pick(Ink.BLUE, c.accent)
    c.draw.rectangle(c.box(0.29, 0.23, 0.71, 0.44), fill=int(glass_ink))
    light_ink = c.pick(Ink.YELLOW, c.fg)
    c.draw.ellipse(c.circle_box(0.35, 0.60, 0.06), fill=int(light_ink), outline=int(c.fg))
    c.draw.ellipse(c.circle_box(0.65, 0.60, 0.06), fill=int(light_ink), outline=int(c.fg))
    # Rails
    c.draw.line([c.p(0.30, 0.76), c.p(0.18, 0.92)], fill=int(c.fg), width=max(1, c.sw))
    c.draw.line([c.p(0.70, 0.76), c.p(0.82, 0.92)], fill=int(c.fg), width=max(1, c.sw))
    c.draw.line([c.p(0.24, 0.85), c.p(0.76, 0.85)], fill=int(c.fg), width=max(1, c.sw_thin))


def _draw_bike(c: _IconCtx) -> None:
    frame_ink = c.pick(c.accent, c.fg)
    # Wheels
    c.draw.ellipse(c.circle_box(0.26, 0.68, 0.16), outline=int(c.fg), width=max(1, c.sw))
    c.draw.ellipse(c.circle_box(0.74, 0.68, 0.16), outline=int(c.fg), width=max(1, c.sw))
    # Frame diamond
    c.draw.line(
        [c.p(0.26, 0.68), c.p(0.48, 0.68), c.p(0.64, 0.42), c.p(0.40, 0.42), c.p(0.26, 0.68)],
        fill=int(frame_ink),
        width=max(1, c.sw),
    )
    c.draw.line([c.p(0.48, 0.68), c.p(0.40, 0.34)], fill=int(frame_ink), width=max(1, c.sw))
    c.draw.line([c.p(0.74, 0.68), c.p(0.62, 0.32)], fill=int(frame_ink), width=max(1, c.sw))
    # Saddle + handlebars
    c.draw.line([c.p(0.33, 0.34), c.p(0.47, 0.34)], fill=int(c.fg), width=max(1, c.sw))
    c.draw.line([c.p(0.58, 0.32), c.p(0.70, 0.32)], fill=int(c.fg), width=max(1, c.sw))


def _draw_flame(c: _IconCtx) -> None:
    outer_ink = c.pick(Ink.RED, c.accent)
    inner_ink = c.pick(Ink.YELLOW, c.fg)
    outer_pts = [
        c.p(0.50, 0.08),
        c.p(0.74, 0.38),
        c.p(0.80, 0.66),
        c.p(0.66, 0.88),
        c.p(0.34, 0.88),
        c.p(0.20, 0.66),
        c.p(0.28, 0.40),
    ]
    c.draw.polygon(outer_pts, fill=int(outer_ink), outline=int(c.fg))
    inner_pts = [
        c.p(0.50, 0.42),
        c.p(0.64, 0.64),
        c.p(0.56, 0.82),
        c.p(0.44, 0.82),
        c.p(0.36, 0.64),
    ]
    c.draw.polygon(inner_pts, fill=int(inner_ink))


def _draw_spark(c: _IconCtx) -> None:
    star_fill = c.pick(Ink.YELLOW, c.accent)
    outline = c.fg if c.is_light_bg else star_fill
    pts = [
        c.p(0.50, 0.08),
        c.p(0.60, 0.40),
        c.p(0.92, 0.50),
        c.p(0.60, 0.60),
        c.p(0.50, 0.92),
        c.p(0.40, 0.60),
        c.p(0.08, 0.50),
        c.p(0.40, 0.40),
    ]
    c.draw.polygon(pts, fill=int(star_fill), outline=int(outline))
    # Small accent twinkle
    acc = c.pick(c.accent, c.fg)
    c.draw.line([c.p(0.74, 0.20), c.p(0.88, 0.20)], fill=int(acc), width=max(1, c.sw_thin))
    c.draw.line([c.p(0.81, 0.13), c.p(0.81, 0.27)], fill=int(acc), width=max(1, c.sw_thin))


def _draw_wifi(c: _IconCtx) -> None:
    dot_ink = c.pick(c.accent, c.fg)
    c.draw.ellipse(c.circle_box(0.50, 0.80, 0.07), fill=int(dot_ink))
    for radius, ink in ((0.24, dot_ink), (0.42, c.fg), (0.60, c.fg)):
        c.draw.arc(
            c.circle_box(0.50, 0.80, radius),
            start=225,
            end=315,
            fill=int(ink),
            width=max(2, c.sw),
        )


def _draw_pin(c: _IconCtx) -> None:
    pin_ink = c.pick(Ink.RED, c.accent)
    c.draw.polygon(
        [c.p(0.25, 0.46), c.p(0.75, 0.46), c.p(0.50, 0.92)],
        fill=int(pin_ink),
        outline=int(c.fg),
    )
    c.draw.ellipse(
        c.box(0.24, 0.12, 0.76, 0.64),
        fill=int(pin_ink),
        outline=int(c.fg),
        width=max(1, c.sw_thin),
    )
    c.draw.ellipse(
        c.box(0.40, 0.28, 0.60, 0.48),
        fill=int(c.bg),
        outline=int(c.fg),
        width=1,
    )


def _draw_fallback(c: _IconCtx) -> None:
    c.draw.ellipse(c.box(0.12, 0.12, 0.88, 0.88), outline=int(c.fg), width=max(1, c.sw))
    pts = [c.p(0.50, 0.24), c.p(0.76, 0.50), c.p(0.50, 0.76), c.p(0.24, 0.50)]
    c.draw.polygon(pts, fill=int(c.pick(c.accent, c.fg)))


_ICON_DRAWERS: dict[str, Callable[[_IconCtx], None]] = {
    # 11 Weather icons
    "sun": _draw_sun,
    "partly_cloudy": _draw_partly_cloudy,
    "cloud": _draw_cloud,
    "fog": _draw_fog,
    "drizzle": _draw_drizzle,
    "rain": _draw_rain,
    "heavy_rain": _draw_heavy_rain,
    "snow": _draw_snow,
    "thunderstorm": _draw_thunderstorm,
    "wind": _draw_wind,
    "moon_clear": _draw_moon_clear,
    # 15 UI icons
    "alert": _draw_alert,
    "check": _draw_check,
    "clock": _draw_clock,
    "calendar": _draw_calendar,
    "umbrella": _draw_umbrella,
    "coffee": _draw_coffee,
    "bolt": _draw_bolt,
    "compass": _draw_compass,
    "book": _draw_book,
    "train": _draw_train,
    "bike": _draw_bike,
    "flame": _draw_flame,
    "spark": _draw_spark,
    "wifi": _draw_wifi,
    "pin": _draw_pin,
}


def draw_icon(
    img: Image.Image,
    name: IconName | str,
    x: int,
    y: int,
    size: int,
    *,
    fg: Ink,
    bg: Ink,
    accent: Ink,
    phase_x: int = 0,
    phase_y: int = 0,
) -> None:
    """Draw a crisp multi-ink procedural icon strictly clipped to ``(x, y, size, size)``."""
    if size < 6 or img.width <= 0 or img.height <= 0:
        return

    # Compute intersection with target image so zero pixels can ever bleed out of bounds.
    ix0 = max(0, x)
    iy0 = max(0, y)
    ix1 = min(img.width, x + size)
    iy1 = min(img.height, y + size)
    if ix1 <= ix0 or iy1 <= iy0:
        return

    full_inside = ix0 == x and iy0 == y and ix1 == x + size and iy1 == y + size
    if full_inside:
        sub = img.crop((x, y, x + size, y + size))
    else:
        sub = Image.new("P", (size, size), color=int(bg))
        sub.putpalette(DESATURATED_PALETTE_FLAT)
        patch = img.crop((ix0, iy0, ix1, iy1))
        sub.paste(patch, (ix0 - x, iy0 - y))

    safe_fg = fg if fg != bg else contrasting_ink(bg)
    ctx = _IconCtx(
        canvas=sub,
        size=size,
        fg=safe_fg,
        bg=bg,
        accent=accent,
        phase_x=phase_x + x,
        phase_y=phase_y + y,
    )
    drawer = _ICON_DRAWERS.get(str(name), _draw_fallback)
    drawer(ctx)

    if full_inside:
        img.paste(sub, (x, y))
    else:
        clipped = sub.crop((ix0 - x, iy0 - y, ix1 - x, iy1 - y))
        img.paste(clipped, (ix0, iy0))
