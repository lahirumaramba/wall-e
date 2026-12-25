"""Unit tests for the two-pass deterministic constraint layout solver (F14 & F16)."""

from __future__ import annotations

from typing import Any

import pytest

from genui.config import DISPLAY_PROFILES, DisplayProfile, Mode
from genui.renderer import (
    LayoutResult,
    LayoutTrace,
    Rect,
    compute_card_chrome,
    compute_card_header_height,
    solve_layout,
)
from genui.renderer.fonts import get_font, line_height, scale_px
from genui.renderer.layout import checklist_metrics, kv_metrics, timeline_event_height
from genui.schema import (
    CONTAINER_TYPES,
    CardComponent,
    ColumnComponent,
    RowComponent,
    SurfaceDocument,
    TextComponent,
    ThemeSpec,
    TimelineEvent,
    validate_document,
)


def _doc(
    components: list[dict[str, Any]],
    *,
    root_id: str = "root",
    mode: str = "weather",
    theme: dict[str, Any] | None = None,
) -> SurfaceDocument:
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "mode": mode,
        "title": "Layout Test Surface",
        "root_id": root_id,
        "components": components,
    }
    if theme is not None:
        payload["theme"] = theme
    return SurfaceDocument.model_validate(payload)


def _assert_geometry_invariants(
    doc: SurfaceDocument, profile: DisplayProfile, res: LayoutResult
) -> None:
    """Assert every unconditional layout invariant across all placed boxes and leaves."""
    canvas = Rect(x=0, y=0, w=profile.width, h=profile.height)
    assert res.trace.profile == profile.name
    assert res.trace.canvas_width == profile.width
    assert res.trace.canvas_height == profile.height
    assert res.trace.node_count == len(res.trace.nodes) == len(res.boxes)
    assert res.trace.truncated_count == sum(1 for n in res.trace.nodes if n.truncated)
    assert 0.0 <= res.trace.utilization_pct <= 100.0

    for nid, rect in res.boxes.items():
        assert rect.x >= 0 and rect.y >= 0
        assert rect.w >= 0 and rect.h >= 0
        assert canvas.contains(rect), f"{nid} rect {rect} escapes canvas {canvas}"

    comp_map = doc.component_map()
    # Parent containment + pairwise sibling non-overlap (for valid placed tree children)
    claimed_children: set[str] = {doc.root_id}
    for node in res.trace.nodes:
        nid = node.id
        rect = res.boxes[nid]
        comp = comp_map.get(nid)
        if comp is None or comp.type not in CONTAINER_TYPES:
            continue
        placed_children: list[str] = []
        raw_children = comp.children if isinstance(comp.children, (list, tuple)) else ()
        for cid in raw_children:
            if isinstance(cid, str) and cid in res.boxes and cid not in claimed_children:
                claimed_children.add(cid)
                placed_children.append(cid)
        for cid in placed_children:
            assert rect.contains(res.boxes[cid]), f"Child {cid} escapes parent {nid}"
        for i in range(len(placed_children)):
            for j in range(i + 1, len(placed_children)):
                c1, c2 = placed_children[i], placed_children[j]
                assert not res.boxes[c1].intersects(res.boxes[c2]), (
                    f"Siblings {c1} and {c2} overlap: {res.boxes[c1]} vs {res.boxes[c2]}"
                )

    # Global pairwise leaf non-overlap
    leaf_ids = [
        n.id for n in res.trace.nodes if n.type not in CONTAINER_TYPES and not n.rect.is_empty
    ]
    for i in range(len(leaf_ids)):
        for j in range(i + 1, len(leaf_ids)):
            l1, l2 = leaf_ids[i], leaf_ids[j]
            assert not res.boxes[l1].intersects(res.boxes[l2]), (
                f"Leaves {l1} and {l2} overlap: {res.boxes[l1]} vs {res.boxes[l2]}"
            )


