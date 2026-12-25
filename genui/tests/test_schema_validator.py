"""Unit tests for genui.schema.validator (F03 Graph, Depth, Numeric, Security & Contrast)."""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from genui.config import Mode
from genui.schema.catalog import (
    BarChartComponent,
    BarItem,
    ColumnComponent,
    ProgressBarComponent,
    SparklineComponent,
    SurfaceDocument,
    TextComponent,
)
from genui.schema.validator import (
    SchemaValidationError,
    validate_document,
)


def _minimal_doc_dict() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "mode": "weather",
        "title": "San Francisco Weather",
        "root_id": "root",
        "components": [
            {"id": "root", "type": "column", "children": ["hdr", "body"]},
            {"id": "hdr", "type": "header", "title": "San Francisco"},
            {"id": "body", "type": "text", "content": "Sunny and 19°C."},
        ],
    }


def _codes(issues: list[Any]) -> list[str]:
    return [i.code for i in issues]


class TestValidDocumentsAndInputModes:
    def test_valid_as_dict_json_and_model(self) -> None:
        raw = _minimal_doc_dict()
        rep_dict = validate_document(raw)
        assert rep_dict.valid is True
        assert rep_dict.errors == []
        assert rep_dict.warnings == []
        assert isinstance(rep_dict.document, SurfaceDocument)

        rep_json = validate_document(json.dumps(raw))
        assert rep_json.valid is True
        assert rep_json.document == rep_dict.document

        rep_model = validate_document(rep_dict.document)
        assert rep_model.valid is True
        assert rep_model.document == rep_dict.document

    def test_dark_mode_and_card_background_reset(self) -> None:
        raw = {
            "schema_version": "1.0",
            "mode": "focus_hud",
            "title": "Deep Work",
            "theme": {
                "canvas_bg": "black",
                "accent": "yellow",
                "style": "poster",
                "border_ink": "white",
            },
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "children": ["top_txt", "card_1"]},
                {"id": "top_txt", "type": "text", "content": "Focus Session", "color": "white"},
                {"id": "card_1", "type": "card", "title": "Tasks", "children": ["inner_txt"]},
                # Default card.bg is "white", so black text inside is high contrast!
                {"id": "inner_txt", "type": "text", "content": "Ship M2", "color": "black"},
            ],
        }
        rep = validate_document(raw)
        assert rep.valid is True
        assert rep.errors == []
        assert rep.warnings == []

    def test_valid_exact_depth_6_and_60_nodes(self) -> None:
        # Depth 6: root(1) -> c2(2) -> c3(3) -> c4(4) -> c5(5) -> leaf(6)
        raw_depth6 = {
            "mode": "weather",
            "title": "Depth 6",
            "root_id": "c1",
            "components": [
                {"id": "c1", "type": "column", "children": ["c2"]},
                {"id": "c2", "type": "column", "children": ["c3"]},
                {"id": "c3", "type": "column", "children": ["c4"]},
                {"id": "c4", "type": "column", "children": ["c5"]},
                {"id": "c5", "type": "column", "children": ["leaf"]},
                {"id": "leaf", "type": "text", "content": "Depth 6 OK"},
            ],
        }
        assert validate_document(raw_depth6).valid is True

        # Exact 60 nodes: 1 root + 5 sub-columns + 54 leaves = 60 total components
        components: list[dict[str, Any]] = []
        sub_cols: list[str] = []
        leaf_idx = 0
        for g in range(5):
            col_id = f"sub_{g}"
            sub_cols.append(col_id)
            n_leaves = 11 if g < 4 else 10
            children = []
            for _ in range(n_leaves):
                lid = f"leaf_{leaf_idx}"
                leaf_idx += 1
                children.append(lid)
                components.append({"id": lid, "type": "text", "content": lid})
            components.append({"id": col_id, "type": "column", "children": children})
        components.insert(0, {"id": "root", "type": "column", "children": sub_cols})
        assert len(components) == 60
        raw_60 = {
            "mode": "paperzine",
            "title": "Sixty",
            "root_id": "root",
            "components": components,
        }
        rep_60 = validate_document(raw_60)
        assert rep_60.valid is True
        assert rep_60.document is not None

    @pytest.mark.parametrize("root_type", ["column", "row", "grid", "card"])
    def test_all_four_containers_allowed_as_root(self, root_type: str) -> None:
        root_comp: dict[str, Any] = {"id": "root", "type": root_type, "children": ["leaf"]}
        if root_type == "grid":
            root_comp["columns"] = 1
        raw = {
            "mode": "weather",
            "title": f"Root {root_type}",
            "root_id": "root",
            "components": [root_comp, {"id": "leaf", "type": "text", "content": "Hello"}],
        }
        assert validate_document(raw).valid is True


