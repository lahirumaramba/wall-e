"""Crisp Spectra 6 19-component rasterizer emitting hw, calibrated preview, and debug frames."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, ImageDraw

from genui.config import (
    DEFAULT_DISPLAY_PROFILE,
    DISPLAY_PROFILES,
    DisplayProfile,
    get_display_profile,
)
from genui.renderer.fonts import (
    draw_crisp_text,
    font_for_variant,
    get_font,
    line_height,
    measure_text,
    scale_font_size,
    scale_px,
    truncate_line,
    wrap_text,
)
from genui.renderer.icons import draw_icon
from genui.renderer.layout import (
    LayoutResult,
    LayoutTrace,
    Rect,
    card_badge_font,
    card_title_font,
    checklist_metrics,
    compute_card_chrome,
    kv_metrics,
    list_title_height,
    sanitize_document_tree,
    solve_layout,
    timeline_event_height,
)
from genui.renderer.palette import (
    TOKEN_TO_INK,
    Ink,
    contrasting_ink,
    ensure_visible_ink,
    fill_stipple_mask,
    fill_stipple_rect,
    hw_to_preview,
    new_hw_canvas,
    resolve_ink,
    resolve_solid_ink,
)
from genui.renderer.qr import draw_qr_in_rect
from genui.schema.catalog import (
    CONTAINER_TYPES,
    EDITORIAL_TYPES,
    BadgeComponent,
    BannerComponent,
    BarChartComponent,
    CardComponent,
    ChecklistComponent,
    ColumnComponent,
    Component,
    DividerComponent,
    GridComponent,
    HeaderComponent,
    KeyValueListComponent,
    KpiMetricComponent,
    ProgressBarComponent,
    QrCodeComponent,
    QuoteComponent,
    RowComponent,
    SparklineComponent,
    SurfaceDocument,
    TextComponent,
    ThemeSpec,
    TimelineComponent,
    WeatherHeroComponent,
)


@dataclass
class RenderedFrame:
    """Dual-output Spectra 6 rendered frame plus optional wireframe debug overlay."""

    hw_image: Image.Image
    preview_image: Image.Image
    debug_image: Image.Image | None
    trace: LayoutTrace


def _safe_box(x: int, y: int, w: int, h: int) -> tuple[int, int, int, int] | None:
    """Convert ``(x, y, w, h)`` to inclusive Pillow ``(x0, y0, x1, y1)`` or ``None`` if empty."""
    if w <= 0 or h <= 0:
        return None
    return (x, y, x + w - 1, y + h - 1)


def _new_draw(img: Image.Image) -> ImageDraw.ImageDraw:
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"
    return draw


def _fmt_num(val: float) -> str:
    """Compact human-readable numeric label for charts."""
    if not math.isfinite(val):
        return "0"
    abs_v = abs(val)
    if abs_v >= 1e12:
        return f"{val:.1e}"
    if abs_v >= 1_000_000:
        return f"{val / 1_000_000:.1f}M"
    if abs_v >= 10_000:
        return f"{val / 1_000:.0f}k"
    if abs_v >= 1_000:
        return f"{val / 1_000:.1f}k"
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.1f}"


def _card_radius(theme: ThemeSpec, scale: float) -> int:
    if theme.style == "swiss_grid":
        return 0
    if theme.style == "poster":
        return scale_px(4, scale)
    return scale_px(6, scale)


def _safe_accent_text_ink(accent_ink: Ink, bg_ink: Ink) -> Ink:
    """Guard against low-contrast yellow small text on white paper."""
    if accent_ink == bg_ink:
        return contrasting_ink(bg_ink)
    if accent_ink == Ink.YELLOW and bg_ink == Ink.WHITE:
        return Ink.BLACK
    return accent_ink


def _paint_clipped(
    canvas: Image.Image,
    rect: Rect,
    callback: Callable[[Image.Image, Rect, int, int], None],
) -> None:
    """Strictly clip all component drawing operations to ``rect`` via crop -> draw -> paste."""
    x0 = max(0, rect.x)
    y0 = max(0, rect.y)
    x1 = min(canvas.width, rect.right)
    y1 = min(canvas.height, rect.bottom)
    if x1 <= x0 or y1 <= y0:
        return

    sub = canvas.crop((x0, y0, x1, y1))
    local_rect = Rect(x=rect.x - x0, y=rect.y - y0, w=sub.width, h=sub.height)
    callback(sub, local_rect, x0, y0)
    canvas.paste(sub, (x0, y0))


# ---------------------------------------------------------------------------
# Component Painters (All 19 Primitives)
# ---------------------------------------------------------------------------


def _paint_box_container(
    sub: Image.Image,
    comp: ColumnComponent | RowComponent,
    theme: ThemeSpec,
    scale: float,
    inherited_bg: Ink,
    px: int,
    py: int,
) -> Ink:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    full = _safe_box(0, 0, w, h)
    eff_bg = inherited_bg

    if comp.bg is not None and full is not None:
        bg_ink, is_stippled = resolve_ink(comp.bg, theme, inherited_bg)
        if is_stippled:
            fill_stipple_rect(sub, full, bg_ink, density=1, phase_x=px, phase_y=py)
        else:
            draw.rectangle(full, fill=int(bg_ink))
            eff_bg = bg_ink

    if comp.border > 0 and full is not None:
        bw = min(scale_px(comp.border, scale, min_px=1), min(w // 2, h // 2))
        if bw > 0:
            raw_b, b_stippled = resolve_ink(
                comp.border_color if comp.border_color is not None else theme.border_ink,
                theme,
                eff_bg,
            )
            b_ink = ensure_visible_ink(raw_b, eff_bg) if not b_stippled else raw_b
            draw.rectangle(full, outline=int(b_ink), width=bw)

    return eff_bg


def _paint_card(
    sub: Image.Image,
    comp: CardComponent,
    theme: ThemeSpec,
    scale: float,
    inherited_bg: Ink,
    px: int,
    py: int,
) -> Ink:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    full = _safe_box(0, 0, w, h)
    if full is None:
        return inherited_bg

    radius = min(_card_radius(theme, scale), min(w, h) // 4)
    card_mask: Image.Image | None = None

    def _get_card_mask() -> Image.Image:
        nonlocal card_mask
        if card_mask is None:
            card_mask = Image.new("1", (w, h), 0)
            ImageDraw.Draw(card_mask).rounded_rectangle(full, radius=radius, fill=1)
        return card_mask

    def _fill_clipped_box(box: tuple[int, int, int, int], ink: Ink) -> None:
        if radius > 0:
            x0, y0, x1, y1 = box
            crop_box = (x0, y0, x1 + 1, y1 + 1)
            sub.paste(int(ink), crop_box, _get_card_mask().crop(crop_box))
        else:
            draw.rectangle(box, fill=int(ink))

    card_ink, card_stippled = resolve_ink(comp.bg, theme, inherited_bg)
    if card_stippled:
        draw.rounded_rectangle(full, radius=radius, fill=int(inherited_bg))
        fill_stipple_mask(
            sub, _get_card_mask(), (0, 0), card_ink, density=1, phase_x=px, phase_y=py
        )
        eff_bg = inherited_bg
    else:
        draw.rounded_rectangle(full, radius=radius, fill=int(card_ink))
        eff_bg = card_ink

    accent_ink = resolve_solid_ink(
        comp.accent if comp.accent is not None else theme.accent,
        theme,
        eff_bg,
    )
    border_ink = ensure_visible_ink(
        resolve_solid_ink(theme.border_ink, theme, inherited_bg),
        inherited_bg,
    )

    local_rect = Rect(x=0, y=0, w=w, h=h)
    chrome = compute_card_chrome(comp, local_rect, theme, scale)

    # Poster style top accent stripe when header is not filled
    if theme.style == "poster" and not comp.header_filled and h >= 4:
        stripe_h = min(scale_px(3, scale), h)
        stripe_ink = ensure_visible_ink(accent_ink, eff_bg)
        stripe_box = _safe_box(
            chrome.framed_rect.x, chrome.framed_rect.y, chrome.framed_rect.w, stripe_h
        )
        if stripe_box is not None:
            _fill_clipped_box(stripe_box, stripe_ink)

    # Header bar
    if chrome.header_h > 0 and chrome.header_rect.w > 0:
        hr = chrome.header_rect
        hb = _safe_box(hr.x, hr.y, hr.w, hr.h)
        if comp.header_filled and hb is not None:
            hdr_bg = ensure_visible_ink(accent_ink, eff_bg)
            _fill_clipped_box(hb, hdr_bg)
            title_ink = contrasting_ink(hdr_bg)
            badge_bg = contrasting_ink(hdr_bg)
            badge_fg = hdr_bg
        else:
            hdr_bg = eff_bg
            title_ink = _safe_accent_text_ink(accent_ink, eff_bg)
            badge_bg = ensure_visible_ink(accent_ink, eff_bg)
            badge_fg = contrasting_ink(badge_bg)
            # Crisp bottom separator rule under card header
            rule_y = hr.bottom - 1
            if hr.w > 0 and 0 <= rule_y < h:
                rule_ink = accent_ink if accent_ink != eff_bg else border_ink
                draw.line([(hr.x, rule_y), (hr.right - 1, rule_y)], fill=int(rule_ink), width=1)

        t_font, _, _ = card_title_font(theme, scale)
        b_font, _, b_lh = card_badge_font(scale)

        badge_reserve = 0
        if comp.badge:
            b_pad_x = scale_px(6, scale)
            b_pad_y = scale_px(2, scale)
            bw_text, _ = measure_text(comp.badge, b_font)
            pill_w = min(hr.w // 2, bw_text + 2 * b_pad_x)
            pill_h = min(hr.h - 2, b_lh + 2 * b_pad_y)
            if pill_w > 4 and pill_h > 4:
                pill_x = hr.right - chrome.pad_x - pill_w
                pill_y = hr.y + max(0, (hr.h - pill_h) // 2)
                pbox = _safe_box(pill_x, pill_y, pill_w, pill_h)
                if pbox is not None:
                    prad = 2 if theme.style == "swiss_grid" else pill_h // 2
                    draw.rounded_rectangle(pbox, radius=prad, fill=int(badge_bg))
                    b_txt, _ = truncate_line(comp.badge, b_font, max(0, pill_w - 2 * b_pad_x))
                    _, bth = measure_text(b_txt, b_font)
                    draw_crisp_text(
                        sub,
                        (pill_x + b_pad_x, pill_y + max(0, (pill_h - bth) // 2)),
                        b_txt,
                        b_font,
                        badge_fg,
                    )
                    badge_reserve = pill_w + scale_px(6, scale)

        if comp.title:
            avail_tw = max(0, hr.w - 2 * chrome.pad_x - badge_reserve)
            title_txt, _ = truncate_line(comp.title, t_font, avail_tw)
            _, tth = measure_text(title_txt, t_font)
            ty = hr.y + max(0, (hr.h - tth) // 2)
            draw_crisp_text(sub, (hr.x + chrome.pad_x, ty), title_txt, t_font, title_ink)

    # Outer border drawn last so header fill never covers corners.
    if chrome.border_px > 0:
        draw.rounded_rectangle(full, radius=radius, outline=int(border_ink), width=chrome.border_px)

    return eff_bg


def _paint_header(
    sub: Image.Image,
    comp: HeaderComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    fg = contrasting_ink(bg)
    accent_ink = _safe_accent_text_ink(
        resolve_solid_ink(comp.accent if comp.accent is not None else theme.accent, theme, bg),
        bg,
    )
    border_ink = ensure_visible_ink(resolve_solid_ink(theme.border_ink, theme, bg), bg)

    title_font, _, title_lh = font_for_variant("h1", theme, scale)
    kicker_font = get_font("sans", "bold", scale_font_size(10, scale, min_px=8))
    kicker_lh = line_height(kicker_font, 1.15)
    sub_font, _, sub_lh = font_for_variant("caption", theme, scale)
    right_font = get_font("mono", "regular", scale_font_size(11, scale, min_px=8))

    rule_h = scale_px(5, scale) if comp.show_rule else 0
    content_bottom = max(0, h - rule_h)
    y = 0

    kicker_drawn = bool(comp.kicker and y + kicker_lh <= content_bottom)

    right_w = 0
    if comp.right_text:
        rt_txt, _ = truncate_line(comp.right_text, right_font, max(0, w // 2))
        rw, rth = measure_text(rt_txt, right_font)
        right_w = rw + scale_px(8, scale)
        ry = y if kicker_drawn else max(0, (min(title_lh, content_bottom) - rth) // 2)
        draw_crisp_text(
            sub,
            (0, ry),
            rt_txt,
            right_font,
            accent_ink,
            align="right",
            box_width=w,
        )

    if kicker_drawn and comp.kicker:
        k_txt, _ = truncate_line(comp.kicker.upper(), kicker_font, max(0, w - right_w))
        draw_crisp_text(sub, (0, y), k_txt, kicker_font, accent_ink)
        y += kicker_lh + scale_px(2, scale)

    title_avail_w = max(0, w - (right_w if not kicker_drawn else 0))
    title_max_lines = max(1, min(2, max(1, (content_bottom - y) // max(1, title_lh))))
    t_lines, _ = wrap_text(comp.title, title_font, title_avail_w, max_lines=title_max_lines)
    for line in t_lines:
        if y >= content_bottom:
            break
        draw_crisp_text(sub, (0, y), line, title_font, fg)
        y += title_lh

    if comp.subtitle and y + sub_lh <= content_bottom:
        sub_max = max(1, min(2, (content_bottom - y) // max(1, sub_lh)))
        s_lines, _ = wrap_text(comp.subtitle, sub_font, w, max_lines=sub_max)
        for line in s_lines:
            if y >= content_bottom:
                break
            draw_crisp_text(
                sub,
                (0, y),
                line,
                sub_font,
                fg,
                phase_x=px,
                phase_y=py,
            )
            y += sub_lh

    if comp.show_rule and h >= 2:
        ry = h - 1
        if theme.style == "editorial" and h >= 5:
            thick = max(2, scale_px(2, scale))
            top_bar = _safe_box(0, max(0, ry - thick - 1), w, thick)
            if top_bar is not None:
                draw.rectangle(top_bar, fill=int(accent_ink))
            draw.line([(0, ry), (w - 1, ry)], fill=int(border_ink), width=1)
        elif theme.style == "poster":
            thick = min(h, max(3, scale_px(3, scale)))
            bar = _safe_box(0, h - thick, w, thick)
            if bar is not None:
                draw.rectangle(bar, fill=int(accent_ink))
        else:
            thick = min(h, max(2, scale_px(2, scale)))
            bar = _safe_box(0, h - thick, w, thick)
            if bar is not None:
                draw.rectangle(bar, fill=int(border_ink))


def _paint_text(
    sub: Image.Image,
    comp: TextComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    fg_ink, is_stippled = resolve_ink(comp.color, theme, bg)
    # Never stipple thin body/caption/mono text on 1-bit e-ink; keep letters razor-sharp.
    if is_stippled and comp.variant not in ("display", "h1"):
        is_stippled = False
    if not is_stippled:
        fg_ink = ensure_visible_ink(fg_ink, bg)

    font, _, lh = font_for_variant(comp.variant, theme, scale)
    fit_lines = max(1, min(comp.max_lines, max(1, h // max(1, lh))))
    lines, _ = wrap_text(comp.content, font, w, max_lines=fit_lines)
    for i, line in enumerate(lines):
        ly = i * lh
        if ly >= h:
            break
        draw_crisp_text(
            sub,
            (0, ly),
            line,
            font,
            fg_ink,
            align=comp.align,
            box_width=w,
            stippled=is_stippled,
            phase_x=px,
            phase_y=py,
        )


def _paint_badge(
    sub: Image.Image,
    comp: BadgeComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    full = _safe_box(0, 0, w, h)
    if full is None:
        return

    pill_bg, bg_stippled = resolve_ink(comp.bg, theme, bg)
    eff_pill_bg = bg if bg_stippled else pill_bg

    if comp.fg is not None:
        pill_fg, fg_stippled = resolve_ink(comp.fg, theme, eff_pill_bg)
        if not fg_stippled:
            pill_fg = ensure_visible_ink(pill_fg, eff_pill_bg)
    else:
        pill_fg = contrasting_ink(eff_pill_bg)
        fg_stippled = False

    if theme.style == "swiss_grid":
        radius = min(2, h // 2)
    elif theme.style == "poster":
        radius = min(scale_px(4, scale), h // 2)
    else:
        radius = h // 2

    if bg_stippled:
        draw.rounded_rectangle(full, radius=radius, fill=int(bg))
        mask = Image.new("1", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle(full, radius=radius, fill=1)
        fill_stipple_mask(sub, mask, (0, 0), pill_bg, density=1, phase_x=px, phase_y=py)
        draw.rounded_rectangle(full, radius=radius, outline=int(contrasting_ink(bg)), width=1)
    else:
        outline_ink = pill_fg if pill_bg == bg else None
        draw.rounded_rectangle(
            full,
            radius=radius,
            fill=int(pill_bg),
            outline=int(outline_ink) if outline_ink is not None else None,
            width=1 if outline_ink is not None else 0,
        )

    pad_x = min(scale_px(8, scale), max(1, w // 6))
    cx = pad_x
    if comp.icon:
        icon_sz = min(h - 4, scale_px(13, scale))
        if icon_sz >= 6 and cx + icon_sz < w:
            draw_icon(
                sub,
                comp.icon,
                cx,
                max(0, (h - icon_sz) // 2),
                icon_sz,
                fg=pill_fg,
                bg=eff_pill_bg,
                accent=pill_fg,
                phase_x=px,
                phase_y=py,
            )
            cx += icon_sz + scale_px(4, scale)

    font = get_font("sans", "bold", scale_font_size(11, scale, min_px=8))
    avail_w = max(0, w - cx - pad_x)
    label_txt, _ = truncate_line(comp.label, font, avail_w)
    _, th = measure_text(label_txt, font)
    draw_crisp_text(
        sub,
        (cx, max(0, (h - th) // 2)),
        label_txt,
        font,
        pill_fg,
        phase_x=px,
        phase_y=py,
    )


def _paint_banner(
    sub: Image.Image,
    comp: BannerComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)

    severity_map: dict[str, tuple[Ink, Ink, Ink]] = {
        "info": (Ink.BLUE, Ink.WHITE, Ink.BLUE),
        "success": (Ink.GREEN, Ink.WHITE, Ink.GREEN),
        "warn": (Ink.YELLOW, Ink.BLACK, Ink.BLACK),
        "alert": (Ink.RED, Ink.WHITE, Ink.RED),
    }
    fill_ink, fg_ink, border_ink = severity_map.get(comp.severity, severity_map["info"])
    if fill_ink == bg:
        border_ink = contrasting_ink(bg)

    pad_x = min(scale_px(10, scale), max(2, w // 10))
    pad_y = min(scale_px(8, scale), max(1, h // 6))
    icon_sz = min(max(0, h - 2 * pad_y), scale_px(22, scale)) if comp.icon else 0
    tx = pad_x + (icon_sz + scale_px(8, scale) if icon_sz >= 8 and pad_x + icon_sz < w else 0)
    text_w = max(0, w - tx - pad_x)

    title_font = get_font("sans", "bold", scale_font_size(15, scale, min_px=9))
    title_lh = line_height(title_font, 1.18)
    detail_font = get_font("sans", "regular", scale_font_size(12, scale, min_px=8))
    detail_lh = line_height(detail_font, 1.18)
    detail_gap = scale_px(3, scale)

    t_lines, _ = wrap_text(comp.title, title_font, text_w, max_lines=2)
    d_lines: list[str] = []
    if comp.detail:
        d_lines, _ = wrap_text(comp.detail, detail_font, text_w, max_lines=2)

    text_block_h = len(t_lines) * title_lh + (
        detail_gap + len(d_lines) * detail_lh if d_lines else 0
    )
    content_h = max(text_block_h, icon_sz if icon_sz >= 8 else 0)
    banner_h = min(h, max(min(h, scale_px(34, scale)), content_h + 2 * pad_y))
    box = _safe_box(0, 0, w, banner_h)
    if box is None:
        return

    radius = 0 if theme.style == "swiss_grid" else min(scale_px(5, scale), min(w, banner_h) // 4)
    bw = scale_px(2, scale) if (comp.severity == "warn" or fill_ink == bg) else 1
    draw.rounded_rectangle(
        box, radius=radius, fill=int(fill_ink), outline=int(border_ink), width=bw
    )

    if comp.icon and icon_sz >= 8 and pad_x + icon_sz < w:
        draw_icon(
            sub,
            comp.icon,
            pad_x,
            max(0, (banner_h - icon_sz) // 2),
            icon_sz,
            fg=fg_ink,
            bg=fill_ink,
            accent=fg_ink,
            phase_x=px,
            phase_y=py,
        )

    y = max(pad_y, (banner_h - text_block_h) // 2)
    for line in t_lines:
        if y >= banner_h - pad_y:
            break
        draw_crisp_text(sub, (tx, y), line, title_font, fg_ink)
        y += title_lh

    if d_lines and y + detail_gap + detail_lh <= banner_h:
        y += detail_gap
        for line in d_lines:
            if y >= banner_h:
                break
            draw_crisp_text(sub, (tx, y), line, detail_font, fg_ink)
            y += detail_lh


def _paint_quote(
    sub: Image.Image,
    comp: QuoteComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    bar_ink, bar_stippled = resolve_ink(comp.accent, theme, bg)
    if not bar_stippled:
        bar_ink = ensure_visible_ink(bar_ink, bg)

    bar_w = min(scale_px(4, scale), max(1, w // 8))
    bar_box = _safe_box(0, 0, bar_w, h)
    if bar_box is not None:
        if bar_stippled:
            fill_stipple_rect(sub, bar_box, bar_ink, density=2, phase_x=px, phase_y=py)
        else:
            draw.rectangle(bar_box, fill=int(bar_ink))

    tx = bar_w + scale_px(10, scale)
    text_w = max(0, w - tx)
    if text_w <= 0:
        return

    q_family = "serif" if theme.style == "editorial" else "sans"
    q_font = get_font(q_family, "regular", scale_font_size(15, scale, min_px=9))
    q_lh = line_height(q_font, 1.26)
    attr_font = get_font("sans", "bold", scale_font_size(11, scale, min_px=8))
    attr_lh = line_height(attr_font, 1.2)

    pad_y = scale_px(4, scale)
    attr_reserve = (scale_px(4, scale) + attr_lh) if comp.attribution else 0
    avail_q_h = max(q_lh, h - 2 * pad_y - attr_reserve)
    max_q_lines = max(1, avail_q_h // max(1, q_lh))

    q_lines, _ = wrap_text(comp.text, q_font, text_w, max_lines=max_q_lines)
    fg = contrasting_ink(bg)
    y = pad_y
    for line in q_lines:
        if y >= h:
            break
        draw_crisp_text(sub, (tx, y), line, q_font, fg)
        y += q_lh

    if comp.attribution and y < h:
        y += scale_px(4, scale)
        attr_txt, _ = truncate_line(f"— {comp.attribution}", attr_font, text_w)
        attr_ink = _safe_accent_text_ink(bar_ink, bg)
        draw_crisp_text(
            sub,
            (tx, y),
            attr_txt,
            attr_font,
            attr_ink,
            stippled=bar_stippled,
            phase_x=px,
            phase_y=py,
        )


def _paint_divider(
    sub: Image.Image,
    comp: DividerComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    ink, is_stippled = resolve_ink(comp.color, theme, bg)
    if not is_stippled:
        ink = ensure_visible_ink(ink, bg)

    dash = scale_px(6, scale)
    gap = scale_px(4, scale)

    if comp.orientation == "horizontal":
        thick = max(1, min(scale_px(comp.thickness, scale), h))
        cy = (h - thick) // 2
        if comp.dashed:
            x = 0
            while x < w:
                seg_w = min(dash, w - x)
                box = _safe_box(x, cy, seg_w, thick)
                if box is not None:
                    draw.rectangle(box, fill=int(ink))
                x += dash + gap
        else:
            box = _safe_box(0, cy, w, thick)
            if box is not None:
                if is_stippled:
                    fill_stipple_rect(sub, box, ink, density=2, phase_x=px, phase_y=py)
                else:
                    draw.rectangle(box, fill=int(ink))
    else:
        thick = max(1, min(scale_px(comp.thickness, scale), w))
        cx = (w - thick) // 2
        if comp.dashed:
            y = 0
            while y < h:
                seg_h = min(dash, h - y)
                box = _safe_box(cx, y, thick, seg_h)
                if box is not None:
                    draw.rectangle(box, fill=int(ink))
                y += dash + gap
        else:
            box = _safe_box(cx, 0, thick, h)
            if box is not None:
                if is_stippled:
                    fill_stipple_rect(sub, box, ink, density=2, phase_x=px, phase_y=py)
                else:
                    draw.rectangle(box, fill=int(ink))


def _paint_kpi_metric(
    sub: Image.Image,
    comp: KpiMetricComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    fg = contrasting_ink(bg)
    accent_ink = resolve_solid_ink(theme.accent, theme, bg)

    label_font = get_font("sans", "bold", scale_font_size(11, scale, min_px=8))
    label_lh = line_height(label_font, 1.15)

    # Top row: optional icon + uppercase label
    lx = 0
    if comp.icon:
        icon_sz = min(label_lh, scale_px(13, scale))
        if icon_sz >= 6:
            draw_icon(
                sub,
                comp.icon,
                0,
                max(0, (label_lh - icon_sz) // 2),
                icon_sz,
                fg=fg,
                bg=bg,
                accent=accent_ink,
                phase_x=px,
                phase_y=py,
            )
            lx = icon_sz + scale_px(4, scale)

    lbl_txt, _ = truncate_line(comp.label.upper(), label_font, max(0, w - lx))
    draw_crisp_text(
        sub,
        (lx, 0),
        lbl_txt,
        label_font,
        fg,
        phase_x=px,
        phase_y=py,
    )
    y = label_lh + scale_px(2, scale)
    if y >= h:
        return

    # Auto-step down hero value font size if value + unit overflows width or height
    unit_font = get_font("sans", "regular", scale_font_size(14, scale, min_px=9))
    unit_w = (measure_text(comp.unit, unit_font)[0] + scale_px(4, scale)) if comp.unit else 0
    delta_font = get_font("sans", "bold", scale_font_size(11, scale, min_px=8))
    delta_reserve = (line_height(delta_font, 1.15) + scale_px(2, scale)) if comp.delta else 0

    chosen_val_font = get_font("sans", "bold", scale_font_size(14, scale, min_px=9))
    for base_sz in (36, 30, 24, 18, 14):
        cand = get_font("sans", "bold", scale_font_size(base_sz, scale, min_px=9))
        cand_lh = line_height(cand, 1.10)
        if measure_text(comp.value, cand)[0] + unit_w <= w and y + cand_lh + delta_reserve <= h + 2:
            chosen_val_font = cand
            break

    val_ink, val_stippled = resolve_ink(comp.value_color, theme, bg)
    val_ink = ensure_visible_ink(val_ink, bg)

    val_txt, _ = truncate_line(comp.value, chosen_val_font, max(0, w - unit_w))
    vw, vh = measure_text(val_txt, chosen_val_font)
    val_lh = line_height(chosen_val_font, 1.10)
    draw_crisp_text(
        sub,
        (0, y),
        val_txt,
        chosen_val_font,
        val_ink,
        phase_x=px,
        phase_y=py,
    )

    if comp.unit and vw + scale_px(4, scale) < w:
        _, uh = measure_text(comp.unit, unit_font)
        uy = y + max(0, vh - uh - scale_px(2, scale))
        u_txt, _ = truncate_line(comp.unit, unit_font, max(0, w - vw - scale_px(4, scale)))
        draw_crisp_text(sub, (vw + scale_px(4, scale), uy), u_txt, unit_font, fg)

    y += val_lh + scale_px(2, scale)
    if comp.delta and y < h:
        if comp.delta_tone == "positive":
            d_ink = ensure_visible_ink(Ink.GREEN, bg)
        elif comp.delta_tone == "negative":
            d_ink = ensure_visible_ink(Ink.RED, bg)
        else:
            d_ink = _safe_accent_text_ink(accent_ink, bg)
        d_txt, _ = truncate_line(comp.delta, delta_font, w)
        draw_crisp_text(
            sub,
            (0, y),
            d_txt,
            delta_font,
            d_ink,
            phase_x=px,
            phase_y=py,
        )


def _paint_weather_hero(
    sub: Image.Image,
    comp: WeatherHeroComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    fg = contrasting_ink(bg)
    accent_ink = _safe_accent_text_ink(
        resolve_solid_ink(comp.accent if comp.accent is not None else theme.accent, theme, bg),
        bg,
    )

    icon_sz = min(h - 2, max(scale_px(40, scale), int(w * 0.28)), scale_px(96, scale))
    icon_sz = min(icon_sz, max(6, w // 2))
    icon_y = max(0, (h - icon_sz) // 2)
    draw_icon(
        sub,
        comp.icon,
        0,
        icon_y,
        icon_sz,
        fg=fg,
        bg=bg,
        accent=accent_ink,
        phase_x=px,
        phase_y=py,
    )

    rx = icon_sz + scale_px(12, scale)
    rw = max(0, w - rx)
    if rw <= 0:
        return

    meta_font = get_font("sans", "regular", scale_font_size(12, scale, min_px=8))
    meta_bold = get_font("sans", "bold", scale_font_size(11, scale, min_px=8))
    meta_lh = line_height(meta_font, 1.18)
    cond_font = get_font("sans", "bold", scale_font_size(15, scale, min_px=10))
    cond_lh = line_height(cond_font, 1.18)

    y = 0
    if comp.location and y + meta_lh <= h:
        loc_txt, _ = truncate_line(comp.location.upper(), meta_bold, rw)
        draw_crisp_text(sub, (rx, y), loc_txt, meta_bold, accent_ink)
        y += meta_lh + scale_px(2, scale)

    # Auto-fit temperature font
    temp_font = get_font("sans", "bold", scale_font_size(20, scale, min_px=12))
    for base_sz in (38, 30, 24, 20):
        cand = get_font("sans", "bold", scale_font_size(base_sz, scale, min_px=12))
        if measure_text(comp.temp, cand)[0] <= rw:
            temp_font = cand
            break
    temp_lh = line_height(temp_font, 1.08)
    t_txt, _ = truncate_line(comp.temp, temp_font, rw)
    draw_crisp_text(sub, (rx, y), t_txt, temp_font, fg)
    y += temp_lh

    if y < h:
        c_txt, _ = truncate_line(comp.condition, cond_font, rw)
        draw_crisp_text(sub, (rx, y), c_txt, cond_font, accent_ink)
        y += cond_lh + scale_px(2, scale)

    meta_parts = [p for p in (comp.feels_like, comp.high_low) if p]
    if meta_parts and y < h:
        m_txt, _ = truncate_line("  •  ".join(meta_parts), meta_font, rw)
        draw_crisp_text(
            sub,
            (rx, y),
            m_txt,
            meta_font,
            fg,
            phase_x=px,
            phase_y=py,
        )


def _paint_sparkline(
    sub: Image.Image,
    comp: SparklineComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    fg = contrasting_ink(bg)
    line_ink, line_stippled = resolve_ink(comp.color, theme, bg)
    if not line_stippled:
        line_ink = ensure_visible_ink(line_ink, bg)

    label_font = get_font("sans", "bold", scale_font_size(12, scale, min_px=8))
    label_lh = line_height(label_font, 1.15)
    mono_font = get_font("mono", "regular", scale_font_size(10, scale, min_px=8))
    mono_lh = line_height(mono_font, 1.15)

    vals = [float(v) for v in comp.values if math.isfinite(v)]
    minmax_w = 0
    if comp.show_minmax and vals:
        vmin, vmax = min(vals), max(vals)
        unit_s = comp.unit or ""
        mm_txt = f"{_fmt_num(vmin)}–{_fmt_num(vmax)}{unit_s}"
        mm_txt, _ = truncate_line(mm_txt, mono_font, max(0, w // 2))
        minmax_w = measure_text(mm_txt, mono_font)[0] + scale_px(6, scale)
        draw_crisp_text(sub, (0, 0), mm_txt, mono_font, fg, align="right", box_width=w)

    lbl_txt, _ = truncate_line(comp.label, label_font, max(0, w - minmax_w))
    draw_crisp_text(sub, (0, 0), lbl_txt, label_font, fg)

    x_lbl_h = (mono_lh + scale_px(2, scale)) if comp.x_labels else 0
    plot_x0 = 2
    plot_x1 = w - 3
    plot_y0 = label_lh + scale_px(4, scale)
    plot_y1 = h - x_lbl_h - 3
    pw = plot_x1 - plot_x0 + 1
    ph = plot_y1 - plot_y0 + 1

    if pw < 4 or ph < 4:
        return

    # Subtle baseline
    draw.line([(plot_x0, plot_y1), (plot_x1, plot_y1)], fill=int(fg), width=1)

    if not vals:
        mid_y = plot_y0 + ph // 2
        draw.line([(plot_x0, mid_y), (plot_x1, mid_y)], fill=int(line_ink), width=1)
        return

    vmin = min(vals)
    vmax = max(vals)
    half_min = vmin * 0.5
    half_max = vmax * 0.5
    half_span = half_max - half_min

    if len(vals) == 1:
        mid_y = plot_y0 + ph // 2
        draw.line([(plot_x0, mid_y), (plot_x1, mid_y)], fill=int(line_ink), width=2)
        cx = plot_x0 + pw // 2
        draw.ellipse((cx - 2, mid_y - 2, cx + 2, mid_y + 2), fill=int(line_ink))
    else:
        n = len(vals)
        points: list[tuple[int, int]] = []
        for i, v in enumerate(vals):
            pt_x = plot_x0 + int(round((i / (n - 1)) * (pw - 1)))
            if half_span <= 1e-12 or not math.isfinite(half_span):
                pt_y = plot_y0 + ph // 2
            else:
                norm = max(0.0, min(1.0, (v * 0.5 - half_min) / half_span))
                pt_y = plot_y1 - int(round(norm * (ph - 1)))
            pt_y = max(plot_y0, min(plot_y1, pt_y))
            points.append((pt_x, pt_y))

        # Optional dashed zero baseline when values cross zero
        if vmin < 0.0 < vmax and half_span > 1e-12 and math.isfinite(half_span):
            zero_norm = max(0.0, min(1.0, (0.0 - half_min) / half_span))
            zero_y = plot_y1 - int(round(zero_norm * (ph - 1)))
            zero_y = max(plot_y0, min(plot_y1, zero_y))
            for zx in range(plot_x0, plot_x1, 6):
                draw.line([(zx, zero_y), (min(plot_x1, zx + 2), zero_y)], fill=int(fg), width=1)

        # Optional stippled area under curve
        if comp.fill_pattern == "stipple":
            mask = Image.new("1", (pw, ph), 0)
            local_pts = [(pt_x - plot_x0, pt_y - plot_y0) for pt_x, pt_y in points]
            poly = [(local_pts[0][0], ph - 1), *local_pts, (local_pts[-1][0], ph - 1)]
            ImageDraw.Draw(mask).polygon(poly, fill=1)
            fill_stipple_mask(
                sub,
                mask,
                (plot_x0, plot_y0),
                line_ink,
                density=1 if line_stippled else 2,
                phase_x=px,
                phase_y=py,
            )

        stroke_w = max(2, scale_px(2, scale))
        if line_ink == Ink.YELLOW and bg == Ink.WHITE:
            draw.line(points, fill=int(Ink.BLACK), width=stroke_w + 2, joint="curve")
        draw.line(points, fill=int(line_ink), width=stroke_w, joint="curve")

        # Highlight min and max markers
        idx_min = min(range(n), key=lambda i: vals[i])
        idx_max = max(range(n), key=lambda i: vals[i])
        dot_r = max(2, scale_px(3, scale))
        for idx in {idx_min, idx_max}:
            dx, dy = points[idx]
            dbox = (
                max(0, dx - dot_r),
                max(0, dy - dot_r),
                min(w - 1, dx + dot_r),
                min(h - 1, dy + dot_r),
            )
            draw.ellipse(dbox, fill=int(line_ink), outline=int(fg), width=1)

    # Bottom x-axis labels
    if comp.x_labels:
        xl_y = plot_y1 + scale_px(2, scale)
        n_xl = len(comp.x_labels)
        last_right = -1
        for i, raw_lbl in enumerate(comp.x_labels):
            tw, _ = measure_text(raw_lbl, mono_font)
            if n_xl == 1 or i == 0:
                lx = plot_x0
            elif i == n_xl - 1:
                lx = max(plot_x0, plot_x1 - tw + 1)
            else:
                cx = plot_x0 + int(round((i / (n_xl - 1)) * (pw - 1)))
                lx = max(plot_x0, min(plot_x1 - tw + 1, cx - tw // 2))
            if lx > last_right + 2:
                draw_crisp_text(sub, (lx, xl_y), raw_lbl, mono_font, fg)
                last_right = lx + tw


def _paint_bar_chart(
    sub: Image.Image,
    comp: BarChartComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    fg = contrasting_ink(bg)

    label_font = get_font("sans", "bold", scale_font_size(12, scale, min_px=8))
    label_lh = line_height(label_font, 1.15)
    tick_font = get_font("sans", "regular", scale_font_size(10, scale, min_px=8))
    tick_lh = line_height(tick_font, 1.15)

    unit_w = 0
    if comp.unit:
        u_txt, _ = truncate_line(comp.unit, tick_font, max(0, w // 3))
        unit_w = measure_text(u_txt, tick_font)[0] + scale_px(6, scale)
        draw_crisp_text(sub, (0, 0), u_txt, tick_font, fg, align="right", box_width=w)

    lbl_txt, _ = truncate_line(comp.label, label_font, max(0, w - unit_w))
    draw_crisp_text(sub, (0, 0), lbl_txt, label_font, fg)

    val_top_reserve = (tick_lh + 2) if comp.show_values else 0
    plot_x0 = 2
    plot_x1 = w - 3
    plot_y0 = label_lh + scale_px(4, scale) + val_top_reserve
    plot_y1 = h - tick_lh - scale_px(4, scale)
    pw = plot_x1 - plot_x0 + 1
    ph = plot_y1 - plot_y0 + 1

    if pw < 4 or ph < 2:
        return

    draw.line([(plot_x0, plot_y1), (plot_x1, plot_y1)], fill=int(fg), width=1)
    if not comp.bars:
        return

    vals = [max(0.0, float(b.value)) if math.isfinite(b.value) else 0.0 for b in comp.bars]
    if comp.max_value is not None and math.isfinite(comp.max_value) and comp.max_value > 0:
        scale_max = float(comp.max_value)
    else:
        scale_max = max(vals, default=0.0)

    n = len(comp.bars)
    slot_w = pw / n
    bar_w = max(2, int(round(slot_w * 0.66)))

    for i, (bar, val) in enumerate(zip(comp.bars, vals, strict=True)):
        slot_x0 = plot_x0 + int(round(i * slot_w))
        slot_x1 = plot_x0 + int(round((i + 1) * slot_w))
        slot_px = max(1, slot_x1 - slot_x0)
        bw = min(bar_w, max(1, slot_px - 2))
        bx = slot_x0 + max(0, (slot_px - bw) // 2)

        if scale_max <= 0.0:
            bar_h = 0
        else:
            raw_ratio = val / scale_max
            ratio = (
                0.0
                if math.isnan(raw_ratio)
                else (1.0 if not math.isfinite(raw_ratio) else max(0.0, min(1.0, raw_ratio)))
            )
            bar_h = int(round(ratio * max(1, ph - 1)))

        bar_ink, bar_stippled = resolve_ink(
            bar.color if bar.color is not None else comp.default_color,
            theme,
            bg,
        )
        if not bar_stippled:
            bar_ink = ensure_visible_ink(bar_ink, bg)

        if bar_h > 0:
            by = max(plot_y0, plot_y1 - bar_h)
            bbox = _safe_box(bx, by, bw, plot_y1 - by)
            if bbox is not None:
                if bar_stippled:
                    fill_stipple_rect(sub, bbox, bar_ink, density=2, phase_x=px, phase_y=py)
                    draw.rectangle(bbox, outline=int(fg), width=1)
                else:
                    outline = Ink.BLACK if (bar_ink == Ink.YELLOW and bg == Ink.WHITE) else None
                    draw.rectangle(
                        bbox,
                        fill=int(bar_ink),
                        outline=int(outline) if outline is not None else None,
                        width=1 if outline is not None else 0,
                    )
        else:
            # Zero-value stub tick on baseline
            stub = _safe_box(bx, max(plot_y0, plot_y1 - 1), bw, 2)
            if stub is not None:
                draw.rectangle(stub, fill=int(bar_ink))

        if comp.show_values and slot_px >= 14:
            v_str = _fmt_num(val)
            vt, _ = truncate_line(v_str, tick_font, slot_px)
            vy = max(label_lh + 1, plot_y1 - bar_h - tick_lh - 1)
            draw_crisp_text(
                sub, (slot_x0, vy), vt, tick_font, fg, align="center", box_width=slot_px
            )

        cat_txt, _ = truncate_line(bar.label, tick_font, slot_px)
        draw_crisp_text(
            sub,
            (slot_x0, plot_y1 + scale_px(2, scale)),
            cat_txt,
            tick_font,
            fg,
            align="center",
            box_width=slot_px,
        )


def _paint_progress_bar(
    sub: Image.Image,
    comp: ProgressBarComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    fg = contrasting_ink(bg)
    fill_ink, fill_stippled = resolve_ink(comp.color, theme, bg)
    if not fill_stippled:
        fill_ink = ensure_visible_ink(fill_ink, bg)

    if math.isfinite(comp.value) and math.isfinite(comp.max_value) and comp.max_value > 0:
        raw_ratio = float(comp.value) / float(comp.max_value)
        ratio = 0.0 if math.isnan(raw_ratio) else max(0.0, min(1.0, raw_ratio))
    else:
        ratio = 0.0

    label_font = get_font("sans", "bold", scale_font_size(12, scale, min_px=8))
    label_lh = line_height(label_font, 1.15)
    val_font = get_font("mono", "regular", scale_font_size(11, scale, min_px=8))
    val_str = comp.value_text if comp.value_text is not None else f"{int(round(ratio * 100))}%"

    v_txt, _ = truncate_line(val_str, val_font, max(0, w // 2))
    vw = measure_text(v_txt, val_font)[0]
    draw_crisp_text(sub, (0, 0), v_txt, val_font, fg, align="right", box_width=w)
    l_txt, _ = truncate_line(comp.label, label_font, max(0, w - vw - scale_px(6, scale)))
    draw_crisp_text(sub, (0, 0), l_txt, label_font, fg)

    bar_y = label_lh + scale_px(4, scale)
    bar_h = min(scale_px(16, scale), max(0, h - bar_y))
    if bar_h < 4 or w < 4:
        return

    if comp.segments <= 1:
        outer = _safe_box(0, bar_y, w, bar_h)
        if outer is None:
            return
        draw.rectangle(outer, outline=int(fg), width=1)
        inner_w = max(0, w - 2)
        inner_h = max(0, bar_h - 2)
        fill_w = int(round(ratio * inner_w))
        if fill_w > 0 and inner_h > 0:
            fbox = _safe_box(1, bar_y + 1, fill_w, inner_h)
            if fbox is not None:
                if fill_stippled:
                    fill_stipple_rect(sub, fbox, fill_ink, density=2, phase_x=px, phase_y=py)
                else:
                    draw.rectangle(fbox, fill=int(fill_ink))
        unfilled_w = inner_w - fill_w
        if unfilled_w > 0 and inner_h > 0:
            ubox = _safe_box(1 + fill_w, bar_y + 1, unfilled_w, inner_h)
            if ubox is not None:
                fill_stipple_rect(sub, ubox, fg, density=1, phase_x=px, phase_y=py)
        return

    # Segmented progress bar (2..12 segments)
    n_seg = comp.segments
    seg_gap = min(scale_px(3, scale), max(1, (w // n_seg) // 4))
    avail = max(0, w - seg_gap * (n_seg - 1))
    seg_w_base = avail // n_seg
    rem = avail - seg_w_base * n_seg
    filled_exact = ratio * n_seg

    cx = 0
    for i in range(n_seg):
        sw = seg_w_base + (1 if i < rem else 0)
        sbox = _safe_box(cx, bar_y, sw, bar_h)
        if sbox is not None:
            draw.rectangle(sbox, outline=int(fg), width=1)
            if sw > 2 and bar_h > 2:
                if i + 1 <= filled_exact + 1e-9:
                    ibox = _safe_box(cx + 1, bar_y + 1, sw - 2, bar_h - 2)
                    if ibox is not None:
                        if fill_stippled:
                            fill_stipple_rect(
                                sub, ibox, fill_ink, density=2, phase_x=px, phase_y=py
                            )
                        else:
                            draw.rectangle(ibox, fill=int(fill_ink))
                elif i < filled_exact:
                    frac = filled_exact - i
                    part_w = int(round(frac * (sw - 2)))
                    if part_w > 0:
                        pbox = _safe_box(cx + 1, bar_y + 1, part_w, bar_h - 2)
                        if pbox is not None:
                            fill_stipple_rect(
                                sub, pbox, fill_ink, density=2, phase_x=px, phase_y=py
                            )
        cx += sw + seg_gap


def _paint_section_title(
    sub: Image.Image,
    title: str | None,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
) -> int:
    if not title:
        return 0
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    fg = contrasting_ink(bg)
    title_h = list_title_height(title, scale)
    font = get_font("sans", "bold", scale_font_size(13, scale, min_px=9))
    txt, _ = truncate_line(title, font, w)
    draw_crisp_text(sub, (0, 0), txt, font, fg)
    rule_y = min(h - 1, title_h - scale_px(2, scale))
    if rule_y >= 0 and w > 0:
        acc = _safe_accent_text_ink(resolve_solid_ink(theme.accent, theme, bg), bg)
        draw.line([(0, rule_y), (w - 1, rule_y)], fill=int(acc), width=1)
    return title_h


def _paint_checklist(
    sub: Image.Image,
    comp: ChecklistComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    fg = contrasting_ink(bg)
    accent_ink = resolve_solid_ink(theme.accent, theme, bg)

    y = _paint_section_title(sub, comp.title, theme, scale, bg)
    item_font, _, item_lh, row_pitch = checklist_metrics(comp.compact, scale)
    meta_font = get_font("mono", "regular", scale_font_size(10, scale, min_px=8))
    box_sz = min(item_lh, scale_px(12 if comp.compact else 14, scale))

    for item in comp.items:
        if y + item_lh > h:
            break

        by = y + max(0, (item_lh - box_sz) // 2)
        cbox = _safe_box(0, by, box_sz, box_sz)
        if cbox is not None:
            if item.state == "todo":
                draw.rectangle(cbox, outline=int(fg), width=1)
            elif item.state == "done":
                done_bg = ensure_visible_ink(Ink.GREEN, bg)
                done_fg = contrasting_ink(done_bg)
                draw.rectangle(cbox, fill=int(done_bg))
                pts = [
                    (2, by + box_sz // 2),
                    (max(3, box_sz // 3 + 1), by + box_sz - 3),
                    (box_sz - 3, by + 2),
                ]
                draw.line(pts, fill=int(done_fg), width=max(1, box_sz // 6))
            elif item.state == "active":
                act_bg = ensure_visible_ink(accent_ink, bg)
                act_fg = contrasting_ink(act_bg)
                draw.rectangle(cbox, fill=int(act_bg))
                inner = _safe_box(3, by + 3, max(2, box_sz - 6), max(2, box_sz - 6))
                if inner is not None:
                    draw.rectangle(inner, fill=int(act_fg))
            else:  # "warn"
                warn_bg = ensure_visible_ink(Ink.RED, bg)
                warn_fg = contrasting_ink(warn_bg)
                draw.rectangle(cbox, fill=int(warn_bg), outline=int(fg), width=1)
                cx_m = box_sz // 2
                draw.line(
                    [(cx_m, by + 2), (cx_m, by + max(3, box_sz - 5))], fill=int(warn_fg), width=2
                )
                draw.point((cx_m, by + max(2, box_sz - 3)), fill=int(warn_fg))

        meta_w = 0
        if item.meta:
            m_txt, _ = truncate_line(item.meta, meta_font, max(0, w // 3))
            mw, mh = measure_text(m_txt, meta_font)
            meta_w = mw + scale_px(8, scale)
            draw_crisp_text(
                sub,
                (0, y + max(0, (item_lh - mh) // 2)),
                m_txt,
                meta_font,
                fg,
                align="right",
                box_width=w,
                phase_x=px,
                phase_y=py,
            )

        tx = box_sz + scale_px(7, scale)
        avail_tw = max(0, w - tx - meta_w)
        item_txt, _ = truncate_line(item.text, item_font, avail_tw)
        is_done = item.state == "done"
        text_ink = ensure_visible_ink(Ink.RED, bg) if item.state == "warn" else fg
        draw_crisp_text(
            sub,
            (tx, y),
            item_txt,
            item_font,
            text_ink,
            phase_x=px,
            phase_y=py,
        )
        if is_done and item_txt:
            tw, th = measure_text(item_txt, item_font)
            strike_y = min(h - 1, y + max(1, th // 2))
            strike_x1 = min(w - 1, tx + tw)
            if strike_x1 > tx:
                draw.line([(tx, strike_y), (strike_x1, strike_y)], fill=int(text_ink), width=1)
        y += row_pitch


def _paint_timeline(
    sub: Image.Image,
    comp: TimelineComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    fg = contrasting_ink(bg)

    y = _paint_section_title(sub, comp.title, theme, scale, bg)
    time_font = get_font("mono", "regular", scale_font_size(11, scale, min_px=8))
    time_bold = get_font("mono", "bold", scale_font_size(11, scale, min_px=8))
    ev_font = get_font("sans", "regular", scale_font_size(13, scale, min_px=8))
    ev_bold = get_font("sans", "bold", scale_font_size(13, scale, min_px=8))
    sub_font = get_font("sans", "regular", scale_font_size(11, scale, min_px=8))

    time_w = min(scale_px(62, scale), max(scale_px(36, scale), w // 4))
    rail_x = time_w + scale_px(10, scale)
    content_x = rail_x + scale_px(12, scale)
    content_w = max(0, w - content_x)

    # First pass: collect visible events & node vertical centers to draw continuous rail cleanly.
    visible: list[tuple[int, int, int]] = []  # (index, y_top, node_cy)
    cursor_y = y
    ev_lh = line_height(ev_bold, 1.2)
    for i, ev in enumerate(comp.events):
        eh = timeline_event_height(ev, scale)
        if cursor_y + ev_lh > h:
            break
        visible.append((i, cursor_y, cursor_y + ev_lh // 2))
        cursor_y += eh

    if len(visible) >= 2 and 0 <= rail_x < w:
        draw.line([(rail_x, visible[0][2]), (rail_x, visible[-1][2])], fill=int(fg), width=1)

    dot_r = max(3, scale_px(4, scale))
    for i, ey, cy in visible:
        ev = comp.events[i]
        ev_accent = resolve_solid_ink(
            ev.accent if ev.accent is not None else theme.accent, theme, bg
        )
        ev_accent = ensure_visible_ink(ev_accent, bg)

        # Rail node dot
        if 0 <= rail_x < w:
            if ev.status == "past":
                r = max(2, dot_r - 1)
                draw.ellipse(
                    (rail_x - r, cy - r, rail_x + r, cy + r),
                    fill=int(bg),
                    outline=int(fg),
                    width=1,
                )
            elif ev.status == "now":
                r = dot_r + 1
                now_ink = ensure_visible_ink(Ink.RED if ev.accent is None else ev_accent, bg)
                draw.ellipse(
                    (rail_x - r, cy - r, rail_x + r, cy + r),
                    fill=int(now_ink),
                    outline=int(fg),
                    width=1,
                )
            elif ev.status == "next":
                draw.ellipse(
                    (rail_x - dot_r, cy - dot_r, rail_x + dot_r, cy + dot_r),
                    fill=int(ev_accent),
                )
            else:  # future
                draw.ellipse(
                    (rail_x - dot_r, cy - dot_r, rail_x + dot_r, cy + dot_r),
                    fill=int(bg),
                    outline=int(fg),
                    width=1,
                )

        # Left time column
        is_now = ev.status == "now"
        t_font_use = time_bold if is_now else time_font
        t_txt, _ = truncate_line(ev.time, t_font_use, time_w)
        t_ink = _safe_accent_text_ink(ev_accent, bg) if is_now else fg
        draw_crisp_text(
            sub,
            (0, ey),
            t_txt,
            t_font_use,
            t_ink,
            phase_x=px,
            phase_y=py,
        )

        # Right event title + optional subtitle
        if content_w > 0:
            title_f = ev_bold if ev.status in ("now", "next") else ev_font
            et_txt, _ = truncate_line(ev.title, title_f, content_w)
            draw_crisp_text(
                sub,
                (content_x, ey),
                et_txt,
                title_f,
                fg,
                phase_x=px,
                phase_y=py,
            )
            if ev.subtitle and ey + ev_lh < h:
                st_txt, _ = truncate_line(ev.subtitle, sub_font, content_w)
                draw_crisp_text(
                    sub,
                    (content_x, ey + ev_lh),
                    st_txt,
                    sub_font,
                    fg,
                    phase_x=px,
                    phase_y=py,
                )


def _paint_key_value_list(
    sub: Image.Image,
    comp: KeyValueListComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
    px: int,
    py: int,
) -> None:
    w, h = sub.width, sub.height
    draw = _new_draw(sub)
    fg = contrasting_ink(bg)

    y = _paint_section_title(sub, comp.title, theme, scale, bg)
    key_font, row_px, row_lh, row_pitch = kv_metrics(comp.compact, scale)
    val_font = get_font("sans", "bold", row_px)

    for i, item in enumerate(comp.items):
        if y + row_lh > h:
            break

        if comp.striped and i % 2 == 1:
            # A same-ink stipple behind text is illegible on e-ink; frame the
            # alternate row with light rules instead.
            band = _safe_box(0, y, w, min(row_pitch, h - y))
            if band is not None:
                bottom = min(y + row_pitch, h) - 1
                draw.line([(0, y), (w - 1, y)], fill=int(fg), width=1)
                draw.line([(0, bottom), (w - 1, bottom)], fill=int(fg), width=1)
        elif not comp.striped and i > 0:
            draw.line([(0, y), (w - 1, y)], fill=int(fg), width=1)

        pad_x = scale_px(4, scale) if comp.striped else 0
        inner_w = max(0, w - 2 * pad_x)
        gap = scale_px(8, scale)
        raw_vw = measure_text(item.value, val_font)[0]
        raw_kw = measure_text(item.key, key_font)[0]
        if raw_kw + raw_vw + gap <= inner_w:
            max_vw = raw_vw
            max_kw = raw_kw
        else:
            max_vw = min(raw_vw, int(inner_w * 0.60))
            max_kw = max(0, inner_w - max_vw - gap)

        k_txt, _ = truncate_line(item.key, key_font, max_kw)
        v_txt, _ = truncate_line(item.value, val_font, max_vw)

        ty = y + max(0, (row_pitch - row_lh) // 2)
        draw_crisp_text(
            sub,
            (pad_x, ty),
            k_txt,
            key_font,
            fg,
            phase_x=px,
            phase_y=py,
        )

        if item.value_color is not None:
            v_ink, _ = resolve_ink(item.value_color, theme, bg)
            v_ink = _safe_accent_text_ink(v_ink, bg)
        else:
            v_ink = fg

        draw_crisp_text(
            sub,
            (pad_x, ty),
            v_txt,
            val_font,
            v_ink,
            align="right",
            box_width=inner_w,
            phase_x=px,
            phase_y=py,
        )
        y += row_pitch


def _paint_qr_code(
    sub: Image.Image,
    comp: QrCodeComponent,
    theme: ThemeSpec,
    scale: float,
    bg: Ink,
) -> None:
    w, h = sub.width, sub.height
    label_font = get_font("sans", "regular", scale_font_size(11, scale, min_px=8))
    label_lh = line_height(label_font, 1.18)
    label_h = (label_lh + scale_px(4, scale)) if comp.label else 0
    qr_h = max(0, h - label_h)

    # Always resolve QR fg/bg to crisp solid physical inks (never Bayer-stipple QR modules!).
    qr_bg = resolve_solid_ink(comp.bg, theme, bg, muted_fallback=Ink.WHITE)
    qr_fg = resolve_solid_ink(comp.fg, theme, qr_bg, muted_fallback=Ink.BLACK)
    if qr_fg == qr_bg:
        qr_fg, qr_bg = Ink.BLACK, Ink.WHITE

    if qr_h > 0 and w > 0:
        try:
            draw_qr_in_rect(
                sub,
                (0, 0, w, qr_h),
                comp.data,
                fg=int(qr_fg),
                bg=int(qr_bg),
                quiet_modules=4,
            )
        except ValueError:
            # Guard against unvalidated empty/oversized payloads via model_construct
            box = _safe_box(0, 0, w, qr_h)
            if box is not None:
                _new_draw(sub).rectangle(box, fill=int(qr_bg), outline=int(qr_fg), width=1)

    if comp.label and qr_h < h:
        lbl_txt, _ = truncate_line(comp.label, label_font, w)
        draw_crisp_text(
            sub,
            (0, qr_h + scale_px(2, scale)),
            lbl_txt,
            label_font,
            contrasting_ink(bg),
            align="center",
            box_width=w,
        )


# ---------------------------------------------------------------------------
# Recursive Tree Painter & Debug Wireframe Overlay
# ---------------------------------------------------------------------------


def _paint_node(
    canvas: Image.Image,
    comp: Component,
    boxes: dict[str, Rect],
    comp_map: dict[str, Component],
    tree_children: dict[str, list[str]],
    theme: ThemeSpec,
    scale: float,
    inherited_bg: Ink,
    visited: set[str],
) -> None:
    if comp.id in visited:
        return
    visited.add(comp.id)

    rect = boxes.get(comp.id)
    if rect is None or rect.is_empty:
        return

    next_bg = inherited_bg
    children = tree_children.get(comp.id, ())

    if isinstance(comp, (ColumnComponent, RowComponent)):

        def _draw_box(sub: Image.Image, _lr: Rect, px: int, py: int) -> None:
            nonlocal next_bg
            next_bg = _paint_box_container(sub, comp, theme, scale, inherited_bg, px, py)

        _paint_clipped(canvas, rect, _draw_box)
        for cid in children:
            child = comp_map.get(cid)
            if child is not None:
                _paint_node(
                    canvas, child, boxes, comp_map, tree_children, theme, scale, next_bg, visited
                )
        return

    if isinstance(comp, GridComponent):
        for cid in children:
            child = comp_map.get(cid)
            if child is not None:
                _paint_node(
                    canvas,
                    child,
                    boxes,
                    comp_map,
                    tree_children,
                    theme,
                    scale,
                    inherited_bg,
                    visited,
                )
        return

    if isinstance(comp, CardComponent):

        def _draw_card(sub: Image.Image, _lr: Rect, px: int, py: int) -> None:
            nonlocal next_bg
            next_bg = _paint_card(sub, comp, theme, scale, inherited_bg, px, py)

        _paint_clipped(canvas, rect, _draw_card)
        for cid in children:
            child = comp_map.get(cid)
            if child is not None:
                _paint_node(
                    canvas, child, boxes, comp_map, tree_children, theme, scale, next_bg, visited
                )
        return

    def _draw_leaf(sub: Image.Image, _lr: Rect, px: int, py: int) -> None:
        if isinstance(comp, HeaderComponent):
            _paint_header(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, TextComponent):
            _paint_text(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, BadgeComponent):
            _paint_badge(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, BannerComponent):
            _paint_banner(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, QuoteComponent):
            _paint_quote(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, DividerComponent):
            _paint_divider(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, KpiMetricComponent):
            _paint_kpi_metric(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, WeatherHeroComponent):
            _paint_weather_hero(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, SparklineComponent):
            _paint_sparkline(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, BarChartComponent):
            _paint_bar_chart(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, ProgressBarComponent):
            _paint_progress_bar(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, ChecklistComponent):
            _paint_checklist(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, TimelineComponent):
            _paint_timeline(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, KeyValueListComponent):
            _paint_key_value_list(sub, comp, theme, scale, inherited_bg, px, py)
        elif isinstance(comp, QrCodeComponent):
            _paint_qr_code(sub, comp, theme, scale, inherited_bg)

    _paint_clipped(canvas, rect, _draw_leaf)


def _render_debug_overlay(preview_image: Image.Image, trace: LayoutTrace) -> Image.Image:
    """Build an RGB debug wireframe overlay showing every solved node box & truncation status."""
    dbg = preview_image.copy()
    draw = ImageDraw.Draw(dbg)
    draw.fontmode = "1"
    tag_font = get_font("mono", "regular", 9)

    for node in trace.nodes:
        r = node.rect
        box = _safe_box(r.x, r.y, r.w, r.h)
        if box is None:
            continue

        if node.truncated:
            color = (220, 0, 180)  # bright magenta for truncated/overflowed nodes
            width = 2
        elif node.type in CONTAINER_TYPES:
            color = (0, 110, 220)  # cyan-blue for containers
            width = 1
        elif node.type in EDITORIAL_TYPES:
            color = (0, 150, 60)  # emerald for editorial leaves
            width = 1
        else:
            color = (210, 40, 40)  # crimson for data/viz leaves
            width = 1

        draw.rectangle(box, outline=color, width=width)

        if r.w >= 36 and r.h >= 12:
            suffix = "!" if node.truncated else ""
            tag = f"{node.id}{suffix} {r.w}x{r.h}"
            tag_fit, _ = truncate_line(tag, tag_font, max(0, r.w - 4))
            tw, th = measure_text(tag_fit, tag_font)
            pill = _safe_box(r.x + 1, r.y + 1, min(r.w - 2, tw + 4), min(r.h - 2, th + 2))
            if pill is not None:
                draw.rectangle(pill, fill=color)
                try:
                    draw.text(
                        (r.x + 3, r.y + 2),
                        tag_fit,
                        font=tag_font,
                        fill=(255, 255, 255),
                        anchor="lt",
                    )
                except ValueError:
                    draw.text((r.x + 3, r.y + 2), tag_fit, font=tag_font, fill=(255, 255, 255))

    return dbg


def _resolve_profile_for_layout(
    layout: LayoutResult, profile: DisplayProfile | None
) -> DisplayProfile:
    if profile is not None:
        return profile
    known = DISPLAY_PROFILES.get(layout.trace.profile)
    if known is not None and known.resolution == (
        layout.trace.canvas_width,
        layout.trace.canvas_height,
    ):
        return known
    w = layout.trace.canvas_width
    h = layout.trace.canvas_height
    est_scale = round(max(0.75, min(2.0, min(w / 800.0, h / 480.0))), 2)
    return DisplayProfile(
        name=layout.trace.profile, width=w, height=h, ppi=127, colors=6, scale=est_scale
    )


def render_surface(
    doc: SurfaceDocument,
    layout: LayoutResult | None = None,
    profile: DisplayProfile | None = None,
    debug_boxes: bool = False,
) -> RenderedFrame:
    """Render ``doc`` to a Spectra 6 ``'P'``-mode hardware image and calibrated RGB preview."""
    if layout is None:
        resolved_profile = (
            profile if profile is not None else get_display_profile(DEFAULT_DISPLAY_PROFILE)
        )
        solved = solve_layout(doc, resolved_profile)
    else:
        solved = layout
        resolved_profile = _resolve_profile_for_layout(layout, profile)

    canvas_bg_ink = TOKEN_TO_INK.get(doc.theme.canvas_bg, Ink.WHITE)
    hw_image = new_hw_canvas(
        solved.trace.canvas_width,
        solved.trace.canvas_height,
        bg=canvas_bg_ink,
        theme=doc.theme,
    )

    sanitized = sanitize_document_tree(doc)
    root_comp = sanitized.comp_map.get(doc.root_id)
    if root_comp is not None:
        _paint_node(
            canvas=hw_image,
            comp=root_comp,
            boxes=solved.boxes,
            comp_map=sanitized.comp_map,
            tree_children=sanitized.children,
            theme=doc.theme,
            scale=resolved_profile.scale,
            inherited_bg=canvas_bg_ink,
            visited=set(),
        )

    preview_image = hw_to_preview(hw_image)
    debug_image = _render_debug_overlay(preview_image, solved.trace) if debug_boxes else None

    return RenderedFrame(
        hw_image=hw_image,
        preview_image=preview_image,
        debug_image=debug_image,
        trace=solved.trace,
    )
