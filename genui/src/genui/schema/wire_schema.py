"""Gemini-compatible wire JSON Schema exporter and dynamic Markdown catalog reference."""

from __future__ import annotations

import copy
import types
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel
from pydantic.fields import FieldInfo

from genui.config import Mode
from genui.schema.catalog import (
    CONTAINER_TYPES,
    DATA_VIZ_TYPES,
    EDITORIAL_TYPES,
    MAX_COMPONENTS,
    MAX_TREE_DEPTH,
    ColorToken,
    Component,
    IconName,
    SurfaceDocument,
    ThemeSpec,
    WeatherIconName,
)

STRIPPED_SCHEMA_KEYS: frozenset[str] = frozenset(
    {
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "minProperties",
        "maxProperties",
        "uniqueItems",
        "pattern",
        "format",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "title",
        "default",
        "additionalProperties",
        "discriminator",
        "examples",
        "$schema",
        "contains",
        "propertyNames",
    }
)

_COMPONENT_DESCRIPTIONS: dict[str, str] = {
    "column": "Vertical stack container arranging children top-to-bottom with optional weights.",
    "row": "Horizontal split container arranging children left-to-right with optional weights.",
    "grid": "Uniform multi-column grid container (1-4 columns) for cards or metrics.",
    "card": (
        "Framed editorial card container with optional header bar, badge, and inner background."
    ),
    "header": (
        "Page masthead with title, optional kicker, subtitle, right-aligned metadata, and rule."
    ),
    "text": (
        "Wrapped editorial text block supporting display, h1, h2, body, caption, and mono variants."
    ),
    "badge": "Compact high-contrast pill tag with optional leading icon.",
    "banner": "Full-width status or alert callout strip with severity styling.",
    "quote": "Editorial pull-quote with vertical accent bar and optional attribution.",
    "divider": "Crisp horizontal or vertical solid/dashed ink rule.",
    "kpi_metric": "Large key metric readout with label, optional unit, delta badge, and icon.",
    "weather_hero": "Hero current-conditions weather block paired with a procedural weather icon.",
    "sparkline": (
        "Compact time-series line chart with optional stipple fill and min/max annotations."
    ),
    "bar_chart": "Labeled vertical bar chart for discrete comparisons.",
    "progress_bar": "Continuous or segmented horizontal progress meter.",
    "checklist": "Structured task list with todo, done, active, and warn indicators.",
    "timeline": "Chronological schedule or itinerary list with past/now/next/future markers.",
    "key_value_list": "Two-column specification list with optional striped or compact layout.",
    "qr_code": "Crisp integer-module QR code for safe URLs or plain text.",
}


def _extract_component_models() -> tuple[type[BaseModel], ...]:
    target: Any = Component
    if get_origin(target) is Annotated:
        target = get_args(target)[0]
    if get_origin(target) in (Union, types.UnionType):
        return tuple(get_args(target))
    return (target,)


def _component_type_tag(model_cls: type[BaseModel]) -> str:
    return str(get_args(model_cls.model_fields["type"].annotation)[0])


def _extract_literal_values(annotation: Any) -> list[Any]:
    if get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    if get_origin(annotation) is Literal:
        return list(get_args(annotation))
    raise TypeError(f"Expected Literal annotation, got {annotation!r}")


def _sanitize_schema_node(node: Any) -> Any:
    if isinstance(node, list):
        return [_sanitize_schema_node(item) for item in node]
    if not isinstance(node, dict):
        return node

    # Strip sibling keywords next to $ref for strict Gemini/JSON Schema compatibility.
    if "$ref" in node:
        return {"$ref": node["$ref"]}

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in STRIPPED_SCHEMA_KEYS:
            continue
        if key == "properties" and isinstance(value, dict):
            # CRITICAL: preserve every property name verbatim (e.g. "title"), sanitize values only.
            out["properties"] = {
                prop_name: _sanitize_schema_node(prop_schema)
                for prop_name, prop_schema in value.items()
            }
        elif key == "$defs" and isinstance(value, dict):
            # Preserve every definition name verbatim, sanitize definition bodies only.
            out["$defs"] = {
                def_name: _sanitize_schema_node(def_schema)
                for def_name, def_schema in value.items()
            }
        elif key == "oneOf":
            converted = _sanitize_schema_node(value)
            if "anyOf" in out and isinstance(out["anyOf"], list) and isinstance(converted, list):
                out["anyOf"].extend(converted)
            else:
                out["anyOf"] = converted
        elif key == "const":
            out["enum"] = [value]
        else:
            out[key] = _sanitize_schema_node(value)

    if "anyOf" in out and "type" in out:
        out.pop("type")

    if (
        out.get("type") == "object"
        and isinstance(out.get("properties"), dict)
        and "type" in out["properties"]
    ):
        type_prop = out["properties"]["type"]
        if (
            isinstance(type_prop, dict)
            and isinstance(type_prop.get("enum"), list)
            and len(type_prop["enum"]) == 1
        ):
            required = list(out.get("required", []))
            if "type" not in required:
                required.insert(0, "type")
                out["required"] = required

    return out


