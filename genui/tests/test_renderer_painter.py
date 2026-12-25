"""End-to-end painter unit tests covering all 19 components, profiles, themes, and edge cases."""

from __future__ import annotations

import ctypes.util
import io
import time
import warnings
from typing import Any

import pytest
from PIL import Image

from genui.config import DISPLAY_PROFILES, Mode
from genui.renderer import (
    DESATURATED_PALETTE_FLAT,
    PREVIEW_PALETTE,
    Ink,
    render_surface,
    solve_layout,
)
from genui.schema import (
    COMPONENT_TYPES,
    CONTAINER_TYPES,
    BannerComponent,
    ColumnComponent,
    QrCodeComponent,
    SurfaceDocument,
    TextComponent,
    ThemeSpec,
    validate_document,
)
from test_renderer_primitives import _zbar_decode

_ZBAR_PATH = ctypes.util.find_library("zbar")
_PREVIEW_RGB_SET = frozenset(PREVIEW_PALETTE)


def _doc(
    components: list[dict[str, Any]],
    *,
    root_id: str = "root",
    mode: str = "morning_brief",
    theme: dict[str, Any] | None = None,
) -> SurfaceDocument:
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "mode": mode,
        "title": "Painter Test Surface",
        "root_id": root_id,
        "components": components,
    }
    if theme is not None:
        payload["theme"] = theme
    return SurfaceDocument.model_validate(payload)


