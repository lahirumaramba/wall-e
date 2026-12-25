"""Pure-dict/JSON SurfaceDocument builders for opaque-box E2E tests.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
Every field name, type, default, and bound matches PROJECT.md and
explorer_specs/handoff.md § 1.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Literal

from helpers import UI_ICONS, WEATHER_ICONS

# ---------------------------------------------------------------------------
# Internal Base Envelope Helper
# ---------------------------------------------------------------------------


def _base_doc(
    *,
    mode: str = "morning_brief",
    title: str = "Wall-E Brief",
    root_id: str = "root",
    components: list[dict[str, Any]],
    theme: dict[str, Any] | None = None,
    refresh_hint_minutes: int = 30,
    rationale: str = "Deterministic E2E test document.",
    schema_version: str = "1.0",
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "mode": mode,
        "title": title,
        "theme": theme
        or {
            "canvas_bg": "white",
            "accent": "blue",
            "style": "editorial",
            "border_ink": "black",
        },
        "refresh_hint_minutes": refresh_hint_minutes,
        "rationale": rationale,
        "root_id": root_id,
        "components": components,
    }


def write_doc_json(
    tmp_path: Path,
    doc: dict[str, Any],
    filename: str = "doc.json",
) -> Path:
    """Serialize a SurfaceDocument dict to JSON inside ``tmp_path``."""
    out = tmp_path / filename
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2, allow_nan=True), encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# Valid SurfaceDocument Builders
# ---------------------------------------------------------------------------


def minimal_valid_doc(**overrides: Any) -> dict[str, Any]:
    """Return the smallest valid SurfaceDocument (1 root column + 1 text leaf)."""
    doc = _base_doc(
        mode="morning_brief",
        title="Minimal Surface",
        root_id="root",
        components=[
            {"id": "root", "type": "column", "children": ["greeting"], "padding": 12},
            {
                "id": "greeting",
                "type": "text",
                "content": "Good morning, Wall-E.",
                "variant": "h1",
                "color": "black",
            },
        ],
    )
    doc.update(overrides)
    return doc


def kitchen_sink_all_19_components_doc() -> dict[str, Any]:
    """Return a valid SurfaceDocument exercising ALL 19 catalog primitives.

    Satisfies depth <= 5, total nodes <= 40, unique ASCII slug IDs,
    all 8 ColorTokens, and high-contrast Spectra 6 inks.
    """
    components: list[dict[str, Any]] = [
        # Container 1: column (depth 0 -> root)
        {
            "id": "root",
            "type": "column",
            "children": ["hdr", "bnr", "div_top", "main_row", "bottom_grid"],
            "gap": 6,
            "padding": 8,
            "weights": [1.0, 0.8, 0.1, 3.0, 2.2],
        },
        # Editorial 1: header
        {
            "id": "hdr",
            "type": "header",
            "title": "Kitchen Sink Edition",
            "subtitle": "All 19 Spectra 6 Primitives",
            "kicker": "DAILY BRIEF",
            "right_text": "08:30",
            "accent": "blue",
            "show_rule": True,
        },
        # Editorial 2: banner
        {
            "id": "bnr",
            "type": "banner",
            "title": "High-contrast Spectra 6 render",
            "detail": "Zero-dither 6-ink pipeline active",
            "severity": "info",
            "icon": "spark",
        },
        # Editorial 3: divider
        {
            "id": "div_top",
            "type": "divider",
            "orientation": "horizontal",
            "color": "black",
            "thickness": 1,
            "dashed": False,
        },
        # Container 2: row (depth 1)
        {
            "id": "main_row",
            "type": "row",
            "children": ["left_card", "right_card"],
            "gap": 8,
            "weights": [1.1, 1.0],
        },
        # Container 3: card (depth 2)
        {
            "id": "left_card",
            "type": "card",
            "title": "Conditions & Metrics",
            "badge": "LIVE",
            "accent": "accent",
            "bg": "white",
            "border_width": 2,
            "padding": 8,
            "header_filled": False,
            "children": ["wx_hero", "kpi_uv", "spark_temp", "prog_day", "bdg_ok"],
        },
        # DataViz 1: weather_hero
        {
            "id": "wx_hero",
            "type": "weather_hero",
            "temp": "18 C",
            "condition": "Partly Cloudy",
            "icon": "partly_cloudy",
            "feels_like": "Feels 17 C",
            "high_low": "H 21 / L 12",
            "location": "San Francisco",
            "accent": "blue",
        },
        # DataViz 2: kpi_metric
        {
            "id": "kpi_uv",
            "type": "kpi_metric",
            "label": "UV Index",
            "value": "4",
            "unit": "mod",
            "delta": "+1",
            "delta_tone": "neutral",
            "icon": "sun",
            "value_color": "black",
        },
        # DataViz 3: sparkline
        {
            "id": "spark_temp",
            "type": "sparkline",
            "label": "Hourly Temp",
            "values": [12.0, 14.5, 17.0, 19.5, 21.0, 18.0, 15.0],
            "x_labels": ["6a", "12p", "6p"],
            "unit": "C",
            "color": "blue",
            "show_minmax": True,
            "fill_pattern": "stipple",
        },
        # DataViz 4: progress_bar
        {
            "id": "prog_day",
            "type": "progress_bar",
            "label": "Daylight Progress",
            "value": 65.0,
            "max_value": 100.0,
            "value_text": "65%",
            "color": "green",
            "segments": 4,
        },
        # Editorial 4: badge
        {
            "id": "bdg_ok",
            "type": "badge",
            "label": "ON SCHEDULE",
            "bg": "green",
            "fg": "white",
            "icon": "check",
        },
        # Container 3 (second card, depth 2)
        {
            "id": "right_card",
            "type": "card",
            "title": "Plan & Trends",
            "badge": "TODAY",
            "accent": "red",
            "bg": "white",
            "border_width": 2,
            "padding": 8,
            "header_filled": True,
            "children": ["bars_focus", "chk_tasks", "tl_agenda", "txt_note"],
        },
        # DataViz 5: bar_chart
        {
            "id": "bars_focus",
            "type": "bar_chart",
            "label": "Focus Hours",
            "bars": [
                {"label": "Mon", "value": 3.5, "color": "blue"},
                {"label": "Tue", "value": 4.2, "color": "green"},
                {"label": "Wed", "value": 2.8, "color": "red"},
                {"label": "Thu", "value": 5.0, "color": "black"},
            ],
            "unit": "h",
            "max_value": 6.0,
            "show_values": True,
            "default_color": "blue",
        },
        # DataViz 6: checklist
        {
            "id": "chk_tasks",
            "type": "checklist",
            "title": "Top Priorities",
            "compact": True,
            "items": [
                {"text": "Finalize e-ink layout pass", "state": "done", "meta": "09:00"},
                {"text": "Review Spectra 6 palette", "state": "active", "meta": "10:30"},
                {"text": "Check weather feed cache", "state": "todo", "meta": "14:00"},
                {"text": "Verify battery reserve", "state": "warn", "meta": "16:00"},
            ],
        },
        # DataViz 7: timeline
        {
            "id": "tl_agenda",
            "type": "timeline",
            "title": "Schedule",
            "events": [
                {
                    "time": "09:00",
                    "title": "Morning Standup",
                    "subtitle": "Room B",
                    "status": "past",
                    "accent": "muted",
                },
                {
                    "time": "11:00",
                    "title": "Hardware Review",
                    "subtitle": "Lab 2",
                    "status": "now",
                    "accent": "red",
                },
                {
                    "time": "15:00",
                    "title": "Demo Dry Run",
                    "subtitle": "Main Hall",
                    "status": "next",
                    "accent": "blue",
                },
            ],
        },
        # Editorial 5: text
        {
            "id": "txt_note",
            "type": "text",
            "content": "Clear contrast and generous margins keep e-ink readable across the room.",
            "variant": "caption",
            "color": "black",
            "align": "left",
            "max_lines": 2,
        },
        # Container 4: grid (depth 1)
        {
            "id": "bottom_grid",
            "type": "grid",
            "columns": 3,
            "gap": 8,
            "padding": 0,
            "equal_height": True,
            "children": ["kv_sys", "qt_daily", "qr_link"],
        },
        # DataViz 8: key_value_list
        {
            "id": "kv_sys",
            "type": "key_value_list",
            "title": "System",
            "compact": True,
            "striped": True,
            "items": [
                {"key": "Profile", "value": "inky-7.3", "value_color": "blue"},
                {"key": "Palette", "value": "6-ink", "value_color": "black"},
                {"key": "Status", "value": "Nominal", "value_color": "green"},
            ],
        },
        # Editorial 6: quote
        {
            "id": "qt_daily",
            "type": "quote",
            "text": "Good design is as little design as possible.",
            "attribution": "Dieter Rams",
            "accent": "yellow",
        },
        # DataViz 9: qr_code
        {
            "id": "qr_link",
            "type": "qr_code",
            "data": "https://example.com/wall-e",
            "label": "Open Companion",
            "fg": "black",
            "bg": "white",
        },
    ]

    return _base_doc(
        mode="morning_brief",
        title="Kitchen Sink All 19 Components",
        root_id="root",
        components=components,
        rationale="Exercises all 19 catalog primitives and all 8 color tokens.",
    )


def weather_icons_showcase_doc() -> dict[str, Any]:
    """Return a valid doc showcasing all 11 WeatherIconName values."""
    hero_ids: list[str] = []
    components: list[dict[str, Any]] = [
        {
            "id": "root",
            "type": "column",
            "children": ["hdr", "wx_grid"],
            "gap": 6,
            "padding": 6,
            "weights": [0.15, 0.85],
        },
        {
            "id": "hdr",
            "type": "header",
            "title": "All 11 Weather Icons",
            "accent": "blue",
            "show_rule": True,
        },
    ]
    hero_nodes: list[dict[str, Any]] = []
    for idx, icon in enumerate(WEATHER_ICONS):
        nid = f"wx_{idx}_{icon}"[:40]
        hero_ids.append(nid)
        hero_nodes.append(
            {
                "id": nid,
                "type": "weather_hero",
                "temp": f"{10 + idx} C",
                "condition": icon.replace("_", " ").title(),
                "icon": icon,
                "accent": "blue",
            }
        )
    components.append(
        {
            "id": "wx_grid",
            "type": "grid",
            "columns": 4,
            "gap": 6,
            "padding": 4,
            "equal_height": True,
            "children": hero_ids,
        }
    )
    components.extend(hero_nodes)
    return _base_doc(
        mode="weather",
        title="Weather Icons Showcase",
        root_id="root",
        components=components,
    )


def ui_icons_showcase_doc() -> dict[str, Any]:
    """Return a valid doc showcasing all 15 UI IconName values."""
    first_half = UI_ICONS[:8]
    second_half = UI_ICONS[8:]

    grid1_ids = [f"ui_{name}" for name in first_half]
    grid2_ids = [f"ui_{name}" for name in second_half]

    components: list[dict[str, Any]] = [
        {
            "id": "root",
            "type": "column",
            "children": ["hdr", "grid_a", "grid_b"],
            "gap": 8,
            "padding": 8,
            "weights": [0.2, 0.4, 0.4],
        },
        {
            "id": "hdr",
            "type": "header",
            "title": "All 15 UI Icons",
            "accent": "green",
            "show_rule": True,
        },
        {
            "id": "grid_a",
            "type": "grid",
            "columns": 4,
            "gap": 6,
            "children": grid1_ids,
        },
        {
            "id": "grid_b",
            "type": "grid",
            "columns": 4,
            "gap": 6,
            "children": grid2_ids,
        },
    ]

    for name in UI_ICONS:
        components.append(
            {
                "id": f"ui_{name}",
                "type": "badge",
                "label": name.upper(),
                "bg": "black",
                "fg": "white",
                "icon": name,
            }
        )

    return _base_doc(
        mode="paperzine",
        title="UI Icons Showcase",
        root_id="root",
        components=components,
    )


def qr_showcase_doc(
    data: str = "https://example.com/wall-e",
    label: str = "Scan for Wall-E",
    *,
    tiny: bool = False,
) -> dict[str, Any]:
    """Return a valid doc featuring a crisp QR code (or tiny constrained QR)."""
    if not tiny:
        components: list[dict[str, Any]] = [
            {
                "id": "root",
                "type": "column",
                "children": ["hdr", "qr_main"],
                "gap": 10,
                "padding": 16,
                "weights": [0.18, 0.82],
            },
            {
                "id": "hdr",
                "type": "header",
                "title": "Wall-E QR Link",
                "right_text": "EC-M",
                "accent": "blue",
            },
            {
                "id": "qr_main",
                "type": "qr_code",
                "data": data,
                "label": label,
                "fg": "black",
                "bg": "white",
            },
        ]
    else:
        # Place a long payload into a tight 4-column x 3-row grid cell to trigger qr_too_small
        long_data = (
            data
            if len(data) >= 160
            else "https://example.com/wall-e/very/long/path?"
            + "&".join(f"param{i}=value{i:03d}" for i in range(12))
        )[:250]
        cell_ids = [f"cell_{i}" for i in range(12)]
        components = [
            {
                "id": "root",
                "type": "column",
                "children": ["hdr", "tight_grid"],
                "gap": 4,
                "padding": 6,
                "weights": [0.25, 0.75],
            },
            {
                "id": "hdr",
                "type": "header",
                "title": "Constrained Tiny QR Cell",
                "subtitle": "Triggers graceful qr_too_small handling",
            },
            {
                "id": "tight_grid",
                "type": "grid",
                "columns": 4,
                "gap": 8,
                "padding": 8,
                "equal_height": True,
                "children": cell_ids,
            },
            {
                "id": "cell_0",
                "type": "qr_code",
                "data": long_data,
                "label": "Tiny QR",
                "fg": "black",
                "bg": "white",
            },
        ]
        for i in range(1, 12):
            components.append(
                {
                    "id": f"cell_{i}",
                    "type": "text",
                    "content": f"Filler cell {i}",
                    "variant": "caption",
                    "color": "black",
                }
            )

    return _base_doc(
        mode="paperzine",
        title="QR Code Showcase",
        root_id="root",
        components=components,
    )


def degenerate_charts_doc() -> dict[str, Any]:
    """Return a valid doc with constant/negative sparklines, all-zero bars, clamped progress."""
    components: list[dict[str, Any]] = [
        {
            "id": "root",
            "type": "column",
            "children": ["hdr", "chart_grid"],
            "gap": 8,
            "padding": 10,
            "weights": [0.16, 0.84],
        },
        {
            "id": "hdr",
            "type": "header",
            "title": "Degenerate Chart Boundaries",
            "accent": "blue",
        },
        {
            "id": "chart_grid",
            "type": "grid",
            "columns": 2,
            "gap": 10,
            "children": ["spark_flat", "spark_neg", "bar_zero", "prog_over"],
        },
        {
            "id": "spark_flat",
            "type": "sparkline",
            "label": "Flat Signal",
            "values": [20.0, 20.0, 20.0, 20.0, 20.0],
            "x_labels": ["T0", "T4"],
            "unit": "C",
            "color": "blue",
            "show_minmax": True,
            "fill_pattern": "stipple",
        },
        {
            "id": "spark_neg",
            "type": "sparkline",
            "label": "Sub-Zero Temp",
            "values": [-18.5, -15.0, -9.2, -4.0, 0.0],
            "x_labels": ["00h", "12h"],
            "unit": "C",
            "color": "red",
            "show_minmax": True,
            "fill_pattern": "none",
        },
        {
            "id": "bar_zero",
            "type": "bar_chart",
            "label": "Zero Rain",
            "bars": [
                {"label": "Mon", "value": 0.0, "color": "blue"},
                {"label": "Tue", "value": 0.0, "color": "blue"},
                {"label": "Wed", "value": 0.0, "color": "green"},
                {"label": "Thu", "value": 0.0, "color": "green"},
            ],
            "unit": "mm",
            "show_values": True,
            "default_color": "blue",
        },
        {
            "id": "prog_over",
            "type": "progress_bar",
            "label": "Over-Goal Clamped",
            "value": 150.0,
            "max_value": 100.0,
            "value_text": "150/100",
            "color": "green",
            "segments": 5,
        },
    ]
    return _base_doc(
        mode="focus_hud",
        title="Degenerate Charts",
        root_id="root",
        components=components,
    )


def dark_theme_doc() -> dict[str, Any]:
    """Return a valid high-contrast dark-canvas doc using muted stipple and all inks."""
    components: list[dict[str, Any]] = [
        {
            "id": "root",
            "type": "column",
            "children": ["hdr", "row_main", "bnr_warn"],
            "gap": 10,
            "padding": 12,
            "bg": "black",
            "weights": [0.2, 0.62, 0.18],
        },
        {
            "id": "hdr",
            "type": "header",
            "title": "Night Focus Poster",
            "subtitle": "Dark canvas + 2x2 Bayer muted stipple",
            "right_text": "22:00",
            "accent": "yellow",
            "show_rule": True,
        },
        {
            "id": "row_main",
            "type": "row",
            "children": ["card_left", "card_right"],
            "gap": 10,
        },
        {
            "id": "card_left",
            "type": "card",
            "title": "Telemetry",
            "badge": "NIGHT",
            "accent": "yellow",
            "bg": "black",
            "border_width": 2,
            "padding": 10,
            "children": ["txt_light", "spark_dark"],
        },
        {
            "id": "txt_light",
            "type": "text",
            "content": "Crisp white ink and muted Bayer halftone stipple on black canvas.",
            "variant": "body",
            "color": "white",
            "max_lines": 3,
        },
        {
            "id": "spark_dark",
            "type": "sparkline",
            "label": "Quiet Hours",
            "values": [10.0, 22.0, 35.0, 28.0, 40.0],
            "color": "yellow",
            "fill_pattern": "stipple",
        },
        {
            "id": "card_right",
            "type": "card",
            "title": "Palette Check",
            "accent": "green",
            "bg": "muted",
            "border_width": 2,
            "padding": 10,
            "children": ["bdg_red", "bdg_green", "bdg_blue"],
        },
        {
            "id": "bdg_red",
            "type": "badge",
            "label": "ALERT INK",
            "bg": "red",
            "fg": "white",
            "icon": "flame",
        },
        {
            "id": "bdg_green",
            "type": "badge",
            "label": "ACTIVE INK",
            "bg": "green",
            "fg": "white",
            "icon": "bolt",
        },
        {
            "id": "bdg_blue",
            "type": "badge",
            "label": "INFO INK",
            "bg": "blue",
            "fg": "white",
            "icon": "moon_clear",
        },
        {
            "id": "bnr_warn",
            "type": "banner",
            "title": "Dark mode contrast verified",
            "severity": "warn",
            "icon": "alert",
        },
    ]
    return _base_doc(
        mode="focus_hud",
        title="Dark Theme Stipple",
        root_id="root",
        theme={
            "canvas_bg": "black",
            "accent": "yellow",
            "style": "poster",
            "border_ink": "white",
        },
        components=components,
    )


def extreme_overflow_doc() -> dict[str, Any]:
    """Return a valid dense doc stressing text wrapping, compaction, and truncation."""
    long_prose = (
        "Wall-E declarative generative UI gracefully wraps, compacts, and truncates "
        "dense text blocks when constrained by compact reflective Spectra 6 screens. "
    ) * 4
    long_prose = long_prose[:600]
    unbroken_token = "SUPERLONGUNBROKENTOKEN" * 3 + "12345678901234"
    unbroken_token = unbroken_token[:80]

    components: list[dict[str, Any]] = [
        {
            "id": "root",
            "type": "column",
            "children": ["hdr", "dense_row"],
            "gap": 4,
            "padding": 6,
            "weights": [0.12, 0.88],
        },
        {
            "id": "hdr",
            "type": "header",
            "title": "Extreme Overflow Stress Test",
            "subtitle": "Max-length text, unbroken token, full lists",
            "right_text": "MAX",
        },
        {
            "id": "dense_row",
            "type": "row",
            "children": ["col_left", "col_right"],
            "gap": 6,
        },
        {
            "id": "col_left",
            "type": "column",
            "children": ["txt_600", "txt_unbroken", "chk_10"],
            "gap": 4,
        },
        {
            "id": "txt_600",
            "type": "text",
            "content": long_prose,
            "variant": "body",
            "color": "black",
            "max_lines": 12,
        },
        {
            "id": "txt_unbroken",
            "type": "text",
            "content": unbroken_token,
            "variant": "mono",
            "color": "blue",
            "max_lines": 2,
        },
        {
            "id": "chk_10",
            "type": "checklist",
            "title": "Ten Items",
            "compact": False,
            "items": [
                {
                    "text": f"Checklist item number {i + 1} with extra detail to wrap",
                    "state": ("done", "active", "todo", "warn")[i % 4],
                    "meta": f"T+{i:02d}m",
                }
                for i in range(10)
            ],
        },
        {
            "id": "col_right",
            "type": "column",
            "children": ["tl_8", "kv_10"],
            "gap": 4,
        },
        {
            "id": "tl_8",
            "type": "timeline",
            "title": "Eight Events",
            "events": [
                {
                    "time": f"{8 + i:02d}:00",
                    "title": f"Scheduled Milestone Session {i + 1}",
                    "subtitle": f"Conference Room {i + 1}",
                    "status": ("past", "now", "next", "future")[min(3, i)],
                }
                for i in range(8)
            ],
        },
        {
            "id": "kv_10",
            "type": "key_value_list",
            "title": "Ten KV Pairs",
            "compact": False,
            "striped": True,
            "items": [
                {"key": f"Metric Key {i + 1}", "value": f"Detailed value entry #{i + 1}"}
                for i in range(10)
            ],
        },
    ]

    return _base_doc(
        mode="morning_brief",
        title="Extreme Overflow Document",
        root_id="root",
        components=components,
    )


def weighted_layout_doc(weights: list[float] | None = None) -> dict[str, Any]:
    """Return a valid doc with a weighted row of cards."""
    w = list(weights) if weights is not None else [1.0, 2.0, 1.0]
    card_ids = [f"wcard_{i}" for i in range(len(w))]
    components: list[dict[str, Any]] = [
        {
            "id": "root",
            "type": "row",
            "children": card_ids,
            "weights": w,
            "gap": 8,
            "padding": 10,
        }
    ]
    for i, weight in enumerate(w):
        cid = f"wcard_{i}"
        tid = f"wtxt_{i}"
        components.append(
            {
                "id": cid,
                "type": "card",
                "title": f"Slot {i + 1}",
                "padding": 8,
                "children": [tid],
            }
        )
        components.append(
            {
                "id": tid,
                "type": "text",
                "content": f"Weight {weight}",
                "variant": "h2",
                "color": "black",
            }
        )
    return _base_doc(
        mode="focus_hud",
        title="Weighted Row Layout",
        root_id="root",
        components=components,
    )


def grid_layout_doc(columns: int = 3, item_count: int = 6) -> dict[str, Any]:
    """Return a valid doc with an N-column grid of KPI metrics."""
    item_ids = [f"gitem_{i}" for i in range(item_count)]
    components: list[dict[str, Any]] = [
        {
            "id": "root",
            "type": "grid",
            "columns": columns,
            "gap": 8,
            "padding": 10,
            "equal_height": True,
            "children": item_ids,
        }
    ]
    for i in range(item_count):
        components.append(
            {
                "id": f"gitem_{i}",
                "type": "kpi_metric",
                "label": f"KPI {i + 1}",
                "value": str((i + 1) * 10),
                "unit": "%",
                "value_color": "blue" if i % 2 == 0 else "black",
            }
        )
    return _base_doc(
        mode="focus_hud",
        title=f"Grid {columns}x{item_count}",
        root_id="root",
        components=components,
    )


def max_depth_doc(depth: int) -> dict[str, Any]:
    """Build a chain of ``depth`` nested column containers ending in a text leaf.

    With ``depth=5`` (5 containers + 1 leaf): valid under both 0-indexed (depth 5)
    and 1-indexed (depth 6) definitions.
    With ``depth=8`` (8 containers + 1 leaf): invalid (>6) under both definitions.
    """
    if depth < 1:
        raise ValueError("depth must be >= 1")

    components: list[dict[str, Any]] = []
    for level in range(depth):
        cid = f"lvl_{level}"
        child_id = f"lvl_{level + 1}" if level + 1 < depth else "leaf_text"
        components.append(
            {
                "id": cid,
                "type": "column",
                "children": [child_id],
                "padding": 2,
                "gap": 0,
            }
        )
    components.append(
        {
            "id": "leaf_text",
            "type": "text",
            "content": f"Nested at container depth {depth}",
            "variant": "body",
            "color": "black",
        }
    )
    return _base_doc(
        mode="paperzine",
        title=f"Depth {depth} Tree",
        root_id="lvl_0",
        components=components,
    )


def n_nodes_doc(count: int) -> dict[str, Any]:
    """Build a balanced tree with EXACTLY ``count`` total components (depth <= 2).

    Keeps every container's ``children`` list strictly within 1..12 so node-count
    limits (e.g., 60 valid vs 61 invalid) are tested in isolation from children bounds.
    """
    if count < 2:
        raise ValueError("count must be >= 2 to include a root container and at least 1 leaf")

    components: list[dict[str, Any]] = []
    if count <= 13:
        leaf_ids = [f"leaf_{i}" for i in range(count - 1)]
        components.append({"id": "root", "type": "column", "children": leaf_ids, "gap": 2})
        for i, lid in enumerate(leaf_ids):
            components.append(
                {
                    "id": lid,
                    "type": "text",
                    "content": f"Node {i + 1}",
                    "variant": "caption",
                    "color": "black",
                }
            )
    else:
        groups = math.ceil((count - 1) / 13)
        if groups > 12:
            raise ValueError(f"count={count} exceeds 2-level 12-way fanout capacity (157)")
        leaves_total = count - 1 - groups
        group_ids = [f"grp_{g}" for g in range(groups)]
        components.append({"id": "root", "type": "column", "children": group_ids, "gap": 2})

        base_per_group, remainder = divmod(leaves_total, groups)
        leaf_idx = 0
        for g in range(groups):
            n_leaves = base_per_group + (1 if g < remainder else 0)
            g_children = [f"leaf_{leaf_idx + k}" for k in range(n_leaves)]
            components.append(
                {"id": f"grp_{g}", "type": "column", "children": g_children, "gap": 1}
            )
            for lid in g_children:
                components.append(
                    {
                        "id": lid,
                        "type": "text",
                        "content": f"Item {leaf_idx + 1}",
                        "variant": "caption",
                        "color": "black",
                    }
                )
                leaf_idx += 1

    return _base_doc(
        mode="paperzine",
        title=f"Node Count {count}",
        root_id="root",
        components=components,
    )


# ---------------------------------------------------------------------------
# Invalid SurfaceDocument Builders (Tier 2 Negative Validation Tests)
# ---------------------------------------------------------------------------


def cycle_doc(
    kind: Literal["self", "two_node", "three_node"] = "two_node",
) -> dict[str, Any]:
    """Return an invalid document containing a container graph cycle."""
    if kind == "self":
        comps = [{"id": "root", "type": "column", "children": ["root"]}]
    elif kind == "two_node":
        comps = [
            {"id": "root", "type": "column", "children": ["node_a"]},
            {"id": "node_a", "type": "column", "children": ["root"]},
        ]
    elif kind == "three_node":
        comps = [
            {"id": "root", "type": "column", "children": ["node_a"]},
            {"id": "node_a", "type": "column", "children": ["node_b"]},
            {"id": "node_b", "type": "column", "children": ["node_a"]},
        ]
    else:
        raise ValueError(f"Unsupported cycle kind: {kind!r}")
    return _base_doc(title=f"Cycle {kind}", root_id="root", components=comps)


def dangling_child_doc() -> dict[str, Any]:
    """Return an invalid document referencing a non-existent child ID."""
    return _base_doc(
        title="Dangling Child",
        root_id="root",
        components=[
            {"id": "root", "type": "column", "children": ["missing_child_id"]},
        ],
    )


def duplicate_id_doc() -> dict[str, Any]:
    """Return an invalid document with duplicate component IDs."""
    return _base_doc(
        title="Duplicate IDs",
        root_id="root",
        components=[
            {"id": "root", "type": "column", "children": ["dup"]},
            {"id": "dup", "type": "text", "content": "First copy"},
            {"id": "dup", "type": "text", "content": "Second copy"},
        ],
    )


def orphan_node_doc() -> dict[str, Any]:
    """Return a document with an unreachable orphan component."""
    return _base_doc(
        title="Orphan Node",
        root_id="root",
        components=[
            {"id": "root", "type": "column", "children": ["visible"]},
            {"id": "visible", "type": "text", "content": "Reachable text"},
            {"id": "orphan_1", "type": "text", "content": "Unreachable orphan"},
        ],
    )


def non_container_root_doc() -> dict[str, Any]:
    """Return an invalid document whose root_id points to a leaf component."""
    return _base_doc(
        title="Non-Container Root",
        root_id="leaf_root",
        components=[
            {"id": "leaf_root", "type": "text", "content": "Not a container"},
        ],
    )


def unknown_type_doc() -> dict[str, Any]:
    """Return an invalid document containing an unregistered component type."""
    return _base_doc(
        title="Unknown Type",
        root_id="root",
        components=[
            {"id": "root", "type": "column", "children": ["bad_widget"]},
            {"id": "bad_widget", "type": "video_player", "src": "https://example.com/v.mp4"},
        ],
    )


def extra_field_doc(
    target: Literal["document", "theme", "component"] = "component",
) -> dict[str, Any]:
    """Return an invalid document violating ``extra='forbid'``."""
    doc = minimal_valid_doc()
    if target == "document":
        doc["unexpected_envelope_key"] = "forbidden"
    elif target == "theme":
        doc["theme"]["unexpected_theme_key"] = "forbidden"
    elif target == "component":
        doc["components"][1]["onclick"] = "alert(1)"
    else:
        raise ValueError(f"Unsupported extra_field target: {target!r}")
    return doc


def raw_hex_color_doc() -> dict[str, Any]:
    """Return an invalid document supplying a raw hex color instead of a ColorToken."""
    doc = minimal_valid_doc()
    doc["components"][1]["color"] = "#FF00AA"
    return doc


def unsafe_qr_doc(scheme: str = "javascript:alert(1)") -> dict[str, Any]:
    """Return an invalid document containing a dangerous QR URI scheme."""
    return _base_doc(
        title="Unsafe QR",
        root_id="root",
        components=[
            {"id": "root", "type": "column", "children": ["bad_qr"]},
            {
                "id": "bad_qr",
                "type": "qr_code",
                "data": scheme,
                "label": "Unsafe Link",
                "fg": "black",
                "bg": "white",
            },
        ],
    )


def illegible_contrast_doc(
    kind: Literal["same_ink", "yellow_on_white_body"] = "same_ink",
) -> dict[str, Any]:
    """Return a document with an e-ink legibility/contrast violation."""
    if kind == "same_ink":
        return _base_doc(
            title="Same Ink Contrast Violation",
            root_id="root",
            theme={
                "canvas_bg": "white",
                "accent": "blue",
                "style": "editorial",
                "border_ink": "black",
            },
            components=[
                {"id": "root", "type": "column", "children": ["invisible_txt"], "bg": "white"},
                {
                    "id": "invisible_txt",
                    "type": "text",
                    "content": "White text on white canvas is invisible.",
                    "variant": "body",
                    "color": "white",
                },
            ],
        )
    if kind == "yellow_on_white_body":
        return _base_doc(
            title="Yellow on White Body",
            root_id="root",
            theme={
                "canvas_bg": "white",
                "accent": "yellow",
                "style": "editorial",
                "border_ink": "black",
            },
            components=[
                {"id": "root", "type": "column", "children": ["low_contrast_txt"], "bg": "white"},
                {
                    "id": "low_contrast_txt",
                    "type": "text",
                    "content": "Yellow small body text on white is illegible on e-ink.",
                    "variant": "body",
                    "color": "yellow",
                },
            ],
        )
    raise ValueError(f"Unsupported contrast violation kind: {kind!r}")


def invalid_numeric_doc(
    kind: Literal[
        "weights_mismatch",
        "zero_max_progress",
        "negative_bar",
        "non_positive_weight",
        "nan_sparkline",
        "inf_sparkline",
    ] = "weights_mismatch",
) -> dict[str, Any]:
    """Return an invalid document violating numeric/weights/finiteness constraints."""
    if kind == "weights_mismatch":
        return _base_doc(
            title="Weights Mismatch",
            root_id="root",
            components=[
                {
                    "id": "root",
                    "type": "row",
                    "children": ["t1", "t2"],
                    "weights": [1.0, 2.0, 3.0],
                },
                {"id": "t1", "type": "text", "content": "One"},
                {"id": "t2", "type": "text", "content": "Two"},
            ],
        )
    if kind == "non_positive_weight":
        return _base_doc(
            title="Non-Positive Weight",
            root_id="root",
            components=[
                {
                    "id": "root",
                    "type": "row",
                    "children": ["t1", "t2"],
                    "weights": [1.0, 0.0],
                },
                {"id": "t1", "type": "text", "content": "One"},
                {"id": "t2", "type": "text", "content": "Two"},
            ],
        )
    if kind == "zero_max_progress":
        return _base_doc(
            title="Zero Max Progress",
            root_id="root",
            components=[
                {"id": "root", "type": "column", "children": ["p1"]},
                {
                    "id": "p1",
                    "type": "progress_bar",
                    "label": "Broken",
                    "value": 10.0,
                    "max_value": 0.0,
                },
            ],
        )
    if kind == "negative_bar":
        return _base_doc(
            title="Negative Bar Value",
            root_id="root",
            components=[
                {"id": "root", "type": "column", "children": ["b1"]},
                {
                    "id": "b1",
                    "type": "bar_chart",
                    "label": "Negative",
                    "bars": [{"label": "Mon", "value": -5.0}],
                },
            ],
        )
    if kind == "nan_sparkline":
        return _base_doc(
            title="NaN Sparkline",
            root_id="root",
            components=[
                {"id": "root", "type": "column", "children": ["s1"]},
                {
                    "id": "s1",
                    "type": "sparkline",
                    "label": "Broken NaN",
                    "values": [1.0, float("nan"), 3.0],
                },
            ],
        )
    if kind == "inf_sparkline":
        return _base_doc(
            title="Inf Sparkline",
            root_id="root",
            components=[
                {"id": "root", "type": "column", "children": ["s1"]},
                {
                    "id": "s1",
                    "type": "sparkline",
                    "label": "Broken Inf",
                    "values": [1.0, float("inf"), 3.0],
                },
            ],
        )
    raise ValueError(f"Unsupported invalid numeric kind: {kind!r}")


def oversized_bounds_doc(
    kind: Literal[
        "title_too_long",
        "checklist_too_many",
        "bad_id_slug",
        "bad_refresh_hint",
        "invalid_schema_version",
        "invalid_icon",
        "empty_components",
    ] = "title_too_long",
) -> dict[str, Any]:
    """Return an invalid document violating string/collection/ID/version bounds."""
    if kind == "title_too_long":
        return minimal_valid_doc(title="T" * 120)
    if kind == "checklist_too_many":
        return _base_doc(
            title="Too Many Checklist Items",
            root_id="root",
            components=[
                {"id": "root", "type": "column", "children": ["chk"]},
                {
                    "id": "chk",
                    "type": "checklist",
                    "items": [{"text": f"Item {i}", "state": "todo"} for i in range(11)],
                },
            ],
        )
    if kind == "bad_id_slug":
        return _base_doc(
            title="Invalid Slug",
            root_id="root",
            components=[
                {"id": "root", "type": "column", "children": ["bad id!"]},
                {"id": "bad id!", "type": "text", "content": "Invalid ID characters"},
            ],
        )
    if kind == "bad_refresh_hint":
        return minimal_valid_doc(refresh_hint_minutes=9999)
    if kind == "invalid_schema_version":
        return minimal_valid_doc(schema_version="2.0")
    if kind == "invalid_icon":
        return _base_doc(
            title="Invalid Icon",
            root_id="root",
            components=[
                {"id": "root", "type": "column", "children": ["bdg"]},
                {
                    "id": "bdg",
                    "type": "badge",
                    "label": "Unknown Icon",
                    "icon": "nonexistent_rocket_icon",
                },
            ],
        )
    if kind == "empty_components":
        return _base_doc(title="Empty Components", root_id="root", components=[])
    raise ValueError(f"Unsupported oversized_bounds kind: {kind!r}")