class TestStage1JsonAndInputErrors:
    def test_malformed_json_string(self) -> None:
        rep = validate_document("{bad json")
        assert rep.valid is False
        assert rep.document is None
        assert _codes(rep.errors) == ["JSON_PARSE_ERROR"]
        assert rep.errors[0].path == "$"

    @pytest.mark.parametrize("bad_json", ['{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}'])
    def test_non_finite_json_constants_rejected(self, bad_json: str) -> None:
        rep = validate_document(bad_json)
        assert rep.valid is False
        assert rep.document is None
        assert _codes(rep.errors) == ["NON_FINITE_NUMBER"]

    @pytest.mark.parametrize("non_obj_json", ["[1, 2, 3]", '"hello"', "42", "null", "true"])
    def test_non_dict_json_root(self, non_obj_json: str) -> None:
        rep = validate_document(non_obj_json)
        assert rep.valid is False
        assert rep.document is None
        assert _codes(rep.errors) == ["INVALID_ROOT_TYPE"]

    @pytest.mark.parametrize("bad_input", [None, [], 123, 3.14])
    def test_unsupported_python_input_types(self, bad_input: Any) -> None:
        rep = validate_document(bad_input)
        assert rep.valid is False
        assert rep.document is None
        assert _codes(rep.errors) == ["INVALID_INPUT_TYPE"]

    @pytest.mark.parametrize(
        "deep_json",
        [
            "[" * 20000 + "]" * 20000,
            '{"a":' * 20000 + "1" + "}" * 20000,
        ],
    )
    def test_deeply_nested_json_returns_json_parse_error_without_recursion_error(
        self, deep_json: str
    ) -> None:
        rep = validate_document(deep_json)
        assert rep.valid is False
        assert rep.document is None
        assert _codes(rep.errors) == ["JSON_PARSE_ERROR"]
        assert rep.errors[0].path == "$"

    def test_oversized_integer_literal_reports_json_parse_error_not_non_finite(self) -> None:
        rep = validate_document('{"refresh_hint_minutes": ' + "9" * 5000 + "}")
        assert rep.valid is False
        assert rep.document is None
        assert _codes(rep.errors) == ["JSON_PARSE_ERROR"]
        assert rep.errors[0].path == "$"