def _collect_refs_in_node(node: Any, sink: set[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _collect_refs_in_node(item, sink)
        return
    if not isinstance(node, dict):
        return
    ref = node.get("$ref")
    if isinstance(ref, str):
        sink.add(ref)
        return
    for key, value in node.items():
        if key == "$defs":
            continue
        if key == "properties" and isinstance(value, dict):
            for prop_schema in value.values():
                _collect_refs_in_node(prop_schema, sink)
        else:
            _collect_refs_in_node(value, sink)


def _prune_and_verify_defs(schema: dict[str, Any]) -> None:
    defs = schema.get("$defs")
    if not isinstance(defs, dict):
        return

    queue: list[str] = []
    direct_refs: set[str] = set()
    _collect_refs_in_node(schema, direct_refs)

    referenced: set[str] = set()
    for ref in direct_refs:
        if not ref.startswith("#/$defs/"):
            raise RuntimeError(f"Unsupported $ref target outside #/$defs/: {ref!r}")
        name = ref.removeprefix("#/$defs/")
        if name not in defs:
            raise RuntimeError(f"Dangling $ref target {ref!r} not found in $defs")
        if name not in referenced:
            referenced.add(name)
            queue.append(name)

    while queue:
        def_name = queue.pop()
        nested_refs: set[str] = set()
        _collect_refs_in_node(defs[def_name], nested_refs)
        for ref in nested_refs:
            if not ref.startswith("#/$defs/"):
                raise RuntimeError(f"Unsupported $ref target outside #/$defs/: {ref!r}")
            name = ref.removeprefix("#/$defs/")
            if name not in defs:
                raise RuntimeError(f"Dangling $ref target {ref!r} not found in $defs")
            if name not in referenced:
                referenced.add(name)
                queue.append(name)

    pruned = {name: defs[name] for name in defs if name in referenced}
    if pruned:
        schema["$defs"] = pruned
    else:
        schema.pop("$defs", None)


def _build_compact_wire_schema() -> dict[str, Any]:
    component_tags = [_component_type_tag(model_cls) for model_cls in _extract_component_models()]
    theme_fields = ThemeSpec.model_fields
    theme_properties = {
        field_name: {
            "type": "string",
            "enum": _extract_literal_values(field_info.annotation),
        }
        for field_name, field_info in theme_fields.items()
    }
    return {
        "type": "object",
        "properties": {
            "schema_version": {"type": "string", "enum": ["1.0"]},
            "mode": {"type": "string", "enum": [m.value for m in Mode]},
            "title": {"type": "string", "description": "Short screen title (1-80 chars)."},
            "theme": {
                "type": "object",
                "properties": theme_properties,
                "required": list(theme_fields.keys()),
            },
            "refresh_hint_minutes": {
                "type": "integer",
                "minimum": 1,
                "maximum": 1440,
            },
            "rationale": {
                "type": "string",
                "description": "Brief rationale for layout and color choices (max 240 chars).",
            },
            "root_id": {
                "type": "string",
                "description": "ID of the root container component.",
            },
            "components": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "Unique ASCII slug ID (1-40 chars).",
                        },
                        "type": {
                            "type": "string",
                            "enum": component_tags,
                        },
                        "props_json": {
                            "type": "string",
                            "description": (
                                "JSON-encoded object of component properties for the selected "
                                "type (excluding id and type)."
                            ),
                        },
                    },
                    "required": ["id", "type", "props_json"],
                },
            },
        },
        "required": [
            "schema_version",
            "mode",
            "title",
            "theme",
            "refresh_hint_minutes",
            "rationale",
            "root_id",
            "components",
        ],
    }


def export_wire_json_schema(compact: bool = False) -> dict[str, Any]:
    """Export a Gemini-compatible wire JSON Schema for ``SurfaceDocument``.

    Args:
        compact: When ``False`` (default), returns the sanitized full schema with
            unsupported keywords stripped, ``oneOf`` mapped to ``anyOf``, ``const``
            mapped to single-value ``enum``, and verified ``$defs``. When ``True``,
            returns a minimal flat zero-``$defs`` envelope schema for grammar-complexity
            fallback.
    """
    if compact:
        return _build_compact_wire_schema()

    raw = copy.deepcopy(SurfaceDocument.model_json_schema())
    sanitized = _sanitize_schema_node(raw)
    if not isinstance(sanitized, dict):
        raise RuntimeError("Sanitized SurfaceDocument JSON schema must be an object")
    _prune_and_verify_defs(sanitized)
    return sanitized