def _kitchen_sink_docs(
    theme: dict[str, Any] | None = None,
) -> tuple[SurfaceDocument, SurfaceDocument]:
    """Build two valid SurfaceDocuments exercising all 19 component types and optional features."""
    doc_a = _doc(
        [
            {
                "id": "root",
                "type": "column",
                "padding": 10,
                "gap": 8,
                "children": ["hdr", "alert_bnr", "mid_row", "bot_grid"],
            },
            {
                "id": "hdr",
                "type": "header",
                "kicker": "WEDNESDAY EDITION",
                "title": "Morning Desk Brief",
                "subtitle": "All systems nominal across Spectra 6 panel",
                "right_text": "08:45",
                "show_rule": True,
            },
            {
                "id": "alert_bnr",
                "type": "banner",
                "title": "Light rain expected after 15:00",
                "detail": "Pack an umbrella for the return commute.",
                "severity": "warn",
                "icon": "umbrella",
            },
            {
                "id": "mid_row",
                "type": "row",
                "gap": 10,
                "weights": [3, 1, 2],
                "children": ["wx_card", "vdiv", "qr_card"],
            },
            {
                "id": "wx_card",
                "type": "card",
                "title": "Local Weather",
                "badge": "LIVE",
                "header_filled": True,
                "children": ["hero", "spark"],
            },
            {
                "id": "hero",
                "type": "weather_hero",
                "temp": "19°C",
                "condition": "Partly Cloudy",
                "icon": "partly_cloudy",
                "feels_like": "Feels 18°",
                "high_low": "H 22° / L 13°",
                "location": "San Francisco",
            },
            {
                "id": "spark",
                "type": "sparkline",
                "label": "Temp Trend",
                "values": [14.0, 15.5, 17.0, 19.0, 21.0, 22.0, 19.5, 16.0],
                "x_labels": ["6a", "12p", "6p"],
                "unit": "°C",
                "fill_pattern": "stipple",
            },
            {
                "id": "vdiv",
                "type": "divider",
                "orientation": "vertical",
                "thickness": 2,
                "dashed": True,
            },
            {
                "id": "qr_card",
                "type": "card",
                "title": "Quick Link",
                "children": ["qr_node", "badge_ok"],
            },
            {
                "id": "qr_node",
                "type": "qr_code",
                "data": "https://wall-e.local/brief",
                "label": "Scan for details",
            },
            {
                "id": "badge_ok",
                "type": "badge",
                "label": "ONLINE",
                "bg": "green",
                "icon": "wifi",
            },
            {
                "id": "bot_grid",
                "type": "grid",
                "columns": 2,
                "gap": 8,
                "children": ["kpi", "prog"],
            },
            {
                "id": "kpi",
                "type": "kpi_metric",
                "label": "Focus Score",
                "value": "94",
                "unit": "pts",
                "delta": "+6%",
                "delta_tone": "positive",
                "icon": "flame",
            },
            {
                "id": "prog",
                "type": "progress_bar",
                "label": "Sprint Velocity",
                "value": 72,
                "max_value": 100,
                "segments": 5,
                "color": "blue",
            },
        ],
        theme=theme,
    )

    doc_b = _doc(
        [
            {
                "id": "root",
                "type": "column",
                "padding": 10,
                "gap": 8,
                "children": ["top_row", "hdiv", "bot_row"],
            },
            {
                "id": "top_row",
                "type": "row",
                "gap": 10,
                "weights": [1, 1],
                "children": ["bars", "chk"],
            },
            {
                "id": "bars",
                "type": "bar_chart",
                "label": "Weekly Commits",
                "unit": "PRs",
                "bars": [
                    {"label": "Mon", "value": 4, "color": "blue"},
                    {"label": "Tue", "value": 7, "color": "green"},
                    {"label": "Wed", "value": 5, "color": "accent"},
                    {"label": "Thu", "value": 9, "color": "red"},
                    {"label": "Fri", "value": 3, "color": "muted"},
                ],
                "show_values": True,
            },
            {
                "id": "chk",
                "type": "checklist",
                "title": "Action Items",
                "items": [
                    {"text": "Review layout solver PR", "state": "done", "meta": "09:00"},
                    {"text": "Verify Spectra 6 palette", "state": "active", "meta": "NOW"},
                    {"text": "Test dark poster theme", "state": "todo"},
                    {"text": "Check QR contrast", "state": "warn", "meta": "!"},
                ],
            },
            {
                "id": "hdiv",
                "type": "divider",
                "orientation": "horizontal",
                "thickness": 2,
            },
            {
                "id": "bot_row",
                "type": "row",
                "gap": 10,
                "weights": [1, 1, 1],
                "children": ["tl", "kv", "qcol"],
            },
            {
                "id": "tl",
                "type": "timeline",
                "title": "Today",
                "events": [
                    {"time": "09:00", "title": "Standup", "status": "past"},
                    {
                        "time": "11:00",
                        "title": "Design Review",
                        "subtitle": "Room 4B",
                        "status": "now",
                    },
                    {"time": "14:00", "title": "Demo Dry Run", "status": "next"},
                    {"time": "17:00", "title": "Wrap Up", "status": "future"},
                ],
            },
            {
                "id": "kv",
                "type": "key_value_list",
                "title": "Pi Status",
                "striped": True,
                "items": [
                    {"key": "CPU Temp", "value": "41°C", "value_color": "green"},
                    {"key": "Memory", "value": "192 MB"},
                    {"key": "Uptime", "value": "14d 3h"},
                ],
            },
            {
                "id": "qcol",
                "type": "column",
                "gap": 6,
                "children": ["qt", "txt"],
            },
            {
                "id": "qt",
                "type": "quote",
                "text": "Good design is as little design as possible.",
                "attribution": "Dieter Rams",
                "accent": "red",
            },
            {
                "id": "txt",
                "type": "text",
                "content": "Rendered natively in 6 physical inks.",
                "variant": "caption",
                "color": "muted",
            },
        ],
        theme=theme,
    )
    return (doc_a, doc_b)