class TestStage2PydanticErrorMapping:
    def test_unknown_and_missing_component_type(self) -> None:
        raw = _minimal_doc_dict()
        raw["components"][1] = {"id": "hdr", "type": "marquee", "title": "Hi"}
        rep = validate_document(raw)
        assert rep.valid is False
        assert _codes(rep.errors) == ["UNKNOWN_COMPONENT_TYPE"]
        assert rep.errors[0].path == "components[1]"
        assert "column" in rep.errors[0].hint

        raw2 = _minimal_doc_dict()
        raw2["components"][1] = {"id": "hdr", "title": "Hi"}
        rep2 = validate_document(raw2)
        assert _codes(rep2.errors) == ["MISSING_COMPONENT_TYPE"]

    def test_extra_field_and_union_tag_stripped_paths(self) -> None:
        raw = _minimal_doc_dict()
        raw["bogus_root"] = 1
        raw["components"][2]["bogus_key"] = "bad"
        rep = validate_document(raw)
        assert rep.valid is False
        paths_by_code = [(e.code, e.path) for e in rep.errors]
        assert ("EXTRA_FIELD", "bogus_root") in paths_by_code
        assert ("EXTRA_FIELD", "components[2].bogus_key") in paths_by_code

    def test_quote_text_field_does_not_collide_with_union_tag_stripping(self) -> None:
        raw = {
            "mode": "paperzine",
            "title": "Quote",
            "root_id": "root",
            "components": [
                {"id": "q1", "type": "quote", "text": ""},
                {"id": "root", "type": "column", "children": ["q1"]},
            ],
        }
        rep = validate_document(raw)
        assert rep.valid is False
        assert rep.errors[0].code == "STRING_TOO_SHORT"
        assert rep.errors[0].path == "components[0].text"

    def test_string_too_long_missing_field_and_invalid_enum(self) -> None:
        raw = _minimal_doc_dict()
        raw["components"][1]["title"] = "A" * 100
        rep = validate_document(raw)
        assert rep.errors[0].code == "STRING_TOO_LONG"
        assert "60" in rep.errors[0].hint

        raw_missing = _minimal_doc_dict()
        del raw_missing["title"]
        rep_missing = validate_document(raw_missing)
        assert rep_missing.errors[0].code == "MISSING_FIELD"

        raw_enum = _minimal_doc_dict()
        raw_enum["components"][2]["color"] = "#ff0000"
        rep_enum = validate_document(raw_enum)
        assert rep_enum.errors[0].code == "INVALID_ENUM_VALUE"

    def test_invalid_id_format_mapped_in_stage_2(self) -> None:
        for bad_id in ("bad id!", "", "a" * 41, "foo.bar"):
            raw = _minimal_doc_dict()
            raw["components"][2]["id"] = bad_id
            rep = validate_document(raw)
            assert rep.valid is False
            assert _codes(rep.errors) == ["INVALID_ID_FORMAT"]
            assert rep.errors[0].path == "components[2].id"

        raw_root = _minimal_doc_dict()
        raw_root["root_id"] = "bad root!"
        assert _codes(validate_document(raw_root).errors) == ["INVALID_ID_FORMAT"]

        raw_child = _minimal_doc_dict()
        raw_child["components"][0]["children"] = ["bad child"]
        assert _codes(validate_document(raw_child).errors) == ["INVALID_ID_FORMAT"]

    def test_weights_length_mismatch_mapped_in_stage_2(self) -> None:
        raw = _minimal_doc_dict()
        raw["components"][0]["weights"] = [1.0]
        rep = validate_document(raw)
        assert rep.valid is False
        assert _codes(rep.errors) == ["WEIGHTS_LENGTH_MISMATCH"]
        assert rep.errors[0].path == "components[0].weights"


