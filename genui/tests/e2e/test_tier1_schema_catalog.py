"""Tier 1 opaque-box E2E tests for Schema, Catalog & Validator (F01-F04).

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
Exercises only the public ``python -m genui validate`` and ``python -m genui catalog``
CLI subcommands and their JSON / Markdown outputs.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ALL_COMPONENT_TYPES,
    ALL_MODES,
    GEMINI_FORBIDDEN_SCHEMA_KEYWORDS,
    THEME_STYLES,
    CLIResult,
)
from sample_docs import (
    dark_theme_doc,
    degenerate_charts_doc,
    extreme_overflow_doc,
    grid_layout_doc,
    kitchen_sink_all_19_components_doc,
    minimal_valid_doc,
    orphan_node_doc,
    qr_showcase_doc,
    ui_icons_showcase_doc,
    weather_icons_showcase_doc,
    weighted_layout_doc,
    write_doc_json,
)

pytestmark = pytest.mark.tier1

_PHYSICAL_INKS = ("black", "white", "red", "yellow", "blue", "green")


# ---------------------------------------------------------------------------
# Local Opaque-Box Validation & Schema Inspection Helpers
# ---------------------------------------------------------------------------


def _validate_json(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    doc: dict[str, Any],
    *,
    strict: bool = False,
    filename: str = "doc.json",
) -> tuple[CLIResult, dict[str, Any]]:
    path = write_doc_json(tmp_path, doc, filename)
    args: list[str | Path] = ["validate", path]
    if strict:
        args.append("--strict")
    args.append("--json")
    res = cli_runner(args)
    report = res.json_stdout()
    assert isinstance(report, dict), f"Expected JSON object ValidationReport, got {type(report)}"
    return res, report


def _assert_report_valid(
    res: CLIResult,
    report: dict[str, Any],
    *,
    allow_warnings: bool = False,
) -> None:
    res.assert_ok("validate expected valid document")
    assert report.get("valid") is True, f"Expected valid=True, got report={report}"
    assert isinstance(report.get("errors"), list) and report["errors"] == [], (
        f"Expected empty errors list, got {report.get('errors')}"
    )
    assert isinstance(report.get("warnings"), list), (
        f"Expected warnings list, got {type(report.get('warnings'))}"
    )
    if not allow_warnings:
        assert report["warnings"] == [], f"Expected empty warnings, got {report['warnings']}"


def _walk_schema_forbidden_keywords(obj: Any, path: str = "$") -> list[str]:
    """Recursively return all paths where Gemini-disallowed JSON Schema keywords appear."""
    hits: list[str] = []
    if isinstance(obj, dict):
        for key, val in obj.items():
            if key in GEMINI_FORBIDDEN_SCHEMA_KEYWORDS:
                hits.append(f"{path}.{key}")
            hits.extend(_walk_schema_forbidden_keywords(val, f"{path}.{key}"))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_walk_schema_forbidden_keywords(item, f"{path}[{idx}]"))
    return hits


def _collect_refs(obj: Any) -> list[str]:
    refs: list[str] = []
    if isinstance(obj, dict):
        ref = obj.get("$ref")
        if isinstance(ref, str):
            refs.append(ref)
        for val in obj.values():
            refs.extend(_collect_refs(val))
    elif isinstance(obj, list):
        for item in obj:
            refs.extend(_collect_refs(item))
    return refs


def _find_schema_ref_cycles(schema: dict[str, Any]) -> list[list[str]]:
    """Detect any ``$ref`` cycles (including root self-recursion ``#``) via 3-color DFS."""
    defs = schema.get("$defs") or schema.get("definitions") or {}
    if not isinstance(defs, dict):
        defs = {}

    def _ref_target(ref: str) -> str | None:
        if ref == "#":
            return "__ROOT__"
        for prefix in ("#/$defs/", "#/definitions/"):
            if ref.startswith(prefix):
                return ref[len(prefix) :].split("/", 1)[0]
        return None

    graph: dict[str, set[str]] = {"__ROOT__": set()}
    for key, val in schema.items():
        if key in ("$defs", "definitions"):
            continue
        for ref in _collect_refs(val):
            target = _ref_target(ref)
            if target is not None:
                graph["__ROOT__"].add(target)

    for def_name, def_body in defs.items():
        targets: set[str] = set()
        for ref in _collect_refs(def_body):
            target = _ref_target(ref)
            if target is not None:
                targets.add(target)
        graph[def_name] = targets

    # 0 = WHITE, 1 = GRAY, 2 = BLACK
    color: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []

    def _dfs(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for nxt in sorted(graph.get(node, ())):
            state = color.get(nxt, 0)
            if state == 1:
                idx = stack.index(nxt)
                cycles.append([*stack[idx:], nxt])
            elif state == 0:
                _dfs(nxt)
        stack.pop()
        color[node] = 2

    for node in sorted(graph.keys()):
        if color.get(node, 0) == 0:
            _dfs(node)
    return cycles


def _extract_schema_type_literals(schema: Any) -> set[str]:
    """Recursively extract string literal values used for component ``type`` discriminators."""
    found: set[str] = set()

    def _collect_literals_from_type_node(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("const"), str):
                found.add(node["const"])
            enum_vals = node.get("enum")
            if isinstance(enum_vals, list):
                for item in enum_vals:
                    if isinstance(item, str):
                        found.add(item)
            for key in ("anyOf", "oneOf"):
                branches = node.get(key)
                if isinstance(branches, list):
                    for branch in branches:
                        _collect_literals_from_type_node(branch)

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            props = obj.get("properties")
            if isinstance(props, dict) and "type" in props:
                _collect_literals_from_type_node(props["type"])
            disc = obj.get("discriminator")
            if isinstance(disc, dict) and isinstance(disc.get("mapping"), dict):
                for k in disc["mapping"]:
                    if isinstance(k, str):
                        found.add(k)
            for val in obj.values():
                _walk(val)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(schema)
    return found


def _collect_property_names(obj: Any) -> set[str]:
    names: set[str] = set()
    if isinstance(obj, dict):
        props = obj.get("properties")
        if isinstance(props, dict):
            names.update(k for k in props if isinstance(k, str))
        for val in obj.values():
            names.update(_collect_property_names(val))
    elif isinstance(obj, list):
        for item in obj:
            names.update(_collect_property_names(item))
    return names


# ---------------------------------------------------------------------------
# F01-F03: Valid SurfaceDocument Validation Tests
# ---------------------------------------------------------------------------


def test_validate_minimal_valid_document_json(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Minimal valid SurfaceDocument passes ``validate --json`` with empty errors/warnings."""
    res, report = _validate_json(cli_runner, tmp_path, minimal_valid_doc())
    _assert_report_valid(res, report)
    if "document" in report and report["document"] is not None:
        assert report["document"]["schema_version"] == "1.0"
        assert report["document"]["root_id"] == "root"


def test_validate_minimal_valid_document_human_output(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Minimal valid SurfaceDocument passes human-readable ``validate`` with exit 0."""
    doc_path = write_doc_json(tmp_path, minimal_valid_doc(), "minimal.json")
    res = cli_runner(["validate", doc_path]).assert_ok("human-readable validate")
    combined = (res.stdout + res.stderr).strip()
    assert combined, "Expected non-empty human-readable validation summary"
    assert "Traceback (most recent call last)" not in combined


def test_validate_kitchen_sink_all_19_components_and_8_color_tokens(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Kitchen-sink doc exercising all 19 primitives and all 8 ColorTokens passes ``--strict``."""
    doc = kitchen_sink_all_19_components_doc()
    present_types = {comp["type"] for comp in doc["components"]}
    assert present_types == ALL_COMPONENT_TYPES

    res, report = _validate_json(cli_runner, tmp_path, doc, strict=True, filename="kitchen.json")
    _assert_report_valid(res, report)


@pytest.mark.parametrize("mode", ALL_MODES)
def test_validate_all_7_canonical_modes(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    mode: str,
) -> None:
    """Every canonical underscore Mode value in PROJECT.md validates cleanly."""
    doc = minimal_valid_doc(mode=mode)
    res, report = _validate_json(cli_runner, tmp_path, doc, filename=f"mode_{mode}.json")
    _assert_report_valid(res, report)


def test_validate_all_3_theme_styles_and_dark_theme(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """All 3 ThemeSpec styles (editorial, swiss_grid, poster) and dark_theme_doc pass --strict."""
    for style in THEME_STYLES:
        doc = minimal_valid_doc()
        doc["theme"] = copy.deepcopy(doc["theme"])
        doc["theme"]["style"] = style
        res, report = _validate_json(
            cli_runner,
            tmp_path,
            doc,
            strict=True,
            filename=f"style_{style}.json",
        )
        _assert_report_valid(res, report)

    res_dark, report_dark = _validate_json(
        cli_runner,
        tmp_path,
        dark_theme_doc(),
        strict=True,
        filename="dark_theme.json",
    )
    _assert_report_valid(res_dark, report_dark)


def test_validate_all_4_container_types_as_root(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """All 4 container types (column, row, grid, card) are accepted as ``root_id``."""
    card_root_doc = minimal_valid_doc(
        title="Card Root Surface",
        root_id="root_card",
        components=[
            {
                "id": "root_card",
                "type": "card",
                "title": "Standalone Card",
                "padding": 10,
                "children": ["card_body"],
            },
            {
                "id": "card_body",
                "type": "text",
                "content": "Valid card container root.",
                "variant": "body",
                "color": "black",
            },
        ],
    )
    cases = [
        ("column", minimal_valid_doc()),
        ("row", weighted_layout_doc()),
        ("grid", grid_layout_doc()),
        ("card", card_root_doc),
    ]
    for root_type, doc in cases:
        res, report = _validate_json(
            cli_runner,
            tmp_path,
            doc,
            strict=True,
            filename=f"root_{root_type}.json",
        )
        _assert_report_valid(res, report)


def test_validate_all_11_weather_icons_and_15_ui_icons(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """All 11 WeatherIconName values and all 15 UI IconName values pass ``validate --strict``."""
    res_wx, report_wx = _validate_json(
        cli_runner,
        tmp_path,
        weather_icons_showcase_doc(),
        strict=True,
        filename="weather_icons.json",
    )
    _assert_report_valid(res_wx, report_wx)

    res_ui, report_ui = _validate_json(
        cli_runner,
        tmp_path,
        ui_icons_showcase_doc(),
        strict=True,
        filename="ui_icons.json",
    )
    _assert_report_valid(res_ui, report_ui)


def test_validate_safe_qr_schemes_accepted(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Safe QR schemes (https, http, mailto, WIFI, plain text) pass ``validate --strict``."""
    safe_payloads = [
        ("https", "https://example.com/wall-e"),
        ("http", "http://localhost:8765"),
        ("mailto", "mailto:wall-e@example.com"),
        ("wifi", "WIFI:S:Home;T:WPA;P:secret;;"),
        ("plain", "Hello Wall-E"),
    ]
    for slug, payload in safe_payloads:
        doc = qr_showcase_doc(data=payload, label=f"QR {slug}")
        res, report = _validate_json(
            cli_runner,
            tmp_path,
            doc,
            strict=True,
            filename=f"qr_{slug}.json",
        )
        _assert_report_valid(res, report)


def test_validate_degenerate_charts_and_dense_max_bounds_accepted(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Degenerate finite charts and exact upper-bound dense collections pass ``--strict``."""
    res_deg, report_deg = _validate_json(
        cli_runner,
        tmp_path,
        degenerate_charts_doc(),
        strict=True,
        filename="degenerate_charts.json",
    )
    _assert_report_valid(res_deg, report_deg)

    res_dense, report_dense = _validate_json(
        cli_runner,
        tmp_path,
        extreme_overflow_doc(),
        strict=True,
        filename="extreme_overflow.json",
    )
    _assert_report_valid(res_dense, report_dense)


# ---------------------------------------------------------------------------
# F04: Catalog & Gemini-Safe Wire JSON Schema Exporter Tests
# ---------------------------------------------------------------------------


def test_catalog_json_schema_valid_gemini_safe_non_recursive_all_19_types(
    cli_runner: Callable[..., CLIResult],
) -> None:
    """``catalog --format json-schema`` is Gemini-safe, acyclic, and declares all 19 primitives."""
    res = cli_runner(["catalog", "--format", "json-schema"]).assert_ok("catalog json-schema")
    schema = res.json_stdout()
    assert isinstance(schema, dict)
    assert schema.get("type") == "object" or "properties" in schema

    forbidden_hits = _walk_schema_forbidden_keywords(schema)
    assert not forbidden_hits, f"Gemini-disallowed schema keywords found: {forbidden_hits}"

    cycles = _find_schema_ref_cycles(schema)
    assert not cycles, f"Recursive $ref cycles found in wire JSON Schema: {cycles}"

    type_literals = _extract_schema_type_literals(schema)
    missing_types = ALL_COMPONENT_TYPES - type_literals
    assert not missing_types, (
        f"Wire JSON Schema missing component type literals: {sorted(missing_types)}"
    )


def test_catalog_compact_schema_valid_and_gemini_safe(
    cli_runner: Callable[..., CLIResult],
) -> None:
    """``catalog --format compact-schema`` is valid JSON, Gemini-safe, acyclic, with core keys."""
    res = cli_runner(["catalog", "--format", "compact-schema"]).assert_ok("catalog compact-schema")
    schema = res.json_stdout()
    assert isinstance(schema, dict)
    assert schema.get("type") == "object" or "properties" in schema

    forbidden_hits = _walk_schema_forbidden_keywords(schema)
    assert not forbidden_hits, f"Gemini-disallowed keywords in compact-schema: {forbidden_hits}"

    cycles = _find_schema_ref_cycles(schema)
    assert not cycles, f"Recursive $ref cycles in compact-schema: {cycles}"

    prop_names = _collect_property_names(schema)
    for envelope_key in ("mode", "title", "root_id", "components"):
        assert envelope_key in prop_names, (
            f"compact-schema missing envelope property {envelope_key!r} "
            f"(found: {sorted(prop_names)})"
        )


def test_catalog_markdown_contains_all_19_components_and_palette(
    cli_runner: Callable[..., CLIResult],
) -> None:
    """``catalog --format markdown`` documents all 19 primitives and all 6 Spectra 6 inks."""
    res = cli_runner(["catalog", "--format", "markdown"]).assert_ok("catalog markdown")
    md = res.stdout.strip()
    assert md, "Expected non-empty Markdown catalog output"
    assert any(line.lstrip().startswith("#") for line in md.splitlines()), (
        "Expected at least one Markdown heading ('#') in catalog output"
    )

    md_lower = md.lower()
    missing_types = [t for t in sorted(ALL_COMPONENT_TYPES) if t not in md_lower]
    assert not missing_types, f"Markdown catalog missing component types: {missing_types}"

    missing_inks = [ink for ink in _PHYSICAL_INKS if ink not in md_lower]
    assert not missing_inks, f"Markdown catalog missing Spectra 6 ink names: {missing_inks}"


def test_catalog_out_flag_writes_files_for_all_formats(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """``catalog --format <fmt> --out <path>`` writes valid non-empty files for all 3 formats."""
    for fmt, filename in (
        ("json-schema", "wire_schema.json"),
        ("compact-schema", "compact_schema.json"),
        ("markdown", "catalog.md"),
    ):
        out_path = tmp_path / "catalog_out" / filename
        cli_runner(["catalog", "--format", fmt, "--out", out_path]).assert_ok(
            f"catalog --out {fmt}"
        )
        assert out_path.is_file() and out_path.stat().st_size > 0, (
            f"Catalog output file missing or empty for format={fmt}: {out_path}"
        )
        content = out_path.read_text(encoding="utf-8")
        if fmt == "markdown":
            assert "#" in content
            for comp_type in ALL_COMPONENT_TYPES:
                assert comp_type in content.lower()
        else:
            parsed = json.loads(content)
            assert isinstance(parsed, dict)
            assert not _walk_schema_forbidden_keywords(parsed)


def test_catalog_json_schema_is_deterministic(
    cli_runner: Callable[..., CLIResult],
) -> None:
    """Sequential ``catalog --format json-schema`` invocations return identical JSON structures."""
    res_a = cli_runner(["catalog", "--format", "json-schema"]).assert_ok("catalog run A")
    res_b = cli_runner(["catalog", "--format", "json-schema"]).assert_ok("catalog run B")
    assert res_a.json_stdout() == res_b.json_stdout()


# ---------------------------------------------------------------------------
# F03: Orphan Warning vs Strict Error Semantics
# ---------------------------------------------------------------------------


def test_validate_orphan_node_warning_default_vs_error_strict(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Unreachable orphan component warns under default validate and fails under ``--strict``."""
    doc = orphan_node_doc()
    res_default, rep_default = _validate_json(
        cli_runner,
        tmp_path,
        doc,
        strict=False,
        filename="orphan_default.json",
    )
    res_default.assert_ok("orphan default mode should succeed with warning")
    assert rep_default.get("valid") is True
    assert rep_default.get("errors") == []
    warnings = rep_default.get("warnings")
    assert isinstance(warnings, list) and len(warnings) >= 1
    assert all(w.get("severity") == "warning" for w in warnings)
    warn_blob = " ".join(
        f"{w.get('code', '')} {w.get('path', '')} {w.get('message', '')} {w.get('hint', '')}"
        for w in warnings
    ).lower()
    assert any(kw in warn_blob for kw in ("orphan", "unreach", "unused", "orphan_1")), (
        f"Expected orphan/unreachable warning semantics, got: {warnings}"
    )

    res_strict, rep_strict = _validate_json(
        cli_runner,
        tmp_path,
        doc,
        strict=True,
        filename="orphan_strict.json",
    )
    res_strict.assert_exit(1, "orphan strict mode should exit 1")
    assert rep_strict.get("valid") is False
    strict_errors = rep_strict.get("errors")
    strict_warnings = rep_strict.get("warnings")
    assert isinstance(strict_errors, list) and isinstance(strict_warnings, list), (
        f"Expected errors/warnings lists in strict report, got: {rep_strict}"
    )
    strict_issues = strict_errors + strict_warnings
    assert len(strict_issues) >= 1, (
        f"Expected >=1 diagnostic issue in strict mode, got: {rep_strict}"
    )
    for issue in strict_issues:
        assert isinstance(issue, dict), f"Issue must be dict, got {issue!r}"
        assert issue.get("severity") in ("error", "warning"), (
            f"Unexpected issue severity in strict report: {issue}"
        )
        assert isinstance(issue.get("code"), str) and issue["code"], (
            f"Issue code must be non-empty str: {issue}"
        )
        assert isinstance(issue.get("message"), str) and issue["message"], (
            f"Issue message must be non-empty str: {issue}"
        )
        assert isinstance(issue.get("path"), str), f"Issue path must be str: {issue}"
    issue_blob = " ".join(
        f"{item.get('code', '')} {item.get('path', '')} "
        f"{item.get('message', '')} {item.get('hint', '')}"
        for item in strict_issues
    ).lower()
    assert any(kw in issue_blob for kw in ("orphan", "unreach", "unused", "orphan_1")), (
        f"Expected orphan/unreachable strict diagnostic semantics, got: {strict_issues}"
    )