def _sample_dashboard_doc() -> SurfaceDocument:
    return _doc(
        [
            {
                "id": "root",
                "type": "column",
                "padding": 12,
                "gap": 10,
                "children": ["hdr", "main_row", "foot_prog"],
            },
            {
                "id": "hdr",
                "type": "header",
                "kicker": "DAILY BRIEFING",
                "title": "San Francisco Weather",
                "subtitle": "Clear skies with light coastal breeze",
                "right_text": "08:30",
            },
            {
                "id": "main_row",
                "type": "row",
                "gap": 12,
                "weights": [3, 2],
                "children": ["left_card", "right_card"],
            },
            {
                "id": "left_card",
                "type": "card",
                "title": "Current Conditions",
                "badge": "LIVE",
                "children": ["hero", "spark"],
            },
            {
                "id": "hero",
                "type": "weather_hero",
                "temp": "18°C",
                "condition": "Partly Cloudy",
                "icon": "partly_cloudy",
                "feels_like": "Feels 17°",
                "high_low": "H 21° / L 12°",
                "location": "San Francisco",
            },
            {
                "id": "spark",
                "type": "sparkline",
                "label": "Hourly Temp",
                "values": [13.0, 14.5, 16.0, 18.0, 20.5, 21.0, 19.0, 16.5],
                "x_labels": ["6a", "12p", "6p"],
                "unit": "°C",
            },
            {
                "id": "right_card",
                "type": "card",
                "title": "Metrics & Link",
                "children": ["kv", "qr"],
            },
            {
                "id": "kv",
                "type": "key_value_list",
                "items": [
                    {"key": "Humidity", "value": "64%"},
                    {"key": "Wind", "value": "14 km/h"},
                    {"key": "UV Index", "value": "5", "value_color": "red"},
                ],
                "striped": True,
            },
            {
                "id": "qr",
                "type": "qr_code",
                "data": "https://open-meteo.com",
                "label": "Full forecast",
            },
            {
                "id": "foot_prog",
                "type": "progress_bar",
                "label": "Daylight Progress",
                "value": 6.5,
                "max_value": 12.0,
                "segments": 6,
            },
        ]
    )


class TestProfilesAndBounds:
    @pytest.mark.parametrize("profile_name", list(DISPLAY_PROFILES.keys()))
    def test_all_four_profiles_respect_bounds_and_invariants(self, profile_name: str) -> None:
        doc = _sample_dashboard_doc()
        assert validate_document(doc).valid
        profile = DISPLAY_PROFILES[profile_name]
        res = solve_layout(doc, profile)
        _assert_geometry_invariants(doc, profile, res)
        assert res.trace.node_count == len(doc.components)
        assert res.trace.utilization_pct > 10.0

    def test_tiny_custom_profile_never_crashes(self) -> None:
        doc = _sample_dashboard_doc()
        tiny = DisplayProfile(
            name="tiny-100x60", width=100, height=60, ppi=100, colors=6, scale=0.75
        )
        res = solve_layout(doc, tiny)
        _assert_geometry_invariants(doc, tiny, res)
        assert res.trace.truncated_count > 0
        assert len(res.trace.warnings) > 0