class TestStage3GraphDepthAndIds:
    def test_duplicate_ids(self) -> None:
        raw = {
            "mode": "weather",
            "title": "Dup",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "children": ["dup"]},
                {"id": "dup", "type": "text", "content": "First"},
                {"id": "dup", "type": "text", "content": "Second"},
            ],
        }
        rep = validate_document(raw)
        assert rep.valid is False
        assert "DUPLICATE_ID" in _codes(rep.errors)
        dup_err = next(e for e in rep.errors if e.code == "DUPLICATE_ID")
        assert "components[1]" in dup_err.message

    def test_missing_root_does_not_spam_orphans(self) -> None:
        raw = _minimal_doc_dict()
        raw["root_id"] = "nonexistent"
        rep = validate_document(raw)
        assert rep.valid is False
        assert "MISSING_ROOT" in _codes(rep.errors)
        assert "ORPHAN_NODE" not in _codes(rep.warnings)
        assert "ORPHAN_NODE" not in _codes(rep.errors)

    def test_root_not_container(self) -> None:
        raw = _minimal_doc_dict()
        raw["root_id"] = "hdr"
        rep = validate_document(raw)
        assert rep.valid is False
        assert "ROOT_NOT_CONTAINER" in _codes(rep.errors)

    def test_dangling_child_ref(self) -> None:
        raw = _minimal_doc_dict()
        raw["components"][0]["children"].append("ghost")
        rep = validate_document(raw)
        assert rep.valid is False
        assert "DANGLING_CHILD_REF" in _codes(rep.errors)

    def test_self_reference(self) -> None:
        raw = {
            "mode": "weather",
            "title": "Self",
            "root_id": "root",
            "components": [{"id": "root", "type": "column", "children": ["root"]}],
        }
        rep = validate_document(raw)
        assert rep.valid is False
        assert "SELF_REFERENCE" in _codes(rep.errors)

    def test_two_node_and_three_node_cycles_with_exact_path(self) -> None:
        raw_2 = {
            "mode": "weather",
            "title": "2-Cycle",
            "root_id": "a",
            "components": [
                {"id": "a", "type": "column", "children": ["b"]},
                {"id": "b", "type": "column", "children": ["a"]},
            ],
        }
        rep_2 = validate_document(raw_2)
        assert rep_2.valid is False
        cyc_2 = next(e for e in rep_2.errors if e.code == "CYCLE_DETECTED")
        assert "a -> b -> a" in cyc_2.message

        raw_3 = {
            "mode": "weather",
            "title": "3-Cycle",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "children": ["a"]},
                {"id": "a", "type": "column", "children": ["b"]},
                {"id": "b", "type": "column", "children": ["c"]},
                {"id": "c", "type": "column", "children": ["a"]},
            ],
        }
        rep_3 = validate_document(raw_3)
        cyc_3 = next(e for e in rep_3.errors if e.code == "CYCLE_DETECTED")
        assert "a -> b -> c -> a" in cyc_3.message

    def test_disconnected_orphan_cycle_detected(self) -> None:
        raw = {
            "mode": "weather",
            "title": "Orphan Cycle",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "children": ["leaf"]},
                {"id": "leaf", "type": "text", "content": "OK"},
                {"id": "x", "type": "column", "children": ["y"]},
                {"id": "y", "type": "column", "children": ["x"]},
            ],
        }
        rep = validate_document(raw)
        assert rep.valid is False
        cyc = next(e for e in rep.errors if e.code == "CYCLE_DETECTED")
        assert "x -> y -> x" in cyc.message

    def test_duplicate_child_ref_and_diamond_shared_child_no_false_cycle(self) -> None:
        raw_dup = {
            "mode": "weather",
            "title": "Dup Child",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "children": ["t1", "t1"]},
                {"id": "t1", "type": "text", "content": "Same"},
            ],
        }
        rep_dup = validate_document(raw_dup)
        assert "DUPLICATE_CHILD_REF" in _codes(rep_dup.errors)
        assert "CYCLE_DETECTED" not in _codes(rep_dup.errors)

        raw_diamond = {
            "mode": "weather",
            "title": "Diamond",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "row", "children": ["c1", "c2"]},
                {"id": "c1", "type": "column", "children": ["shared"]},
                {"id": "c2", "type": "column", "children": ["shared"]},
                {"id": "shared", "type": "text", "content": "Shared"},
            ],
        }
        rep_diamond = validate_document(raw_diamond)
        assert rep_diamond.valid is False
        assert "SHARED_CHILD_REF" in _codes(rep_diamond.errors)
        assert "CYCLE_DETECTED" not in _codes(rep_diamond.errors)

    def test_depth_7_fails(self) -> None:
        raw = {
            "mode": "weather",
            "title": "Too Deep",
            "root_id": "c1",
            "components": [
                {"id": "c1", "type": "column", "children": ["c2"]},
                {"id": "c2", "type": "column", "children": ["c3"]},
                {"id": "c3", "type": "column", "children": ["c4"]},
                {"id": "c4", "type": "column", "children": ["c5"]},
                {"id": "c5", "type": "column", "children": ["c6"]},
                {"id": "c6", "type": "column", "children": ["leaf"]},
                {"id": "leaf", "type": "text", "content": "Depth 7"},
            ],
        }
        rep = validate_document(raw)
        assert rep.valid is False
        assert "MAX_DEPTH_EXCEEDED" in _codes(rep.errors)

    def test_model_construct_defense_in_depth_61_nodes_and_non_finite(self) -> None:
        # 61 nodes constructed bypassing Pydantic validation
        leaves = [TextComponent(id=f"t{i}", content="x") for i in range(60)]
        doc_61 = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="Over 60",
            theme=SurfaceDocument.model_fields["theme"].default_factory(),  # type: ignore[misc]
            refresh_hint_minutes=30,
            rationale="",
            root_id="root",
            components=[ColumnComponent(id="root", children=["t0"]), *leaves],
        )
        rep = validate_document(doc_61)
        assert rep.valid is False
        assert "NODE_COUNT_OUT_OF_RANGE" in _codes(rep.errors)

        # Non-finite values via model_construct
        bad_spk = SparklineComponent.model_construct(
            id="spk",
            type="sparkline",
            label="L",
            values=[1.0, math.nan, math.inf],
            x_labels=None,
            unit=None,
            color="blue",
            show_minmax=True,
            fill_pattern="stipple",
        )
        bad_bar = BarChartComponent.model_construct(
            id="bc",
            type="bar_chart",
            label="B",
            bars=[BarItem.model_construct(label="A", value=math.nan, color=None)],
            unit=None,
            max_value=math.inf,
            show_values=True,
            default_color="blue",
        )
        bad_prg = ProgressBarComponent.model_construct(
            id="pr",
            type="progress_bar",
            label="P",
            value=-1.0,
            max_value=math.nan,
            value_text=None,
            color="green",
            segments=1,
        )
        bad_col = ColumnComponent.model_construct(
            id="root",
            type="column",
            children=["spk", "bc", "pr"],
            gap=8,
            padding=0,
            weights=[1.0, math.nan],
            bg=None,
            border=0,
            border_color=None,
        )
        doc_nf = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="NonFinite",
            theme=SurfaceDocument.model_fields["theme"].default_factory(),  # type: ignore[misc]
            refresh_hint_minutes=30,
            rationale="",
            root_id="root",
            components=[bad_col, bad_spk, bad_bar, bad_prg],
        )
        rep_nf = validate_document(doc_nf)
        assert rep_nf.valid is False
        codes = _codes(rep_nf.errors)
        assert "WEIGHTS_LENGTH_MISMATCH" in codes
        assert codes.count("NON_FINITE_NUMBER") >= 5
        assert "NUMERIC_OUT_OF_RANGE" in codes

    def test_orphan_strict_toggle(self) -> None:
        raw = _minimal_doc_dict()
        raw["components"].append({"id": "orphan", "type": "text", "content": "Unused"})

        rep_lenient = validate_document(raw, strict=False)
        assert rep_lenient.valid is True
        assert rep_lenient.errors == []
        assert _codes(rep_lenient.warnings) == ["ORPHAN_NODE"]
        assert rep_lenient.warnings[0].severity == "warning"
        assert rep_lenient.document is not None

        rep_strict = validate_document(raw, strict=True)
        assert rep_strict.valid is False
        assert _codes(rep_strict.errors) == ["ORPHAN_NODE"]
        assert rep_strict.errors[0].severity == "error"
        assert rep_strict.document is None

    def test_model_construct_non_string_id_cycle_does_not_raise_type_error(self) -> None:
        c1 = ColumnComponent.model_construct(
            id=1,  # type: ignore[arg-type]
            type="column",
            children=[2],  # type: ignore[list-item]
            gap=8,
            padding=0,
            weights=None,
            bg=None,
            border=0,
            border_color=None,
        )
        c2 = ColumnComponent.model_construct(
            id=2,  # type: ignore[arg-type]
            type="column",
            children=[1],  # type: ignore[list-item]
            gap=8,
            padding=0,
            weights=None,
            bg=None,
            border=0,
            border_color=None,
        )
        doc = SurfaceDocument.model_construct(
            schema_version="1.0",
            mode=Mode.WEATHER,
            title="NonStrCycle",
            theme=SurfaceDocument.model_fields["theme"].default_factory(),  # type: ignore[misc]
            refresh_hint_minutes=30,
            rationale="",
            root_id=1,  # type: ignore[arg-type]
            components=[c1, c2],
        )
        rep = validate_document(doc)
        assert rep.valid is False
        assert "CYCLE_DETECTED" in _codes(rep.errors)
        cyc = next(e for e in rep.errors if e.code == "CYCLE_DETECTED")
        assert "1 -> 2 -> 1" in cyc.message