def _format_annotation(annotation: Any) -> str:
    if annotation is None or annotation is type(None):
        return "null"
    origin = get_origin(annotation)
    if origin is Annotated:
        return _format_annotation(get_args(annotation)[0])
    if origin is Literal:
        vals = ", ".join(repr(v) for v in get_args(annotation))
        return f"Literal[{vals}]"
    if origin in (Union, types.UnionType):
        parts = [_format_annotation(a) for a in get_args(annotation)]
        return " | ".join(parts)
    if origin is list:
        elem = _format_annotation(get_args(annotation)[0])
        return f"list[{elem}]"
    if isinstance(annotation, type):
        return annotation.__name__
    return str(annotation)


def _collect_meta_bounds(meta_items: tuple[Any, ...] | list[Any], prefix: str = "") -> list[str]:
    bounds: list[str] = []
    for meta in meta_items:
        if isinstance(meta, FieldInfo):
            bounds.extend(_collect_meta_bounds(meta.metadata, prefix=prefix))
            continue
        for attr, fmt in (
            ("min_length", "min_len={v}"),
            ("max_length", "max_len={v}"),
            ("ge", ">= {v}"),
            ("gt", "> {v}"),
            ("le", "<= {v}"),
            ("lt", "< {v}"),
            ("pattern", "pattern={v}"),
        ):
            val = getattr(meta, attr, None)
            if val is not None:
                text = fmt.format(v=val)
                bounds.append(f"{prefix}{text}" if prefix else text)
    return bounds


def _collect_annotation_bounds(annotation: Any, prefix: str = "") -> list[str]:
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        found = _collect_meta_bounds(args[1:], prefix=prefix)
        found.extend(_collect_annotation_bounds(args[0], prefix=prefix))
        return found
    if origin in (Union, types.UnionType):
        found = []
        for arg in get_args(annotation):
            if arg is not type(None):
                found.extend(_collect_annotation_bounds(arg, prefix=prefix))
        return found
    if origin is list:
        elem_args = get_args(annotation)
        if elem_args:
            return _collect_annotation_bounds(elem_args[0], prefix="items: ")
    return []


def _extract_bounds(field_info: FieldInfo) -> str:
    bounds = _collect_meta_bounds(field_info.metadata)
    for item in _collect_annotation_bounds(field_info.annotation):
        if item not in bounds:
            bounds.append(item)
    return ", ".join(bounds) if bounds else "—"


def _extract_submodel(annotation: Any) -> type[BaseModel] | None:
    origin = get_origin(annotation)
    if origin is Annotated:
        return _extract_submodel(get_args(annotation)[0])
    if origin in (Union, types.UnionType):
        for arg in get_args(annotation):
            sub = _extract_submodel(arg)
            if sub is not None:
                return sub
        return None
    if origin is list:
        return _extract_submodel(get_args(annotation)[0])
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _render_fields_table(model_cls: type[BaseModel], *, skip_fields: set[str]) -> list[str]:
    lines = [
        "| Field | Type | Required / Default | Bounds |",
        "|---|---|---|---|",
    ]
    for name, field_info in model_cls.model_fields.items():
        if name in skip_fields:
            continue
        type_str = _format_annotation(field_info.annotation).replace("|", r"\|")
        if field_info.is_required():
            req_str = "**required**"
        elif field_info.default_factory is not None:
            req_str = "default factory"
        else:
            req_str = f"`{field_info.default!r}`"
        bounds = _extract_bounds(field_info)
        lines.append(f"| `{name}` | `{type_str}` | {req_str} | {bounds} |")
    return lines


