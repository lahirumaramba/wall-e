"""Unit tests for genui.schema.wire_schema (F04 Wire JSON Schema & Catalog Markdown)."""

from __future__ import annotations

import copy
import json
from typing import Any, get_args

from genui.config import Mode
from genui.schema.catalog import (
    COLOR_TOKENS,
    COMPONENT_TYPES,
    ICON_NAMES,
    UI_ICON_NAMES,
    WEATHER_ICON_NAMES,
    SurfaceDocument,
    ThemeSpec,
)
from genui.schema.wire_schema import (
    STRIPPED_SCHEMA_KEYS,
    export_catalog_markdown,
    export_wire_json_schema,
)


def _walk_schema_nodes(
    node: Any,
    visitor: Any,
    path: str = "$",
) -> None:
    if isinstance(node, dict):
        visitor(node, path)
        for key, value in node.items():
            if key in ("properties", "$defs") and isinstance(value, dict):
                for name, sub_schema in value.items():
                    _walk_schema_nodes(sub_schema, visitor, f"{path}.{key}.{name}")
            else:
                _walk_schema_nodes(value, visitor, f"{path}.{key}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _walk_schema_nodes(item, visitor, f"{path}[{idx}]")


class TestFullWireSchema:
    def test_structure_serializable_and_idempotent(self) -> None:
        raw_before = copy.deepcopy(SurfaceDocument.model_json_schema())
        schema1 = export_wire_json_schema(compact=False)
        schema2 = export_wire_json_schema(compact=False)
        raw_after = SurfaceDocument.model_json_schema()

        assert schema1 == schema2
        assert raw_before == raw_after
        assert json.loads(json.dumps(schema1)) == schema1

        assert schema1["type"] == "object"
        assert "properties" in schema1
        assert "required" in schema1
        assert "$defs" in schema1

    def test_zero_stripped_keywords_and_zero_forbidden_constructs(self) -> None:
        schema = export_wire_json_schema(compact=False)
        violations: list[str] = []

        def _check(node: dict[str, Any], path: str) -> None:
            for key in node:
                if key in STRIPPED_SCHEMA_KEYS:
                    violations.append(f"stripped keyword {key!r} at {path}")
                if key in ("oneOf", "const", "discriminator", "gt", "ge", "lt", "le"):
                    violations.append(f"forbidden keyword {key!r} at {path}")
            if "anyOf" in node and "type" in node:
                violations.append(f"sibling anyOf+type at {path}")
            if "$ref" in node and len(node) > 1:
                violations.append(f"sibling keys next to $ref at {path}: {list(node.keys())}")

        _walk_schema_nodes(schema, _check)
        assert violations == []

    def test_title_property_preserved_on_envelope_and_all_titled_models(self) -> None:
        schema = export_wire_json_schema(compact=False)
        assert "title" in schema["properties"]
        assert "title" not in schema

        defs = schema["$defs"]
        for model_name in (
            "HeaderComponent",
            "CardComponent",
            "BannerComponent",
            "ChecklistComponent",
            "TimelineComponent",
            "KeyValueListComponent",
            "TimelineEvent",
        ):
            assert model_name in defs
            assert "title" in defs[model_name]["properties"]
            assert "title" not in defs[model_name]

    def test_all_19_component_variants_and_refs_integrity(self) -> None:
        schema = export_wire_json_schema(compact=False)
        defs = schema["$defs"]

        comp_items = schema["properties"]["components"]["items"]
        assert "anyOf" in comp_items
        assert len(comp_items["anyOf"]) == 19

        seen_types: set[str] = set()
        for entry in comp_items["anyOf"]:
            assert list(entry.keys()) == ["$ref"]
            def_name = entry["$ref"].removeprefix("#/$defs/")
            assert def_name in defs
            comp_def = defs[def_name]
            assert "type" in comp_def["required"]
            assert "id" in comp_def["required"]
            type_enum = comp_def["properties"]["type"]["enum"]
            assert isinstance(type_enum, list) and len(type_enum) == 1
            seen_types.add(type_enum[0])

        assert seen_types == COMPONENT_TYPES

        # Verify every $ref resolves and zero unreferenced dead defs exist
        referenced_defs: set[str] = set()

        def _collect(node: dict[str, Any], _path: str) -> None:
            ref = node.get("$ref")
            if isinstance(ref, str):
                assert ref.startswith("#/$defs/")
                target = ref.removeprefix("#/$defs/")
                assert target in defs
                referenced_defs.add(target)

        _walk_schema_nodes(schema, _collect)
        assert referenced_defs == set(defs.keys())


class TestCompactWireSchema:
    def test_compact_schema_envelope_and_constraints(self) -> None:
        full = export_wire_json_schema(compact=False)
        compact = export_wire_json_schema(compact=True)

        assert json.loads(json.dumps(compact)) == compact
        assert len(json.dumps(compact)) < len(json.dumps(full)) // 3

        expected_top = [
            "schema_version",
            "mode",
            "title",
            "theme",
            "refresh_hint_minutes",
            "rationale",
            "root_id",
            "components",
        ]
        assert list(compact["properties"].keys()) == expected_top
        assert compact["required"] == expected_top
        assert compact["properties"]["mode"]["enum"] == [m.value for m in Mode]

        theme_props = compact["properties"]["theme"]["properties"]
        for field_name, field_info in ThemeSpec.model_fields.items():
            assert theme_props[field_name]["enum"] == list(get_args(field_info.annotation))

        item_schema = compact["properties"]["components"]["items"]
        assert set(item_schema["properties"].keys()) == {"id", "type", "props_json"}
        assert set(item_schema["required"]) == {"id", "type", "props_json"}
        assert set(item_schema["properties"]["type"]["enum"]) == COMPONENT_TYPES
        assert len(item_schema["properties"]["type"]["enum"]) == 19

        # Zero $defs, $ref, anyOf, oneOf, stripped keywords
        violations: list[str] = []

        def _check(node: dict[str, Any], path: str) -> None:
            for key in node:
                if key in STRIPPED_SCHEMA_KEYS or key in (
                    "$defs",
                    "$ref",
                    "anyOf",
                    "oneOf",
                    "const",
                ):
                    violations.append(f"forbidden {key!r} at {path}")

        _walk_schema_nodes(compact, _check)
        assert violations == []


class TestCatalogMarkdownExporter:
    def test_markdown_contains_all_catalog_entities_and_rules(self) -> None:
        md1 = export_catalog_markdown()
        md2 = export_catalog_markdown()
        assert md1 == md2
        assert len(md1) > 1000

        # All 3 categories
        assert "Layout Containers" in md1
        assert "Editorial Components" in md1
        assert "Data & Visualization Components" in md1

        # All 19 component types
        for comp_type in COMPONENT_TYPES:
            assert f"`{comp_type}`" in md1

        # All 8 ColorTokens & contrast rules
        for token in COLOR_TOKENS:
            assert f"`{token}`" in md1
        assert "yellow" in md1.lower()
        assert "accent" in md1
        assert "contrast" in md1.lower()

        # All 11 weather icons + 15 UI icons = 26 total icons
        assert len(WEATHER_ICON_NAMES) == 11
        assert len(UI_ICON_NAMES) == 15
        assert len(ICON_NAMES) == 26
        for icon in ICON_NAMES:
            assert f"`{icon}`" in md1

        # All 7 modes & validation invariants
        for mode in Mode:
            assert f"`{mode.value}`" in md1
        assert "60" in md1
        assert "6" in md1
        assert "javascript:" in md1
        assert "vbscript:" in md1
        assert "data:" in md1

        # Verify no accidental double-equals typos in bounds formatting
        assert ">==" not in md1
        assert "<==" not in md1

    def test_markdown_includes_nested_annotated_field_bounds(self) -> None:
        md = export_catalog_markdown()
        sections = md.split("#### ")
        by_heading = {s.splitlines()[0]: s for s in sections[1:]}

        col_section = by_heading["`column` (`ColumnComponent`)"]
        assert "| `weights` | `list[float] \\| null` | `None` | items: > 0 |" in col_section
        assert (
            "min_len=1, max_len=12, items: min_len=1, items: max_len=40, "
            "items: pattern=^[a-zA-Z0-9_-]+$" in col_section
        )

        row_section = by_heading["`row` (`RowComponent`)"]
        assert "| `weights` | `list[float] \\| null` | `None` | items: > 0 |" in row_section
        assert (
            "min_len=1, max_len=6, items: min_len=1, items: max_len=40, "
            "items: pattern=^[a-zA-Z0-9_-]+$" in row_section
        )

        bar_section = by_heading["`bar_chart` (`BarChartComponent`)"]
        assert "| `max_value` | `float \\| null` | `None` | > 0 |" in bar_section

        spark_section = by_heading["`sparkline` (`SparklineComponent`)"]
        assert (
            "| `x_labels` | `list[str] \\| null` | `None` | "
            "min_len=2, max_len=6, items: max_len=24 |" in spark_section
        )