class TestContainerGeometry:
    def test_column_weights_gap_padding_and_border(self) -> None:
        doc = _doc(
            [
                {
                    "id": "root",
                    "type": "column",
                    "padding": 10,
                    "border": 2,
                    "gap": 12,
                    "weights": [1, 3],
                    "children": ["top", "bot"],
                },
                {"id": "top", "type": "text", "content": "Top block"},
                {"id": "bot", "type": "text", "content": "Bottom block"},
            ]
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        res = solve_layout(doc, profile)
        _assert_geometry_invariants(doc, profile, res)

        top = res.boxes["top"]
        bot = res.boxes["bot"]
        # Inset = border(2) + padding(10) = 12 at scale=1.0
        assert top.x == 12
        assert top.y == 12
        assert bot.y - top.bottom == 12
        # Available inner height = 480 - 24 - 12 = 444 -> 1:3 split = 111 and 333
        assert top.h == 111
        assert bot.h == 333

    def test_row_weights_and_unweighted_flex_split(self) -> None:
        weighted = _doc(
            [
                {
                    "id": "root",
                    "type": "row",
                    "padding": 10,
                    "gap": 10,
                    "weights": [2, 1],
                    "children": ["a", "b"],
                },
                {"id": "a", "type": "card", "children": ["t1"]},
                {"id": "t1", "type": "text", "content": "Left"},
                {"id": "b", "type": "card", "children": ["t2"]},
                {"id": "t2", "type": "text", "content": "Right"},
            ]
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        res = solve_layout(weighted, profile)
        _assert_geometry_invariants(weighted, profile, res)
        # Inner w = 800 - 20 = 780; minus gap 10 = 770 -> 2:1 = 513 and 257
        assert res.boxes["a"].w == 513
        assert res.boxes["b"].w == 257
        assert res.boxes["b"].x == res.boxes["a"].right + 10

        # Unweighted flex siblings should split evenly without false overflow
        unweighted = _doc(
            [
                {"id": "root", "type": "row", "gap": 10, "children": ["c1", "c2"]},
                {"id": "c1", "type": "card", "children": ["x1"]},
                {"id": "x1", "type": "text", "content": "Card one"},
                {"id": "c2", "type": "card", "children": ["x2"]},
                {"id": "x2", "type": "text", "content": "Card two"},
            ]
        )
        res_u = solve_layout(unweighted, profile)
        _assert_geometry_invariants(unweighted, profile, res_u)
        assert abs(res_u.boxes["c1"].w - res_u.boxes["c2"].w) <= 1
        assert not any(w.kind == "overflow" for w in res_u.trace.warnings)

    def test_grid_equal_vs_variable_height_and_wrap_math(self) -> None:
        def make_grid(equal_height: bool) -> SurfaceDocument:
            return _doc(
                [
                    {
                        "id": "root",
                        "type": "grid",
                        "columns": 2,
                        "gap": 8,
                        "padding": 8,
                        "equal_height": equal_height,
                        "children": ["t1", "t2", "t3", "t4", "t5"],
                    },
                    {"id": "t1", "type": "text", "content": "Short"},
                    {"id": "t2", "type": "text", "content": "Short"},
                    {
                        "id": "t3",
                        "type": "text",
                        "content": "Tall paragraph " * 25,
                        "max_lines": 6,
                    },
                    {"id": "t4", "type": "text", "content": "Short"},
                    {"id": "t5", "type": "text", "content": "Row 3 item"},
                ]
            )

        profile = DISPLAY_PROFILES["inky-7.3"]
        res_eq = solve_layout(make_grid(True), profile)
        _assert_geometry_invariants(make_grid(True), profile, res_eq)
        # 5 children in 2 columns -> 3 rows, all equal height
        assert res_eq.boxes["t1"].h == res_eq.boxes["t3"].h == res_eq.boxes["t5"].h
        assert res_eq.boxes["t1"].y == res_eq.boxes["t2"].y
        assert res_eq.boxes["t3"].y > res_eq.boxes["t1"].bottom
        assert res_eq.boxes["t5"].y > res_eq.boxes["t3"].bottom

        res_var = solve_layout(make_grid(False), profile)
        _assert_geometry_invariants(make_grid(False), profile, res_var)
        # Row 2 (t3) is much taller than Row 1 (t1)
        assert res_var.boxes["t3"].h > res_var.boxes["t1"].h

    def test_card_header_deduction_matches_shared_chrome_helper(self) -> None:
        with_hdr = _doc(
            [
                {
                    "id": "root",
                    "type": "card",
                    "title": "Card Title",
                    "badge": "NEW",
                    "border_width": 2,
                    "padding": 10,
                    "children": ["body"],
                },
                {"id": "body", "type": "text", "content": "Inside card"},
            ]
        )
        no_hdr = _doc(
            [
                {
                    "id": "root",
                    "type": "card",
                    "border_width": 2,
                    "padding": 10,
                    "children": ["body"],
                },
                {"id": "body", "type": "text", "content": "Inside card"},
            ]
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        r_hdr = solve_layout(with_hdr, profile)
        r_no = solve_layout(no_hdr, profile)
        _assert_geometry_invariants(with_hdr, profile, r_hdr)
        _assert_geometry_invariants(no_hdr, profile, r_no)

        card_comp = with_hdr.root_component()
        expected_hh = compute_card_header_height(card_comp, with_hdr.theme, profile.scale)  # type: ignore[arg-type]
        assert expected_hh > 0
        assert r_hdr.boxes["body"].y - r_no.boxes["body"].y == expected_hh


class TestIntrinsicMeasurement:
    def test_text_wraps_taller_in_narrow_column_capped_by_max_lines(self) -> None:
        long_text = "Declarative e-ink interfaces stay crisp when text wraps cleanly. " * 6
        wide_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["t"]},
                {"id": "t", "type": "text", "content": long_text, "max_lines": 6},
            ]
        )
        narrow_doc = _doc(
            [
                {"id": "root", "type": "row", "weights": [1, 3], "children": ["t", "spacer"]},
                {"id": "t", "type": "text", "content": long_text, "max_lines": 6},
                {"id": "spacer", "type": "text", "content": "Spacer"},
            ]
        )
        capped_doc = _doc(
            [
                {"id": "root", "type": "row", "weights": [1, 3], "children": ["t", "spacer"]},
                {"id": "t", "type": "text", "content": long_text, "max_lines": 2},
                {"id": "spacer", "type": "text", "content": "Spacer"},
            ]
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        r_wide = solve_layout(wide_doc, profile)
        r_narrow = solve_layout(narrow_doc, profile)
        r_capped = solve_layout(capped_doc, profile)

        assert r_narrow.boxes["t"].h > r_wide.boxes["t"].h
        assert r_narrow.boxes["t"].h > r_capped.boxes["t"].h
        # Capped text should flag truncated=True
        capped_trace = next(n for n in r_capped.trace.nodes if n.id == "t")
        assert capped_trace.truncated is True

    def test_header_grows_with_kicker_and_subtitle(self) -> None:
        minimal = _doc(
            [
                {"id": "root", "type": "column", "children": ["h"]},
                {"id": "h", "type": "header", "title": "Headline"},
            ]
        )
        rich = _doc(
            [
                {"id": "root", "type": "column", "children": ["h"]},
                {
                    "id": "h",
                    "type": "header",
                    "kicker": "EDITION 42",
                    "title": "Headline",
                    "subtitle": "Subheading line beneath title",
                },
            ]
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        assert (
            solve_layout(rich, profile).boxes["h"].h > solve_layout(minimal, profile).boxes["h"].h
        )

    def test_checklist_compact_vs_normal_and_vertical_divider(self) -> None:
        items = [{"text": f"Task item {i}", "state": "todo"} for i in range(4)]
        doc_normal = _doc(
            [
                {"id": "root", "type": "column", "children": ["cl", "fill"]},
                {"id": "cl", "type": "checklist", "items": items, "compact": False},
                {"id": "fill", "type": "card", "children": ["x"]},
                {"id": "x", "type": "text", "content": "Filler"},
            ]
        )
        doc_compact = _doc(
            [
                {"id": "root", "type": "column", "children": ["cl", "fill"]},
                {"id": "cl", "type": "checklist", "items": items, "compact": True},
                {"id": "fill", "type": "card", "children": ["x"]},
                {"id": "x", "type": "text", "content": "Filler"},
            ]
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        assert (
            solve_layout(doc_normal, profile).boxes["cl"].h
            > solve_layout(doc_compact, profile).boxes["cl"].h
        )

        # Vertical divider inside a row should stay narrow while siblings expand
        vdiv_doc = _doc(
            [
                {"id": "root", "type": "row", "gap": 8, "children": ["l", "div", "r"]},
                {"id": "l", "type": "card", "children": ["lt"]},
                {"id": "lt", "type": "text", "content": "Left"},
                {"id": "div", "type": "divider", "orientation": "vertical", "thickness": 2},
                {"id": "r", "type": "card", "children": ["rt"]},
                {"id": "rt", "type": "text", "content": "Right"},
            ]
        )
        r_div = solve_layout(vdiv_doc, profile)
        _assert_geometry_invariants(vdiv_doc, profile, r_div)
        assert r_div.boxes["div"].w <= 8
        assert r_div.boxes["l"].w > 350
        assert r_div.boxes["r"].w > 350

    def test_qr_intrinsic_size_scales_with_payload_version(self) -> None:
        short_qr = _doc(
            [
                {"id": "root", "type": "row", "children": ["q", "t"]},
                {"id": "q", "type": "qr_code", "data": "hi"},
                {"id": "t", "type": "text", "content": "Short QR"},
            ]
        )
        long_qr = _doc(
            [
                {"id": "root", "type": "row", "children": ["q", "t"]},
                {"id": "q", "type": "qr_code", "data": "https://example.com/" + "x" * 160},
                {"id": "t", "type": "text", "content": "Long QR"},
            ]
        )
        profile = DISPLAY_PROFILES["inky-7.3"]
        assert (
            solve_layout(long_qr, profile).boxes["q"].w
            > solve_layout(short_qr, profile).boxes["q"].w
        )


class TestOverflowCompactionAndDefensiveSanitization:
    def test_12_item_column_overflows_gracefully_on_inky_4_0(self) -> None:
        children = [f"t{i}" for i in range(12)]
        comps: list[dict[str, Any]] = [
            {"id": "root", "type": "column", "gap": 12, "padding": 10, "children": children}
        ]
        for cid in children:
            comps.append(
                {
                    "id": cid,
                    "type": "text",
                    "content": "Long wrapped text entry that demands several lines " * 3,
                    "variant": "h2",
                    "max_lines": 4,
                }
            )
        doc = _doc(comps)
        profile = DISPLAY_PROFILES["inky-4.0"]
        res = solve_layout(doc, profile)
        _assert_geometry_invariants(doc, profile, res)
        assert res.trace.truncated_count > 0
        kinds = {w.kind for w in res.trace.warnings}
        assert kinds & {"compacted", "overflow", "truncation"}

    def test_max_depth_6_and_max_60_nodes(self) -> None:
        # Depth 6: col -> row -> card -> col -> grid -> text
        deep = _doc(
            [
                {"id": "d1", "type": "column", "children": ["d2"]},
                {"id": "d2", "type": "row", "children": ["d3"]},
                {"id": "d3", "type": "card", "title": "Deep", "children": ["d4"]},
                {"id": "d4", "type": "column", "children": ["d5"]},
                {"id": "d5", "type": "grid", "columns": 2, "children": ["d6a", "d6b"]},
                {"id": "d6a", "type": "text", "content": "Leaf A"},
                {"id": "d6b", "type": "text", "content": "Leaf B"},
            ],
            root_id="d1",
        )
        assert validate_document(deep).valid
        res_deep = solve_layout(deep, DISPLAY_PROFILES["inky-7.3"])
        _assert_geometry_invariants(deep, DISPLAY_PROFILES["inky-7.3"], res_deep)
        assert res_deep.trace.node_count == 7

        # 60 nodes: root col -> 5 grids -> 54 leaves (1 + 5 + 54 = 60)
        comps: list[dict[str, Any]] = [
            {"id": "root", "type": "column", "gap": 4, "children": [f"g{i}" for i in range(5)]}
        ]
        leaf_counter = 0
        for g in range(5):
            count = 10 if g < 4 else 14
            # Grid max children is 12, so split evenly: 11, 11, 11, 11, 10 -> 54 leaves!
            count = 11 if g < 4 else 10
            kids = []
            for _ in range(count):
                lid = f"l{leaf_counter}"
                leaf_counter += 1
                kids.append(lid)
                comps.append({"id": lid, "type": "badge", "label": f"B{leaf_counter}"})
            comps.append({"id": f"g{g}", "type": "grid", "columns": 4, "gap": 2, "children": kids})

        assert len(comps) == 60
        doc60 = _doc(comps)
        assert validate_document(doc60).valid
        res60 = solve_layout(doc60, DISPLAY_PROFILES["inky-7.3"])
        _assert_geometry_invariants(doc60, DISPLAY_PROFILES["inky-7.3"], res60)
        assert res60.trace.node_count == 60

    def test_unvalidated_malformed_graphs_never_crash(self) -> None:
        profile = DISPLAY_PROFILES["inky-7.3"]

        # 1. Missing root
        missing_root = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="Missing",
            theme=ThemeSpec(),
            refresh_hint_minutes=30,
            rationale="",
            root_id="nope",
            components=[TextComponent(id="t1", content="Orphan")],
        )
        r_miss = solve_layout(missing_root, profile)
        assert r_miss.boxes == {}
        assert r_miss.trace.node_count == 0
        assert any(w.kind == "invalid_root" for w in r_miss.trace.warnings)

        # 2. Leaf root
        leaf_root = _doc([{"id": "root", "type": "text", "content": "Solo leaf"}])
        r_leaf = solve_layout(leaf_root, profile)
        _assert_geometry_invariants(leaf_root, profile, r_leaf)
        assert any(w.kind == "invalid_root" for w in r_leaf.trace.warnings)
        assert r_leaf.boxes["root"] == Rect(x=0, y=0, w=800, h=480)

        # 3. Cycle + dangling + shared child + orphan + bad weights
        cyclic = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="Cyclic",
            theme=ThemeSpec(),
            refresh_hint_minutes=30,
            rationale="",
            root_id="a",
            components=[
                ColumnComponent.model_construct(
                    id="a",
                    type="column",
                    children=["b", "missing_id", "shared", "a"],
                    gap=8,
                    padding=4,
                    weights=[-1.0, float("nan")],
                    bg=None,
                    border=0,
                    border_color=None,
                ),
                ColumnComponent.model_construct(
                    id="b",
                    type="column",
                    children=["a", "shared"],
                    gap=4,
                    padding=0,
                    weights=None,
                    bg=None,
                    border=0,
                    border_color=None,
                ),
                TextComponent(id="shared", content="Shared"),
                TextComponent(id="orphan", content="Unreachable"),
            ],
        )
        r_cyc = solve_layout(cyclic, profile)
        _assert_geometry_invariants(cyclic, profile, r_cyc)
        kinds = {w.kind for w in r_cyc.trace.warnings}
        assert {"cycle_broken", "dangling_child", "shared_child", "orphan_node"} <= kinds
        assert "orphan" not in r_cyc.boxes


class TestDeterminismAndTraceSchema:
    def test_byte_identical_determinism_and_json_roundtrip(self) -> None:
        doc = _sample_dashboard_doc()
        profile = DISPLAY_PROFILES["inky-7.3"]
        r1 = solve_layout(doc, profile)
        r2 = solve_layout(doc, profile)

        json1 = r1.model_dump_json()
        json2 = r2.model_dump_json()
        assert json1 == json2

        restored_result = LayoutResult.model_validate_json(json1)
        assert restored_result == r1
        restored_trace = LayoutTrace.model_validate_json(r1.trace.model_dump_json())
        assert restored_trace == r1.trace


class TestIteration2Regressions:
    def test_embedded_line_breaks_across_components_and_blank_newlines(self) -> None:
        doc = _doc(
            [
                {
                    "id": "root",
                    "type": "column",
                    "gap": 4,
                    "padding": 4,
                    "children": [
                        "hdr",
                        "blank_txt",
                        "card",
                        "r1",
                        "bc",
                        "pb",
                        "kv",
                        "cl",
                        "qr",
                    ],
                },
                {
                    "id": "hdr",
                    "type": "header",
                    "kicker": "DAILY\x85BRIEF",
                    "title": "Morning\r\nUpdate",
                    "subtitle": "Clear\u2028skies",
                    "right_text": "08:30\nAM",
                },
                {"id": "blank_txt", "type": "text", "content": "\n\n\n", "max_lines": 1},
                {
                    "id": "card",
                    "type": "card",
                    "title": "Card\rTitle",
                    "badge": "LIVE\u20291",
                    "children": ["bdg"],
                },
                {"id": "bdg", "type": "badge", "label": "OK\nNOW", "bg": "blue"},
                {"id": "r1", "type": "row", "children": ["kpi", "wh"]},
                {
                    "id": "kpi",
                    "type": "kpi_metric",
                    "label": "TEMP\nNOW",
                    "value": "21\r°",
                    "unit": "C\x85",
                    "delta": "+2\u2029",
                },
                {
                    "id": "wh",
                    "type": "weather_hero",
                    "icon": "sun",
                    "temp": "21\n°C",
                    "condition": "Sunny\rClear",
                    "location": "SF\x85CA",
                },
                {
                    "id": "bc",
                    "type": "bar_chart",
                    "label": "Rain\nmm",
                    "bars": [{"label": "Mon\r", "value": 4.0}],
                },
                {
                    "id": "pb",
                    "type": "progress_bar",
                    "label": "Goal\u2029",
                    "value": 50.0,
                    "max_value": 100.0,
                    "value_text": "50%\n",
                },
                {
                    "id": "kv",
                    "type": "key_value_list",
                    "title": "Stats\n",
                    "items": [{"key": "CPU\r", "value": "12%\x85"}],
                },
                {
                    "id": "cl",
                    "type": "checklist",
                    "title": "Tasks\r\n",
                    "items": [{"text": "Ship\nM3", "state": "todo", "meta": "10m\u2028"}],
                },
                {
                    "id": "qr",
                    "type": "qr_code",
                    "data": "https://example.com",
                    "label": "Scan\nMe",
                },
            ]
        )
        assert validate_document(doc).valid
        profile = DISPLAY_PROFILES["inky-7.3"]
        res = solve_layout(doc, profile)
        _assert_geometry_invariants(doc, profile, res)
        assert "blank_txt" in res.boxes

    def test_extreme_finite_weights_divide_budget_evenly(self) -> None:
        row_doc = _doc(
            [
                {
                    "id": "root",
                    "type": "row",
                    "children": ["t1", "t2"],
                    "weights": [1e308, 1e308],
                    "gap": 0,
                },
                {"id": "t1", "type": "text", "content": "Left"},
                {"id": "t2", "type": "text", "content": "Right"},
            ]
        )
        assert validate_document(row_doc).valid
        profile = DISPLAY_PROFILES["inky-7.3"]
        res = solve_layout(row_doc, profile)
        _assert_geometry_invariants(row_doc, profile, res)
        assert res.boxes["t1"].w == 400
        assert res.boxes["t2"].w == 400

        col_doc = _doc(
            [
                {
                    "id": "root",
                    "type": "column",
                    "children": ["c1", "c2"],
                    "weights": [1e308, 1e308],
                    "gap": 0,
                },
                {"id": "c1", "type": "text", "content": "Top"},
                {"id": "c2", "type": "text", "content": "Bottom"},
            ]
        )
        assert validate_document(col_doc).valid
        col_res = solve_layout(col_doc, profile)
        _assert_geometry_invariants(col_doc, profile, col_res)
        assert col_res.boxes["c1"].h == 240
        assert col_res.boxes["c2"].h == 240

    def test_tight_grid_compacts_col_gap_before_starving_columns(self) -> None:
        for width in (24, 20, 16):
            tiny = DisplayProfile(
                name=f"tiny-{width}", width=width, height=100, ppi=127, colors=6, scale=1.0
            )
            doc = _doc(
                [
                    {
                        "id": "root",
                        "type": "grid",
                        "columns": 4,
                        "gap": 8,
                        "padding": 0,
                        "children": ["c0", "c1", "c2", "c3"],
                    },
                    {"id": "c0", "type": "text", "content": "A"},
                    {"id": "c1", "type": "text", "content": "B"},
                    {"id": "c2", "type": "text", "content": "C"},
                    {"id": "c3", "type": "text", "content": "D"},
                ]
            )
            res = solve_layout(doc, tiny)
            _assert_geometry_invariants(doc, tiny, res)
            ws = [res.boxes[f"c{i}"].w for i in range(4)]
            assert all(w == width // 4 for w in ws), f"Starved columns at W={width}: {ws}"
            assert any(w.kind == "compacted" for w in res.trace.warnings)

    def test_mixed_row_flex_child_shares_space_fairly_at_narrow_width(self) -> None:
        narrow = DisplayProfile(name="row-200", width=200, height=120, ppi=127, colors=6, scale=1.0)
        doc = _doc(
            [
                {
                    "id": "root",
                    "type": "row",
                    "gap": 8,
                    "padding": 0,
                    "children": ["bdg", "txt", "div", "qr"],
                },
                {"id": "bdg", "type": "badge", "label": "STATUS OK", "bg": "blue"},
                {
                    "id": "txt",
                    "type": "text",
                    "content": "Primary summary text block that should remain readable",
                },
                {"id": "div", "type": "divider", "orientation": "vertical"},
                {"id": "qr", "type": "qr_code", "data": "https://example.com"},
            ]
        )
        res = solve_layout(doc, narrow)
        _assert_geometry_invariants(doc, narrow, res)
        assert res.boxes["txt"].w >= 45

    def test_truncation_parity_all_7_components(self) -> None:
        def _node_trace(res: LayoutResult, nid: str) -> Any:
            return next(n for n in res.trace.nodes if n.id == nid)

        def _prof(name: str, w: int, h: int) -> DisplayProfile:
            return DisplayProfile(name=name, width=w, height=h, ppi=127, colors=6, scale=1.0)

        # 1. TextComponent single wide char in 4px box -> truncated=True
        narrow_4 = _prof("w4", 4, 100)
        t_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["t"]},
                {"id": "t", "type": "text", "content": "W", "max_lines": 4},
            ]
        )
        t_res = solve_layout(t_doc, narrow_4)
        assert _node_trace(t_res, "t").truncated is True

        # 2. HeaderComponent: 2-line wrap fits cleanly (False); dropped subtitle (True)
        hdr_fit_doc = _doc(
            [
                {"id": "root", "type": "column", "padding": 8, "children": ["h"]},
                {
                    "id": "h",
                    "type": "header",
                    "title": "Morning Desk Briefing and Weekly Weather Outlook Report",
                    "right_text": "08:30",
                },
            ]
        )
        hdr_fit_res = solve_layout(hdr_fit_doc, DISPLAY_PROFILES["inky-4.0"])
        assert _node_trace(hdr_fit_res, "h").truncated is False

        hdr_squeeze = _prof("hdr-49", 800, 49)
        hdr_drop_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["h"]},
                {
                    "id": "h",
                    "type": "header",
                    "kicker": "DAILY EDITION",
                    "title": "Short Title",
                    "subtitle": "This subtitle gets completely dropped at height 49",
                    "show_rule": True,
                },
            ]
        )
        hdr_drop_res = solve_layout(hdr_drop_doc, hdr_squeeze)
        assert _node_trace(hdr_drop_res, "h").truncated is True

        # 3. BannerComponent: dropped detail at height 36 -> truncated=True
        bnr_tight = _prof("bnr-36", 300, 36)
        bnr_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["b"]},
                {
                    "id": "b",
                    "type": "banner",
                    "severity": "alert",
                    "title": "Storm Warning",
                    "detail": (
                        "Heavy rain and gusty winds expected across the bay area "
                        "through late evening."
                    ),
                },
            ]
        )
        bnr_res = solve_layout(bnr_doc, bnr_tight)
        assert _node_trace(bnr_res, "b").truncated is True

        bnr_roomy = _prof("bnr-120", 400, 120)
        assert _node_trace(solve_layout(bnr_doc, bnr_roomy), "b").truncated is False

        # 4. ChecklistComponent: exact last-item fit without trailing gap -> False; 1px less -> True
        _, _, item_lh, cl_pitch = checklist_metrics(False, 1.0)
        exact_cl_h = 9 * cl_pitch + item_lh
        cl_items = [{"text": f"Task {i}", "state": "todo"} for i in range(10)]
        cl_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["cl"]},
                {"id": "cl", "type": "checklist", "items": cl_items},
            ]
        )
        p_cl_ok = _prof("cl-ok", 300, exact_cl_h)
        p_cl_short = _prof("cl-short", 300, exact_cl_h - 1)
        assert _node_trace(solve_layout(cl_doc, p_cl_ok), "cl").truncated is False
        assert _node_trace(solve_layout(cl_doc, p_cl_short), "cl").truncated is True

        # 5. TimelineComponent: exact last-event fit (no trailing gap) -> False; narrow -> True
        ev_bold = get_font("sans", "bold", 13)
        ev_lh = line_height(ev_bold, 1.2)
        ev_pitch = timeline_event_height(TimelineEvent(time="09:00", title="Ev"), 1.0)
        exact_tl_h = 7 * ev_pitch + ev_lh
        tl_events = [{"time": f"0{i}:00", "title": f"Event {i}"} for i in range(8)]
        tl_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["tl"]},
                {"id": "tl", "type": "timeline", "events": tl_events},
            ]
        )
        p_tl_ok = _prof("tl-ok", 320, exact_tl_h)
        p_tl_short = _prof("tl-short", 320, exact_tl_h - 1)
        assert _node_trace(solve_layout(tl_doc, p_tl_ok), "tl").truncated is False
        assert _node_trace(solve_layout(tl_doc, p_tl_short), "tl").truncated is True

        tl_narrow_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["tl"]},
                {
                    "id": "tl",
                    "type": "timeline",
                    "events": [
                        {
                            "time": "09:00",
                            "title": "Extremely long event title that must ellipsize",
                        }
                    ],
                },
            ]
        )
        p_tl_narrow = _prof("tl-140", 140, 480)
        assert _node_trace(solve_layout(tl_narrow_doc, p_tl_narrow), "tl").truncated is True

        # 6. KeyValueListComponent: exact last-row fit -> False; striped padding collision -> True
        _, _, kv_lh, kv_pitch = kv_metrics(False, 1.0)
        exact_kv_h = 9 * kv_pitch + kv_lh
        kv_items = [{"key": f"K{i}", "value": f"V{i}"} for i in range(10)]
        kv_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["kv"]},
                {"id": "kv", "type": "key_value_list", "items": kv_items},
            ]
        )
        p_kv_ok = _prof("kv-ok", 300, exact_kv_h)
        p_kv_short = _prof("kv-short", 300, exact_kv_h - 1)
        assert _node_trace(solve_layout(kv_doc, p_kv_ok), "kv").truncated is False
        assert _node_trace(solve_layout(kv_doc, p_kv_short), "kv").truncated is True

        kv_striped_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["kv"]},
                {
                    "id": "kv",
                    "type": "key_value_list",
                    "striped": True,
                    "items": [{"key": "Metric 0", "value": "Value 0"}],
                },
            ]
        )
        p_kv_120 = _prof("kv-120", 120, 100)
        assert _node_trace(solve_layout(kv_striped_doc, p_kv_120), "kv").truncated is True

        # 7. CardComponent: badge-only overflow when title is None -> True
        card_badge_doc = _doc(
            [
                {"id": "root", "type": "column", "children": ["c"]},
                {
                    "id": "c",
                    "type": "card",
                    "title": None,
                    "badge": "VERYLONGBADGETEXT123",
                    "children": ["t"],
                },
                {"id": "t", "type": "text", "content": "Hi"},
            ]
        )
        p_card_60 = _prof("card-60", 60, 80)
        assert _node_trace(solve_layout(card_badge_doc, p_card_60), "c").truncated is True

    def test_malformed_weights_children_duplicate_ids_and_overlong_weights(self) -> None:
        profile = DISPLAY_PROFILES["inky-7.3"]
        malformed = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="Malformed",
            theme=ThemeSpec(),
            refresh_hint_minutes=30,
            rationale="",
            root_id="root",
            components=[
                RowComponent.model_construct(
                    id="root",
                    type="row",
                    children=["c_int", "r_over", "t_dup"],
                    gap=0,
                    padding=0,
                    weights=42,  # non-sequence int
                    bg=None,
                    border=0,
                    border_color=None,
                ),
                ColumnComponent.model_construct(
                    id="c_int",
                    type="column",
                    children=42,  # non-sequence int
                    gap=0,
                    padding=0,
                    weights=None,
                    bg=None,
                    border=0,
                    border_color=None,
                ),
                RowComponent.model_construct(
                    id="r_over",
                    type="row",
                    children=["a", "b"],
                    gap=0,
                    padding=0,
                    weights=[1.0, 2.0, 100.0],  # overlong weights
                    bg=None,
                    border=0,
                    border_color=None,
                ),
                TextComponent(id="a", content="A"),
                TextComponent(id="b", content="B"),
                TextComponent(id="t_dup", content="First"),
                TextComponent(id="t_dup", content="Duplicate"),
            ],
        )
        res = solve_layout(malformed, profile)
        _assert_geometry_invariants(malformed, profile, res)
        kinds = {w.kind for w in res.trace.warnings}
        assert {"invalid_weights", "invalid_children", "duplicate_id"} <= kinds
        # Overlong weights rejected -> falls back to unweighted equal split for r_over
        assert abs(res.boxes["a"].w - res.boxes["b"].w) <= 1

    def test_poster_card_border_width_parity(self) -> None:
        poster_theme = ThemeSpec(style="poster")
        card = CardComponent(id="c", title="Poster", border_width=1, children=["t"])
        chrome = compute_card_chrome(card, Rect(x=0, y=0, w=200, h=120), poster_theme, 1.0)
        assert chrome.border_px == scale_px(2, 1.0)
        card_zero = CardComponent(id="c0", title="NoBorder", border_width=0, children=["t"])
        chrome_zero = compute_card_chrome(
            card_zero, Rect(x=0, y=0, w=200, h=120), poster_theme, 1.0
        )
        assert chrome_zero.border_px == 0