def export_catalog_markdown() -> str:
    """Export a deterministic Markdown catalog dynamically introspected from ``catalog.py``."""
    models = _extract_component_models()
    models_by_tag = {_component_type_tag(m): m for m in models}

    color_tokens = list(get_args(ColorToken))
    weather_icons = list(get_args(WeatherIconName))
    all_icons = list(get_args(IconName))
    weather_set = set(weather_icons)
    ui_only_icons = [icon for icon in all_icons if icon not in weather_set]
    modes = [m.value for m in Mode]

    lines: list[str] = [
        "# Wall-E `genui` Declarative Surface Catalog (v1.0)",
        "",
        "## 1. Document Envelope (`SurfaceDocument`)",
        "",
        "Every screen is a flat, non-recursive JSON AST referencing components by "
        "unique ASCII slug IDs.",
        "",
        *_render_fields_table(SurfaceDocument, skip_fields=set()),
        "",
        f"- **Supported `mode` values ({len(modes)}):** " + ", ".join(f"`{m}`" for m in modes),
        "",
        "### `ThemeSpec`",
        "",
        *_render_fields_table(ThemeSpec, skip_fields=set()),
        "",
        "## 2. Spectra 6 `ColorToken` Palette & Contrast Rules",
        "",
        f"- **Allowed `ColorToken` values ({len(color_tokens)}):** "
        + ", ".join(f"`{c}`" for c in color_tokens),
        "  - **Physical Spectra 6 inks (6):** `black`, `white`, `red`, `yellow`, `blue`, `green`",
        "  - **Semantic aliases (2):** `accent` (resolves to `theme.accent`), "
        "`muted` (2x2 Bayer halftone stipple)",
        "- **Spectra 6 Contrast Rules (Enforced by Validator):**",
        "  - Raw hex colors (e.g. `#ff0000`) are forbidden; use only the 8 `ColorToken` names.",
        "  - Never set foreground color equal to the effective inherited background "
        "(`theme.canvas_bg` -> `column`/`row`/`card.bg`).",
        "  - `accent` resolves to `theme.accent` before contrast evaluation.",
        "  - Never use `yellow` foreground on a `white` background for small text "
        "(`body`, `caption`, `mono`), `badge`, `key_value_list`, or `qr_code`; "
        "use `yellow` as a badge/banner fill with `black` foreground ink instead.",
        "  - Avoid `white` foreground ink on a `yellow` background (prefer `black` on `yellow`).",
        "",
        "## 3. Bounded Component Catalog (19 Components)",
        "",
    ]

    categories: tuple[tuple[str, frozenset[str]], ...] = (
        ("Layout Containers", CONTAINER_TYPES),
        ("Editorial Components", EDITORIAL_TYPES),
        ("Data & Visualization Components", DATA_VIZ_TYPES),
    )

    for cat_name, cat_types in categories:
        cat_models = [m for m in models if _component_type_tag(m) in cat_types]
        lines.append(f"### {cat_name} ({len(cat_models)})")
        lines.append("")
        for model_cls in cat_models:
            tag = _component_type_tag(model_cls)
            desc = _COMPONENT_DESCRIPTIONS.get(tag, "")
            lines.append(f"#### `{tag}` (`{model_cls.__name__}`)")
            if desc:
                lines.append("")
                lines.append(desc)
            lines.append("")
            lines.extend(_render_fields_table(model_cls, skip_fields={"id", "type"}))
            lines.append("")

            seen_submodels: set[type[BaseModel]] = set()
            for field_info in model_cls.model_fields.values():
                sub = _extract_submodel(field_info.annotation)
                if sub is not None and sub not in seen_submodels:
                    seen_submodels.add(sub)
                    lines.append(f"**Item schema (`{sub.__name__}`):**")
                    lines.append("")
                    lines.extend(_render_fields_table(sub, skip_fields=set()))
                    lines.append("")

    # Sanity check all 19 tags were rendered
    rendered_tags = set(models_by_tag.keys())
    if len(rendered_tags) != 19:
        raise RuntimeError(f"Expected 19 catalog components, found {len(rendered_tags)}")

    lines.extend(
        [
            "## 4. Procedural Vector Icons (26 Total)",
            "",
            f"- **Weather Icons (`WeatherIconName`, {len(weather_icons)}):** "
            + ", ".join(f"`{name}`" for name in weather_icons),
            f"- **UI-Specific Icons ({len(ui_only_icons)}, combined with weather = "
            f"{len(all_icons)} `IconName` values):** "
            + ", ".join(f"`{name}`" for name in ui_only_icons),
            "",
            "## 5. Graph, Bounds & Security Invariants",
            "",
            f"- **Node count:** `1 <= len(components) <= {MAX_COMPONENTS}`.",
            f"- **Tree depth:** `max_depth <= {MAX_TREE_DEPTH}` "
            "(root container is depth `1`; depth `7` is rejected).",
            "- **IDs:** Unique ASCII slugs matching `^[a-zA-Z0-9_-]{1,40}$`.",
            "- **Root:** `root_id` must exist in `components` and be a container "
            "(`column`, `row`, `grid`, or `card`).",
            "- **Strict Tree:** No dangling child IDs, no self-references, no cycles, "
            "no duplicate child refs, and no shared multi-parent children.",
            "- **Weights & Numbers:** `column`/`row` `weights` length must match `children` "
            "length; all floats must be finite (no `NaN`/`Infinity`) and booleans are rejected "
            "as numeric values.",
            "- **QR Code Security:** `qr_code.data` rejects executable URL schemes "
            "(`javascript:`, `vbscript:`, `data:`), including whitespace/control-character "
            "obfuscated variants.",
            "",
        ]
    )

    return "\n".join(lines)