class TestQrSecurityAndContrast:
    @pytest.mark.parametrize(
        "safe_data",
        [
            "https://example.com/path?a=1",
            "http://example.com",
            "mailto:hi@example.com",
            "WIFI:T:WPA;S:Net;P:123;;",
            "Plain note about javascript basics",
            "data sheet: 2026",
        ],
    )
    def test_safe_qr_data_passes(self, safe_data: str) -> None:
        raw = {
            "mode": "paperzine",
            "title": "QR Safe",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "children": ["qr"]},
                {"id": "qr", "type": "qr_code", "data": safe_data},
            ],
        }
        assert validate_document(raw).valid is True

    @pytest.mark.parametrize(
        "unsafe_data",
        [
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "JaVaScRiPt:void(0)",
            "  \n\t javascript:alert(1)",
            "\x00javascript:alert(1)",
            "java\tscript:alert(1)",
            "java\r\nscript:alert(1)",
            "\u200bjavascript:alert(1)",
            "java\u200bscript:alert(1)",
            "\ufeffjavascript:alert(1)",
            "java\u00adscript:alert(1)",
            "\u202ejavascript:alert(1)",
            "\u2060javascript:alert(1)",
            "java\x80script:alert(1)",
            "vbscript:msgbox(1)",
            "  VbScript:x",
            "vb\u00adscript:x",
            "data:text/html,<script>alert(1)</script>",
            "DATA:image/svg+xml,<svg/>",
            "\u200bdata:text/html,<svg/>",
        ],
    )
    def test_unsafe_qr_schemes_rejected(self, unsafe_data: str) -> None:
        raw = {
            "mode": "paperzine",
            "title": "QR Unsafe",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "children": ["qr"]},
                {"id": "qr", "type": "qr_code", "data": unsafe_data},
            ],
        }
        rep = validate_document(raw)
        assert rep.valid is False
        assert _codes(rep.errors) == ["UNSAFE_QR_SCHEME"]
        assert rep.errors[0].path == "components[1].data"

    def test_contrast_same_color_and_accent_resolution(self) -> None:
        # White on white
        raw_ww = _minimal_doc_dict()
        raw_ww["components"][2]["color"] = "white"
        rep_ww = validate_document(raw_ww)
        assert rep_ww.valid is False
        assert _codes(rep_ww.errors) == ["CONTRAST_SAME_COLOR"]

        # Black text on black canvas
        raw_bb = _minimal_doc_dict()
        raw_bb["theme"] = {"canvas_bg": "black", "border_ink": "white"}
        rep_bb = validate_document(raw_bb)
        assert rep_bb.valid is False
        assert "CONTRAST_SAME_COLOR" in _codes(rep_bb.errors)

        # Inherited column bg="blue" + theme.accent="blue" + child color="accent"
        raw_accent = {
            "mode": "weather",
            "title": "Accent Clash",
            "theme": {"canvas_bg": "white", "accent": "blue", "border_ink": "black"},
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "bg": "blue", "children": ["t1"]},
                {"id": "t1", "type": "text", "content": "Invisible", "color": "accent"},
            ],
        }
        rep_acc = validate_document(raw_accent)
        assert rep_acc.valid is False
        assert _codes(rep_acc.errors) == ["CONTRAST_SAME_COLOR"]
        assert "accent" in rep_acc.errors[0].hint

        # White text on column bg="blue" passes
        raw_accent["components"][1]["color"] = "white"
        assert validate_document(raw_accent).valid is True

    def test_contrast_yellow_on_white_variants(self) -> None:
        for variant in ("body", "caption", "mono"):
            raw = _minimal_doc_dict()
            raw["components"][2]["variant"] = variant
            raw["components"][2]["color"] = "yellow"
            rep = validate_document(raw)
            assert rep.valid is False
            assert _codes(rep.errors) == ["CONTRAST_LOW_YELLOW_ON_WHITE"]

        # Indirect via accent="yellow"
        raw_indirect = _minimal_doc_dict()
        raw_indirect["theme"] = {"canvas_bg": "white", "accent": "yellow", "border_ink": "black"}
        raw_indirect["components"][2]["color"] = "accent"
        assert _codes(validate_document(raw_indirect).errors) == ["CONTRAST_LOW_YELLOW_ON_WHITE"]

        # Yellow body text on black column is VALID
        raw_dark = {
            "mode": "focus_hud",
            "title": "Yellow On Black",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "bg": "black", "children": ["t1"]},
                {"id": "t1", "type": "text", "variant": "body", "color": "yellow", "content": "Hi"},
            ],
        }
        assert validate_document(raw_dark).valid is True

        # Yellow h1 on white is WARNING, not error
        raw_h1 = _minimal_doc_dict()
        raw_h1["components"][2]["variant"] = "h1"
        raw_h1["components"][2]["color"] = "yellow"
        rep_h1 = validate_document(raw_h1)
        assert rep_h1.valid is True
        assert _codes(rep_h1.warnings) == ["CONTRAST_YELLOW_ON_WHITE_HEADING"]

    def test_contrast_badge_qr_and_other_components(self) -> None:
        # Badge cases
        def _badge_doc(bg: str, fg: str | None) -> dict[str, Any]:
            comp: dict[str, Any] = {"id": "b1", "type": "badge", "label": "OK", "bg": bg}
            if fg is not None:
                comp["fg"] = fg
            return {
                "mode": "weather",
                "title": "Badge",
                "root_id": "root",
                "components": [{"id": "root", "type": "column", "children": ["b1"]}, comp],
            }

        assert validate_document(_badge_doc("yellow", "black")).valid is True
        assert validate_document(_badge_doc("accent", None)).valid is True
        assert _codes(validate_document(_badge_doc("blue", "blue")).errors) == [
            "CONTRAST_SAME_COLOR"
        ]
        assert _codes(validate_document(_badge_doc("white", "yellow")).errors) == [
            "CONTRAST_LOW_YELLOW_ON_WHITE"
        ]
        rep_wy = validate_document(_badge_doc("yellow", "white"))
        assert rep_wy.valid is True
        assert _codes(rep_wy.warnings) == ["CONTRAST_LOW_WHITE_ON_YELLOW"]

        # QR contrast & muted warning
        def _qr_doc(fg: str, bg: str) -> dict[str, Any]:
            return {
                "mode": "weather",
                "title": "QR",
                "root_id": "root",
                "components": [
                    {"id": "root", "type": "column", "children": ["q1"]},
                    {
                        "id": "q1",
                        "type": "qr_code",
                        "data": "https://example.com",
                        "fg": fg,
                        "bg": bg,
                    },
                ],
            }

        assert _codes(validate_document(_qr_doc("black", "black")).errors) == [
            "CONTRAST_SAME_COLOR"
        ]
        assert _codes(validate_document(_qr_doc("yellow", "white")).errors) == [
            "CONTRAST_LOW_YELLOW_ON_WHITE"
        ]
        rep_muted = validate_document(_qr_doc("muted", "white"))
        assert rep_muted.valid is True
        assert _codes(rep_muted.warnings) == ["QR_MUTED_COLOR"]

        # kpi_metric, key_value_list, sparkline, bar_chart, progress_bar, divider, quote same-color
        raw_many = {
            "mode": "weather",
            "title": "Many Contrast",
            "root_id": "root",
            "components": [
                {
                    "id": "root",
                    "type": "column",
                    "children": ["kpi", "kv", "spk", "bar", "prg", "div", "q"],
                },
                {
                    "id": "kpi",
                    "type": "kpi_metric",
                    "label": "L",
                    "value": "1",
                    "value_color": "white",
                },
                {
                    "id": "kv",
                    "type": "key_value_list",
                    "items": [
                        {"key": "A", "value": "1", "value_color": "white"},
                        {"key": "B", "value": "2", "value_color": "yellow"},
                    ],
                },
                {
                    "id": "spk",
                    "type": "sparkline",
                    "label": "S",
                    "values": [1, 2],
                    "color": "white",
                },
                {
                    "id": "bar",
                    "type": "bar_chart",
                    "label": "B",
                    "bars": [{"label": "1", "value": 2}, {"label": "2", "value": 3}],
                    "default_color": "white",
                },
                {
                    "id": "prg",
                    "type": "progress_bar",
                    "label": "P",
                    "value": 1,
                    "max_value": 2,
                    "color": "white",
                },
                {"id": "div", "type": "divider", "color": "white"},
                {"id": "q", "type": "quote", "text": "Hi", "accent": "white"},
            ],
        }
        rep_many = validate_document(raw_many)
        assert rep_many.valid is False
        codes = _codes(rep_many.errors)
        # 7 same-color (bar_chart default_color deduplicated once) + 1 yellow-on-white in kv
        assert codes.count("CONTRAST_SAME_COLOR") == 7
        assert codes.count("CONTRAST_LOW_YELLOW_ON_WHITE") == 1

    def test_multi_error_collection_and_exception_wrapper(self) -> None:
        raw = {
            "mode": "weather",
            "title": "Multi",
            "root_id": "root",
            "components": [
                {"id": "root", "type": "column", "children": ["missing", "qr", "txt"]},
                {"id": "qr", "type": "qr_code", "data": "javascript:alert(1)"},
                {"id": "txt", "type": "text", "content": "Hidden", "color": "white"},
            ],
        }
        rep = validate_document(raw)
        assert rep.valid is False
        assert set(_codes(rep.errors)) == {
            "DANGLING_CHILD_REF",
            "UNSAFE_QR_SCHEME",
            "CONTRAST_SAME_COLOR",
        }

        exc = SchemaValidationError(rep)
        assert exc.report is rep
        assert "UNSAFE_QR_SCHEME" in str(exc)