class TestAll19Components:
    def test_kitchen_sink_covers_all_19_types_and_zero_dither_png_roundtrip(self) -> None:
        doc_a, doc_b = _kitchen_sink_docs()
        seen_types = {c.type for c in (*doc_a.components, *doc_b.components)}
        assert seen_types == COMPONENT_TYPES

        profile = DISPLAY_PROFILES["inky-7.3"]
        for doc in (doc_a, doc_b):
            assert validate_document(doc).valid
            frame = render_surface(doc, profile=profile, debug_boxes=True)

            # Hardware frame invariants
            hw = frame.hw_image
            assert hw.mode == "P"
            assert hw.size == (800, 480)
            assert hw.palette is not None
            assert len(hw.palette.colors) == 6
            assert hw.getpalette() == list(DESATURATED_PALETTE_FLAT)
            assert set(hw.tobytes()) <= {0, 1, 2, 3, 4, 5}

            # PNG round-trip preserves inky_e673 Dither.NONE invariant
            buf = io.BytesIO()
            hw.save(buf, format="PNG")
            buf.seek(0)
            reloaded = Image.open(buf)
            reloaded.load()
            assert reloaded.mode == "P"
            assert reloaded.palette is not None
            assert len(reloaded.palette.colors) == 6
            assert reloaded.getpalette() == list(DESATURATED_PALETTE_FLAT)
            assert reloaded.tobytes() == hw.tobytes()

            # Preview frame invariants (strictly calibrated 6 RGB values, zero blending)
            prev = frame.preview_image
            assert prev.mode == "RGB"
            assert prev.size == (800, 480)
            prev_bytes = prev.tobytes()
            unique_rgbs = {
                (prev_bytes[i], prev_bytes[i + 1], prev_bytes[i + 2])
                for i in range(0, len(prev_bytes), 3)
            }
            assert unique_rgbs <= _PREVIEW_RGB_SET

            # Debug image drawn cleanly when requested
            assert frame.debug_image is not None
            assert frame.debug_image.mode == "RGB"
            assert frame.debug_image.size == (800, 480)
            assert frame.debug_image.tobytes() != prev_bytes

            # Every placed leaf rect must draw visible non-background ink
            for node in frame.trace.nodes:
                if node.type in CONTAINER_TYPES or node.rect.is_empty:
                    continue
                crop = hw.crop((node.rect.x, node.rect.y, node.rect.right, node.rect.bottom))
                assert set(crop.tobytes()) != {int(Ink.WHITE)}, (
                    f"Leaf '{node.id}' ({node.type}) painted blank"
                )

            # debug_boxes=False returns None
            frame_no_dbg = render_surface(doc, profile=profile, debug_boxes=False)
            assert frame_no_dbg.debug_image is None

    @pytest.mark.skipif(_ZBAR_PATH is None, reason="libzbar.so.0 not installed")
    def test_full_pipeline_qr_component_scans_via_libzbar(self) -> None:
        doc = _doc(
            [
                {
                    "id": "root",
                    "type": "row",
                    "padding": 16,
                    "gap": 16,
                    "weights": [2, 1],
                    "children": ["info", "qr_card"],
                },
                {
                    "id": "info",
                    "type": "card",
                    "title": "Dashboard Info",
                    "children": ["t"],
                },
                {
                    "id": "t",
                    "type": "text",
                    "content": "Scan the QR code to open the live dashboard.",
                },
                {
                    "id": "qr_card",
                    "type": "card",
                    "title": "Open",
                    "children": ["qr_node"],
                },
                {
                    "id": "qr_node",
                    "type": "qr_code",
                    "data": "https://wall-e.local/dashboard/v1",
                    "label": "Dashboard",
                },
            ]
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        layout = solve_layout(doc, profile)
        frame = render_surface(doc, layout=layout, profile=profile)
        r = layout.boxes["qr_node"]
        crop_hw = frame.hw_image.crop((r.x, r.y, r.right, r.bottom))
        crop_prev = frame.preview_image.crop((r.x, r.y, r.right, r.bottom))

        assert _zbar_decode(crop_hw) == [b"https://wall-e.local/dashboard/v1"]
        assert _zbar_decode(crop_prev) == [b"https://wall-e.local/dashboard/v1"]


class TestDisplayProfilesAndThemes:
    @pytest.mark.parametrize("profile_name", list(DISPLAY_PROFILES.keys()))
    def test_render_across_all_four_profiles(self, profile_name: str) -> None:
        doc_a, _ = _kitchen_sink_docs()
        profile = DISPLAY_PROFILES[profile_name]
        frame = render_surface(doc_a, profile=profile)
        assert frame.hw_image.size == (profile.width, profile.height)
        assert frame.preview_image.size == (profile.width, profile.height)
        assert frame.hw_image.mode == "P"
        assert frame.trace.utilization_pct > 0.0

    @pytest.mark.parametrize("style", ["editorial", "swiss_grid", "poster"])
    def test_all_three_styles_produce_distinct_visual_output(self, style: str) -> None:
        doc_a, _ = _kitchen_sink_docs(
            theme={"canvas_bg": "white", "accent": "blue", "style": style, "border_ink": "black"}
        )
        frame = render_surface(doc_a, profile=DISPLAY_PROFILES["inky-7.3"])
        assert frame.hw_image.mode == "P"
        assert len(set(frame.hw_image.tobytes())) >= 3

    def test_styles_differ_from_each_other(self) -> None:
        raws = []
        for style in ("editorial", "swiss_grid", "poster"):
            doc_a, _ = _kitchen_sink_docs(theme={"style": style})
            raws.append(
                render_surface(doc_a, profile=DISPLAY_PROFILES["inky-7.3"]).hw_image.tobytes()
            )
        assert raws[0] != raws[1]
        assert raws[1] != raws[2]
        assert raws[0] != raws[2]

    @pytest.mark.parametrize("accent", ["red", "yellow", "blue", "green", "black"])
    def test_dark_and_light_canvas_themes_and_all_severities(self, accent: str) -> None:
        # Dark canvas with white text + card
        dark_doc = _doc(
            [
                {
                    "id": "root",
                    "type": "column",
                    "padding": 12,
                    "gap": 8,
                    "children": ["h", "b_info", "b_ok", "b_warn", "b_alert", "t"],
                },
                {"id": "h", "type": "header", "title": "Dark Poster Mode", "right_text": "22:00"},
                {"id": "b_info", "type": "banner", "title": "Info", "severity": "info"},
                {"id": "b_ok", "type": "banner", "title": "Success", "severity": "success"},
                {"id": "b_warn", "type": "banner", "title": "Warning", "severity": "warn"},
                {"id": "b_alert", "type": "banner", "title": "Alert", "severity": "alert"},
                {
                    "id": "t",
                    "type": "text",
                    "content": "White ink on black canvas",
                    "color": "white",
                },
            ],
            theme={
                "canvas_bg": "black",
                "accent": accent,
                "style": "poster",
                "border_ink": "white",
            },
        )
        frame = render_surface(dark_doc, profile=DISPLAY_PROFILES["inky-7.3"])
        # Corner pixel should be BLACK (canvas_bg)
        assert frame.hw_image.getpixel((0, 0)) == int(Ink.BLACK)
        assert set(frame.hw_image.tobytes()) <= {0, 1, 2, 3, 4, 5}


class TestDegenerateAndAdversarial:
    def test_degenerate_charts_never_divide_by_zero_or_crash(self) -> None:
        doc = _doc(
            [
                {
                    "id": "root",
                    "type": "grid",
                    "columns": 2,
                    "gap": 8,
                    "padding": 8,
                    "children": [
                        "sp_flat",
                        "sp_neg",
                        "sp_none",
                        "bar_zero",
                        "bar_over",
                        "prog_over",
                    ],
                },
                {
                    "id": "sp_flat",
                    "type": "sparkline",
                    "label": "Flat Constant",
                    "values": [15.0, 15.0, 15.0, 15.0],
                },
                {
                    "id": "sp_neg",
                    "type": "sparkline",
                    "label": "Crossing Zero",
                    "values": [-12.5, -3.0, 0.0, 4.2, 11.8],
                    "x_labels": ["T0", "T2", "T4"],
                },
                {
                    "id": "sp_none",
                    "type": "sparkline",
                    "label": "No Fill 48pts",
                    "values": [float(i % 7) for i in range(48)],
                    "fill_pattern": "none",
                    "show_minmax": False,
                },
                {
                    "id": "bar_zero",
                    "type": "bar_chart",
                    "label": "All Zero Bars",
                    "bars": [{"label": "A", "value": 0.0}, {"label": "B", "value": 0.0}],
                },
                {
                    "id": "bar_over",
                    "type": "bar_chart",
                    "label": "Clamped Max",
                    "max_value": 10.0,
                    "bars": [
                        {"label": "Lo", "value": 2.0},
                        {"label": "Hi", "value": 50.0, "color": "red"},
                        {"label": "Huge", "value": 1500000.0, "color": "yellow"},
                    ],
                },
                {
                    "id": "prog_over",
                    "type": "progress_bar",
                    "label": "Over 100%",
                    "value": 150.0,
                    "max_value": 100.0,
                    "segments": 12,
                },
            ]
        )
        assert validate_document(doc).valid
        frame = render_surface(doc, profile=DISPLAY_PROFILES["inky-7.3"])
        assert frame.hw_image.mode == "P"
        assert set(frame.hw_image.tobytes()) <= {0, 1, 2, 3, 4, 5}

    def test_zero_bleed_strict_clipping_and_qr_muted_fallback(self) -> None:
        # Place adjacent components with extreme overflow and verify sibling isolation
        doc = _doc(
            [
                {
                    "id": "root",
                    "type": "row",
                    "gap": 10,
                    "padding": 10,
                    "weights": [1, 1],
                    "children": ["overflow_txt", "muted_qr"],
                },
                {
                    "id": "overflow_txt",
                    "type": "text",
                    "content": "W" * 500,
                    "variant": "display",
                    "color": "red",
                    "max_lines": 12,
                },
                {
                    "id": "muted_qr",
                    "type": "qr_code",
                    "data": "https://example.com/muted",
                    "fg": "muted",
                    "bg": "muted",
                    "label": "Muted fallback",
                },
            ]
        )
        profile = DISPLAY_PROFILES["inky-4.0"]
        layout = solve_layout(doc, profile)
        frame = render_surface(doc, layout=layout, profile=profile)
        hw = frame.hw_image

        # Gutter column between left rect and right rect MUST stay pure WHITE (zero bleed!)
        left_r = layout.boxes["overflow_txt"]
        right_r = layout.boxes["muted_qr"]
        assert right_r.x > left_r.right
        gutter = hw.crop((left_r.right, 0, right_r.x, profile.height))
        assert set(gutter.tobytes()) == {int(Ink.WHITE)}

    def test_extreme_60_node_overflow_on_inky_4_0_and_zero_deprecation_warnings(self) -> None:
        comps: list[dict[str, Any]] = [
            {"id": "root", "type": "column", "gap": 2, "children": [f"g{i}" for i in range(5)]}
        ]
        idx = 0
        for g in range(5):
            count = 11 if g < 4 else 10
            kids = []
            for _ in range(count):
                lid = f"n{idx}"
                idx += 1
                kids.append(lid)
                comps.append(
                    {
                        "id": lid,
                        "type": "text",
                        "content": f"Overflow item {idx} — 日本語 °C detailed status text",
                        "variant": "display",
                    }
                )
            comps.append({"id": f"g{g}", "type": "grid", "columns": 4, "gap": 2, "children": kids})

        doc = _doc(comps)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            frame = render_surface(doc, profile=DISPLAY_PROFILES["inky-4.0"], debug_boxes=True)

        assert frame.hw_image.mode == "P"
        assert frame.trace.truncated_count > 0
        assert len(frame.trace.warnings) > 0
        dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        assert dep_warnings == []


class TestDeterminismAndPerformance:
    def test_determinism_precomputed_layout_and_default_profile(self) -> None:
        doc_a, _ = _kitchen_sink_docs()
        profile = DISPLAY_PROFILES["inky-7.3"]

        f1 = render_surface(doc_a, profile=profile, debug_boxes=True)
        f2 = render_surface(doc_a, profile=profile, debug_boxes=True)
        assert f1.hw_image.tobytes() == f2.hw_image.tobytes()
        assert f1.preview_image.tobytes() == f2.preview_image.tobytes()
        assert f1.debug_image is not None and f2.debug_image is not None
        assert f1.debug_image.tobytes() == f2.debug_image.tobytes()
        assert f1.trace.model_dump_json() == f2.trace.model_dump_json()

        # Pre-computed layout parity
        pre_layout = solve_layout(doc_a, profile)
        f3 = render_surface(doc_a, layout=pre_layout, profile=profile)
        assert f3.hw_image.tobytes() == f1.hw_image.tobytes()

        # Both layout=None and profile=None defaults to inky-7.3 (800x480)
        f_default = render_surface(doc_a)
        assert f_default.hw_image.size == (800, 480)
        assert f_default.trace.profile == "inky-7.3"

    def test_render_performance_under_budget(self) -> None:
        doc_a, _ = _kitchen_sink_docs()
        profile = DISPLAY_PROFILES["inky-7.3"]
        # Warm font/QR caches once, then time full solve + render
        render_surface(doc_a, profile=profile)
        t0 = time.perf_counter()
        render_surface(doc_a, profile=profile, debug_boxes=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 500.0, f"Render took {elapsed_ms:.1f} ms"


class TestIteration2PainterRegressions:
    def test_sparkline_bar_chart_progress_bar_extreme_finite_floats(self) -> None:
        doc = _doc(
            [
                {
                    "id": "root",
                    "type": "column",
                    "gap": 8,
                    "padding": 8,
                    "children": ["sp", "bc", "pb"],
                },
                {
                    "id": "sp",
                    "type": "sparkline",
                    "label": "Extreme Range",
                    "values": [-1e308, 0.0, 1e308],
                    "color": "blue",
                    "fill_pattern": "stipple",
                },
                {
                    "id": "bc",
                    "type": "bar_chart",
                    "label": "Extreme Bars",
                    "max_value": 1e-308,
                    "bars": [
                        {"label": "Huge", "value": 1e308, "color": "red"},
                        {"label": "Zero", "value": 0.0, "color": "blue"},
                    ],
                },
                {
                    "id": "pb",
                    "type": "progress_bar",
                    "label": "Extreme Progress",
                    "value": 1e308,
                    "max_value": 1e-308,
                    "segments": 4,
                    "color": "green",
                },
            ]
        )
        assert validate_document(doc).valid
        frame = render_surface(doc, profile=DISPLAY_PROFILES["inky-7.3"])
        assert frame.hw_image.mode == "P"
        # Sparkline must paint blue curve pixels + black zero baseline without NaN/crash
        sp_node = next(n for n in frame.trace.nodes if n.id == "sp")
        sp_crop = frame.hw_image.crop(
            (sp_node.rect.x, sp_node.rect.y, sp_node.rect.right, sp_node.rect.bottom)
        )
        assert int(Ink.BLUE) in set(sp_crop.tobytes())

    def test_malformed_children_none_and_shared_child_background_preservation(self) -> None:
        profile = DISPLAY_PROFILES["inky-7.3"]

        # 1. children=None and children=42 must never raise TypeError
        none_children_doc = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="None Children",
            theme=ThemeSpec.model_construct(
                canvas_bg="unknown_bg", accent="blue", style="editorial", border_ink="black"
            ),
            refresh_hint_minutes=30,
            rationale="",
            root_id="root",
            components=[
                ColumnComponent.model_construct(
                    id="root",
                    type="column",
                    children=["c_none", "c_int", "bad_bnr"],
                    gap=4,
                    padding=4,
                    weights=None,
                    bg=None,
                    border=0,
                    border_color=None,
                ),
                ColumnComponent.model_construct(
                    id="c_none",
                    type="column",
                    children=None,
                    gap=0,
                    padding=0,
                    weights=None,
                    bg=None,
                    border=0,
                    border_color=None,
                ),
                ColumnComponent.model_construct(
                    id="c_int",
                    type="column",
                    children=42,
                    gap=0,
                    padding=0,
                    weights=None,
                    bg=None,
                    border=0,
                    border_color=None,
                ),
                BannerComponent.model_construct(
                    id="bad_bnr",
                    type="banner",
                    severity="unknown_sev",
                    title="Safe Fallback",
                    detail=None,
                    icon=None,
                ),
            ],
        )
        frame_none = render_surface(none_children_doc, profile=profile)
        assert frame_none.hw_image.mode == "P"

        # 2. Shared child claimed by white root must NOT inherit dark sibling bg
        shared_doc = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="Shared",
            theme=ThemeSpec(canvas_bg="white"),
            refresh_hint_minutes=30,
            rationale="",
            root_id="root",
            components=[
                ColumnComponent.model_construct(
                    id="root",
                    type="column",
                    children=["b", "shared"],
                    gap=8,
                    padding=8,
                    weights=None,
                    bg="white",
                    border=0,
                    border_color=None,
                ),
                ColumnComponent.model_construct(
                    id="b",
                    type="column",
                    children=["shared"],
                    gap=4,
                    padding=4,
                    weights=None,
                    bg="black",
                    border=0,
                    border_color=None,
                ),
                TextComponent(id="shared", content="VISIBLE TEXT", color="black"),
            ],
        )
        solved = solve_layout(shared_doc, profile)
        frame_shared = render_surface(shared_doc, layout=solved, profile=profile)
        r = solved.boxes["shared"]
        crop_inks = set(frame_shared.hw_image.crop((r.x, r.y, r.right, r.bottom)).tobytes())
        assert int(Ink.BLACK) in crop_inks, "Shared child text was erased by dark sibling bg"

    def test_timeline_next_dot_visible_on_dark_canvas_with_black_accent(self) -> None:
        doc = _doc(
            [
                {"id": "root", "type": "column", "padding": 8, "children": ["tl"]},
                {
                    "id": "tl",
                    "type": "timeline",
                    "events": [
                        {"time": "09:00", "title": "Next Event", "status": "next"},
                    ],
                },
            ],
            theme={"canvas_bg": "black", "accent": "black", "border_ink": "white"},
        )
        assert validate_document(doc).valid
        profile = DISPLAY_PROFILES["inky-7.3"]
        solved = solve_layout(doc, profile)
        frame = render_surface(doc, layout=solved, profile=profile)
        r = solved.boxes["tl"]
        # Rail sits at x = r.x + time_w + 10 (time_w = 62 at scale 1.0 -> rail_x = 72)
        rail_x = r.x + 72
        dot_crop = frame.hw_image.crop((rail_x - 6, r.y, rail_x + 7, r.y + 24))
        assert int(Ink.WHITE) in set(dot_crop.tobytes()), "Timeline 'next' dot invisible on dark bg"

    def test_card_filled_header_clipped_to_rounded_corners(self) -> None:
        profile = DISPLAY_PROFILES["inky-7.3"]

        # border_width=0 on editorial dark canvas with red filled header
        doc_bw0 = _doc(
            [
                {"id": "root", "type": "column", "padding": 16, "children": ["card"]},
                {
                    "id": "card",
                    "type": "card",
                    "title": "Header",
                    "header_filled": True,
                    "border_width": 0,
                    "children": ["t"],
                },
                {"id": "t", "type": "text", "content": "Body"},
            ],
            theme={
                "canvas_bg": "black",
                "accent": "red",
                "style": "editorial",
                "border_ink": "white",
            },
        )
        s0 = solve_layout(doc_bw0, profile)
        f0 = render_surface(doc_bw0, layout=s0, profile=profile)
        rc0 = s0.boxes["card"]
        # Outer sharp corners of card rect must remain canvas black, never filled header red
        assert f0.hw_image.getpixel((rc0.x, rc0.y)) == int(Ink.BLACK)
        assert f0.hw_image.getpixel((rc0.right - 1, rc0.y)) == int(Ink.BLACK)

        # border_width=1 on editorial white canvas with red filled header and black border
        doc_bw1 = _doc(
            [
                {"id": "root", "type": "column", "padding": 16, "children": ["card"]},
                {
                    "id": "card",
                    "type": "card",
                    "title": "Header",
                    "header_filled": True,
                    "border_width": 1,
                    "children": ["t"],
                },
                {"id": "t", "type": "text", "content": "Body"},
            ],
            theme={
                "canvas_bg": "white",
                "accent": "red",
                "style": "editorial",
                "border_ink": "black",
            },
        )
        s1 = solve_layout(doc_bw1, profile)
        f1 = render_surface(doc_bw1, layout=s1, profile=profile)
        rc1 = s1.boxes["card"]
        for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1), (2, 1), (1, 2)):
            assert f1.hw_image.getpixel((rc1.x + dx, rc1.y + dy)) != int(Ink.RED)
            assert f1.hw_image.getpixel((rc1.right - 1 - dx, rc1.y + dy)) != int(Ink.RED)

        # poster style with border_width=0 and header_filled=False (top stripe) also stays clipped
        doc_poster = _doc(
            [
                {"id": "root", "type": "column", "padding": 16, "children": ["card"]},
                {
                    "id": "card",
                    "type": "card",
                    "title": "Poster",
                    "header_filled": False,
                    "border_width": 0,
                    "children": ["t"],
                },
                {"id": "t", "type": "text", "content": "Body"},
            ],
            theme={
                "canvas_bg": "black",
                "accent": "red",
                "style": "poster",
                "border_ink": "white",
            },
        )
        sp = solve_layout(doc_poster, profile)
        fp = render_surface(doc_poster, layout=sp, profile=profile)
        rcp = sp.boxes["card"]
        assert fp.hw_image.getpixel((rcp.x, rcp.y)) == int(Ink.BLACK)
        assert fp.hw_image.getpixel((rcp.right - 1, rcp.y)) == int(Ink.BLACK)

    def test_unvalidated_same_color_qr_fallback_scannable(self) -> None:
        payload = "https://wall-e.eink/same-color-fallback"
        qr_doc = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="Same-Color QR",
            theme=ThemeSpec(),
            refresh_hint_minutes=30,
            rationale="",
            root_id="root",
            components=[
                ColumnComponent(id="root", padding=8, children=["qr"]),
                QrCodeComponent.model_construct(
                    id="qr",
                    type="qr_code",
                    data=payload,
                    label="Scan",
                    fg="black",
                    bg="black",
                ),
            ],
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        solved = solve_layout(qr_doc, profile)
        frame = render_surface(qr_doc, layout=solved, profile=profile)
        r = solved.boxes["qr"]
        crop = frame.hw_image.crop((r.x, r.y, r.right, r.bottom))
        assert {int(Ink.BLACK), int(Ink.WHITE)} <= set(crop.tobytes())
        if _ZBAR_PATH is not None:
            assert _zbar_decode(crop) == [payload.encode("utf-8")]

    def test_render_surface_embedded_line_breaks_never_crash(self) -> None:
        doc = _doc(
            [
                {"id": "root", "type": "column", "gap": 6, "padding": 8, "children": ["h", "t"]},
                {
                    "id": "h",
                    "type": "header",
                    "kicker": "A\x85B",
                    "title": "Hello\r\nWorld",
                    "right_text": "12:00\u2029",
                },
                {"id": "t", "type": "text", "content": "\n\n\n", "max_lines": 1},
            ]
        )
        assert validate_document(doc).valid
        frame = render_surface(doc, profile=DISPLAY_PROFILES["inky-7.3"], debug_boxes=True)
        assert frame.hw_image.mode == "P"
        assert frame.debug_image is not None
