"""Tier 2 boundary & negative opaque-box E2E tests for Schema, Catalog & Validator (F01-F04).

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
Follows all Contract Alignment Rules in TEST_INFRA.md:
- Depth boundary uses depth 5 (valid) vs depth 8 (invalid).
- Issue matching checks structural fields + case-insensitive semantic keywords
  rather than brittle hardcoded private ``ValidationIssue.code`` strings.
- Contrast checks enforce ``--strict`` error and accept error-or-warning under default mode.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import pytest
from helpers import CLIResult
from sample_docs import (
    cycle_doc,
    dangling_child_doc,
    duplicate_id_doc,
    extra_field_doc,
    illegible_contrast_doc,
    invalid_numeric_doc,
    max_depth_doc,
    minimal_valid_doc,
    n_nodes_doc,
    non_container_root_doc,
    oversized_bounds_doc,
    qr_showcase_doc,
    raw_hex_color_doc,
    unknown_type_doc,
    unsafe_qr_doc,
    write_doc_json,
)

pytestmark = pytest.mark.tier2


# ---------------------------------------------------------------------------
# Local Opaque-Box Validation Assertion Helpers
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


def _issues_text_blob(issues: list[dict[str, Any]]) -> str:
    return " ".join(
        f"{item.get('code', '')} {item.get('path', '')} "
        f"{item.get('message', '')} {item.get('hint', '')}"
        for item in issues
    ).lower()


def _assert_validation_failed(
    res: CLIResult,
    report: dict[str, Any],
    *,
    keywords: tuple[str, ...] = (),
    context: str = "",
) -> None:
    res.assert_exit(1, context or "expected validation failure")
    assert report.get("valid") is False, f"[{context}] Expected valid=False, got {report}"
    errors = report.get("errors")
    assert isinstance(errors, list) and len(errors) >= 1, (
        f"[{context}] Expected >=1 error in ValidationReport, got {errors!r}"
    )
    for issue in errors:
        assert isinstance(issue, dict), f"[{context}] Issue must be dict, got {issue!r}"
        assert issue.get("severity") == "error", f"[{context}] Expected severity='error': {issue}"
        assert isinstance(issue.get("code"), str) and issue["code"], (
            f"[{context}] Issue code must be non-empty str: {issue}"
        )
        assert isinstance(issue.get("message"), str) and issue["message"], (
            f"[{context}] Issue message must be non-empty str: {issue}"
        )
        assert isinstance(issue.get("path"), str), f"[{context}] Issue path must be str: {issue}"
    if keywords:
        blob = _issues_text_blob(errors)
        assert any(kw in blob for kw in keywords), (
            f"[{context}] Expected one of keywords {keywords} in error diagnostics, got:\n{errors}"
        )


def _assert_strict_validation_failed(
    res: CLIResult,
    report: dict[str, Any],
    *,
    keywords: tuple[str, ...] = (),
    context: str = "",
) -> None:
    res.assert_exit(1, context or "expected strict validation failure")
    assert report.get("valid") is False, f"[{context}] Expected valid=False, got {report}"
    errors = report.get("errors")
    warnings = report.get("warnings")
    assert isinstance(errors, list) and isinstance(warnings, list), (
        f"[{context}] Expected errors/warnings lists in ValidationReport, got {report!r}"
    )
    issues = errors + warnings
    assert len(issues) >= 1, (
        f"[{context}] Expected >=1 issue in strict ValidationReport, got {report!r}"
    )
    for issue in issues:
        assert isinstance(issue, dict), f"[{context}] Issue must be dict, got {issue!r}"
        assert issue.get("severity") in ("error", "warning"), (
            f"[{context}] Unexpected severity in strict report: {issue}"
        )
        assert isinstance(issue.get("code"), str) and issue["code"], (
            f"[{context}] Issue code must be non-empty str: {issue}"
        )
        assert isinstance(issue.get("message"), str) and issue["message"], (
            f"[{context}] Issue message must be non-empty str: {issue}"
        )
        assert isinstance(issue.get("path"), str), f"[{context}] Issue path must be str: {issue}"
    if keywords:
        blob = _issues_text_blob(issues)
        assert any(kw in blob for kw in keywords), (
            f"[{context}] Expected one of keywords {keywords} in strict diagnostics, got:\n{issues}"
        )


def _assert_validation_passed(res: CLIResult, report: dict[str, Any], context: str = "") -> None:
    res.assert_ok(context or "expected validation success")
    assert report.get("valid") is True, f"[{context}] Expected valid=True, got {report}"
    assert report.get("errors") == [], f"[{context}] Expected empty errors, got {report}"


# ---------------------------------------------------------------------------
# Graph, Topology, Depth & Node Count Boundaries (F01, F03)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cycle_kind", ["self", "two_node", "three_node"])
def test_reject_cycles_self_two_node_three_node(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    cycle_kind: Literal["self", "two_node", "three_node"],
) -> None:
    """Self, 2-node, and 3-node container cycles are rejected with cycle diagnostics."""
    res, report = _validate_json(
        cli_runner,
        tmp_path,
        cycle_doc(cycle_kind),
        filename=f"cycle_{cycle_kind}.json",
    )
    _assert_validation_failed(
        res,
        report,
        keywords=("cycle", "loop", "circular", "acyclic", "recursive", "self", "itself"),
        context=f"cycle_{cycle_kind}",
    )


def test_depth_boundary_valid_5_vs_invalid_8(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Depth 5 container chain passes; depth 8 exceeds the depth limit and fails."""
    res_ok, rep_ok = _validate_json(
        cli_runner,
        tmp_path,
        max_depth_doc(5),
        filename="depth_5.json",
    )
    _assert_validation_passed(res_ok, rep_ok, context="depth=5")

    res_bad, rep_bad = _validate_json(
        cli_runner,
        tmp_path,
        max_depth_doc(8),
        filename="depth_8.json",
    )
    _assert_validation_failed(
        res_bad,
        rep_bad,
        keywords=("depth", "nest", "level", "deep"),
        context="depth=8",
    )


def test_node_count_boundary_valid_60_vs_invalid_61_and_empty_0(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Exact 60 components pass; 61 components and empty 0 components fail."""
    res_60, rep_60 = _validate_json(cli_runner, tmp_path, n_nodes_doc(60), filename="n_60.json")
    _assert_validation_passed(res_60, rep_60, context="count=60")

    res_61, rep_61 = _validate_json(cli_runner, tmp_path, n_nodes_doc(61), filename="n_61.json")
    _assert_validation_failed(
        res_61,
        rep_61,
        keywords=("60", "61", "component", "node", "count", "limit", "max", "many", "length"),
        context="count=61",
    )

    res_0, rep_0 = _validate_json(
        cli_runner,
        tmp_path,
        oversized_bounds_doc("empty_components"),
        filename="n_0.json",
    )
    _assert_validation_failed(
        res_0,
        rep_0,
        keywords=("component", "empty", "least", "min", "root"),
        context="count=0",
    )


def test_reject_dangling_child_reference(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Dangling child ID referencing a non-existent component fails validation."""
    res, report = _validate_json(
        cli_runner, tmp_path, dangling_child_doc(), filename="dangling.json"
    )
    _assert_validation_failed(
        res,
        report,
        keywords=("missing", "dangling", "unknown", "exist", "child", "missing_child_id"),
        context="dangling_child",
    )


def test_reject_duplicate_component_ids(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Duplicate component IDs in flat components[] fail validation."""
    res, report = _validate_json(cli_runner, tmp_path, duplicate_id_doc(), filename="dup.json")
    _assert_validation_failed(
        res,
        report,
        keywords=("duplicate", "unique", "dup", "id"),
        context="duplicate_id",
    )


def test_reject_non_container_root(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Document whose root_id points to a leaf component fails validation."""
    res, report = _validate_json(
        cli_runner,
        tmp_path,
        non_container_root_doc(),
        filename="leaf_root.json",
    )
    _assert_validation_failed(
        res,
        report,
        keywords=("root", "container", "leaf_root", "column", "text"),
        context="non_container_root",
    )


def test_reject_missing_root_id_reference_and_omitted_key(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Both a root_id pointing to an absent ID and an omitted root_id key fail validation."""
    doc_absent = minimal_valid_doc(root_id="does_not_exist")
    res_a, rep_a = _validate_json(cli_runner, tmp_path, doc_absent, filename="root_absent.json")
    _assert_validation_failed(
        res_a,
        rep_a,
        keywords=("root", "missing", "exist", "unknown", "does_not_exist"),
        context="missing_root_ref",
    )

    doc_omitted = minimal_valid_doc()
    del doc_omitted["root_id"]
    res_b, rep_b = _validate_json(cli_runner, tmp_path, doc_omitted, filename="root_omitted.json")
    _assert_validation_failed(
        res_b,
        rep_b,
        keywords=("root", "missing", "required", "field"),
        context="omitted_root_key",
    )


# ---------------------------------------------------------------------------
# Strict Catalog, Extra Fields, Color Tokens & Security (F01, F02, F03)
# ---------------------------------------------------------------------------


def test_reject_unknown_component_type(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Unregistered component type (video_player) fails validation."""
    res, report = _validate_json(cli_runner, tmp_path, unknown_type_doc(), filename="unknown.json")
    _assert_validation_failed(
        res,
        report,
        keywords=("type", "video_player", "union", "tag", "unknown", "component"),
        context="unknown_type",
    )


@pytest.mark.parametrize("target", ["document", "theme", "component"])
def test_reject_extra_forbid_fields_document_theme_component(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    target: Literal["document", "theme", "component"],
) -> None:
    """``extra='forbid'`` rejects unexpected keys on envelope, ThemeSpec, and components."""
    res, report = _validate_json(
        cli_runner,
        tmp_path,
        extra_field_doc(target),
        filename=f"extra_{target}.json",
    )
    _assert_validation_failed(
        res,
        report,
        keywords=("extra", "forbid", "unexpected", "onclick", "unknown"),
        context=f"extra_{target}",
    )


def test_reject_raw_hex_color_token(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Raw hex color ``#FF00AA`` outside closed Spectra 6 ColorToken enum fails validation."""
    res, report = _validate_json(cli_runner, tmp_path, raw_hex_color_doc(), filename="hex.json")
    _assert_validation_failed(
        res,
        report,
        keywords=("color", "#ff00aa", "literal", "token", "invalid", "input"),
        context="raw_hex_color",
    )


@pytest.mark.parametrize(
    "unsafe_scheme",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "JaVaScRiPt:alert(1)",
        "   javascript:alert(1)",
    ],
    ids=["javascript", "data", "vbscript", "mixed_case_js", "leading_ws_js"],
)
def test_reject_unsafe_qr_schemes_including_mixed_case_and_whitespace(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    unsafe_scheme: str,
) -> None:
    """Dangerous QR URI schemes (including mixed-case and leading whitespace) are rejected."""
    res, report = _validate_json(
        cli_runner,
        tmp_path,
        unsafe_qr_doc(unsafe_scheme),
        filename="unsafe_qr.json",
    )
    _assert_validation_failed(
        res,
        report,
        keywords=(
            "qr",
            "scheme",
            "unsafe",
            "forbidden",
            "javascript",
            "data",
            "vbscript",
            "url",
            "uri",
        ),
        context=f"unsafe_qr:{unsafe_scheme}",
    )


@pytest.mark.parametrize("contrast_kind", ["same_ink", "yellow_on_white_body"])
def test_contrast_violations_default_and_strict(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    contrast_kind: Literal["same_ink", "yellow_on_white_body"],
) -> None:
    """Contrast violations flag an issue in default mode and fail with error under ``--strict``."""
    doc = illegible_contrast_doc(contrast_kind)

    res_def, rep_def = _validate_json(
        cli_runner,
        tmp_path,
        doc,
        strict=False,
        filename=f"contrast_{contrast_kind}_default.json",
    )
    res_def.assert_exit((0, 1), f"contrast default {contrast_kind}")
    all_issues = list(rep_def.get("errors", [])) + list(rep_def.get("warnings", []))
    assert len(all_issues) >= 1, (
        f"Expected at least 1 contrast error or warning in default mode, got {rep_def}"
    )

    res_strict, rep_strict = _validate_json(
        cli_runner,
        tmp_path,
        doc,
        strict=True,
        filename=f"contrast_{contrast_kind}_strict.json",
    )
    _assert_strict_validation_failed(
        res_strict,
        rep_strict,
        keywords=("contrast", "legib", "color", "ink", "yellow", "white", "same", "visible"),
        context=f"contrast_strict_{contrast_kind}",
    )


def test_contrast_dark_canvas_same_ink_and_qr_same_fg_bg_strict(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Black-on-black text and same-ink QR (fg == bg) are caught by contrast validation."""
    dark_same_ink = minimal_valid_doc(
        title="Dark Same Ink",
        theme={
            "canvas_bg": "black",
            "accent": "yellow",
            "style": "editorial",
            "border_ink": "white",
        },
        components=[
            {"id": "root", "type": "column", "children": ["dark_txt"], "bg": "black"},
            {
                "id": "dark_txt",
                "type": "text",
                "content": "Invisible black text on black canvas",
                "variant": "body",
                "color": "black",
            },
        ],
    )
    qr_same_ink = copy.deepcopy(qr_showcase_doc())
    qr_same_ink["components"][2]["fg"] = "black"
    qr_same_ink["components"][2]["bg"] = "black"

    for name, doc in (("dark_same_ink", dark_same_ink), ("qr_same_ink", qr_same_ink)):
        res_def, rep_def = _validate_json(
            cli_runner,
            tmp_path,
            doc,
            strict=False,
            filename=f"{name}_def.json",
        )
        res_def.assert_exit((0, 1), f"{name} default")
        assert len(rep_def.get("errors", [])) + len(rep_def.get("warnings", [])) >= 1, (
            f"Expected >=1 contrast error/warning for {name} in default mode, got {rep_def}"
        )

        res_strict, rep_strict = _validate_json(
            cli_runner,
            tmp_path,
            doc,
            strict=True,
            filename=f"{name}_strict.json",
        )
        _assert_strict_validation_failed(
            res_strict,
            rep_strict,
            keywords=("contrast", "legib", "color", "ink", "black", "same", "qr", "fg", "bg"),
            context=f"{name}_strict",
        )


# ---------------------------------------------------------------------------
# Numeric, Finiteness, String & Collection Bounds (F01, F02, F03)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "num_kind",
    ["weights_mismatch", "non_positive_weight", "zero_max_progress", "negative_bar"],
)
def test_reject_invalid_numeric_weights_progress_bars(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    num_kind: Literal[
        "weights_mismatch",
        "non_positive_weight",
        "zero_max_progress",
        "negative_bar",
    ],
) -> None:
    """Invalid container weights, zero progress max_value, negative bars/progress fail."""
    keywords_by_kind: dict[str, tuple[str, ...]] = {
        "weights_mismatch": ("weight", "length", "children", "match", "mismatch"),
        "non_positive_weight": ("weight", "greater", "positive", "0", "range"),
        "zero_max_progress": ("max_value", "greater", "positive", "0", "range", "progress"),
        "negative_bar": ("value", "bar", "greater", "0", "negative", "range"),
    }
    res, report = _validate_json(
        cli_runner,
        tmp_path,
        invalid_numeric_doc(num_kind),
        filename=f"num_{num_kind}.json",
    )
    _assert_validation_failed(
        res,
        report,
        keywords=keywords_by_kind[num_kind],
        context=num_kind,
    )

    if num_kind == "zero_max_progress":
        neg_prog = minimal_valid_doc(
            title="Negative Progress",
            components=[
                {"id": "root", "type": "column", "children": ["p1"]},
                {
                    "id": "p1",
                    "type": "progress_bar",
                    "label": "Negative",
                    "value": -1.0,
                    "max_value": 100.0,
                },
            ],
        )
        res_np, rep_np = _validate_json(cli_runner, tmp_path, neg_prog, filename="neg_prog.json")
        _assert_validation_failed(
            res_np,
            rep_np,
            keywords=("value", "progress", "greater", "0", "negative", "range"),
            context="negative_progress_value",
        )


def test_reject_non_finite_nan_and_infinity_numerics(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Non-finite NaN, Infinity, and -Infinity sparkline values are rejected with exit 1."""
    neg_inf_doc = copy.deepcopy(invalid_numeric_doc("inf_sparkline"))
    neg_inf_doc["components"][1]["values"] = [1.0, float("-inf"), 3.0]

    nonfinite_keywords = (
        "nan",
        "inf",
        "finite",
        "json",
        "number",
        "float",
        "constant",
        "value",
        "sparkline",
        "parse",
    )
    cases = [
        ("nan", invalid_numeric_doc("nan_sparkline")),
        ("pos_inf", invalid_numeric_doc("inf_sparkline")),
        ("neg_inf", neg_inf_doc),
    ]
    for label, doc in cases:
        path = write_doc_json(tmp_path, doc, f"nonfinite_{label}.json")
        res = cli_runner(["validate", path, "--json"]).assert_exit(1, f"non-finite {label}")
        combined = res.stdout + res.stderr
        combined_lower = combined.lower()
        assert "Traceback (most recent call last)" not in combined
        assert "no module named" not in combined_lower, (
            f"Unexpected Python startup/import error for non-finite {label}:\n{combined}"
        )
        stripped = res.stdout.strip()
        if stripped.startswith("{"):
            report = json.loads(stripped)
            _assert_validation_failed(
                res,
                report,
                keywords=nonfinite_keywords,
                context=f"nonfinite_{label}",
            )
        else:
            assert combined.strip(), f"Expected diagnostic output for non-finite {label}"
            assert any(kw in combined_lower for kw in nonfinite_keywords), (
                f"Expected non-finite diagnostic keyword for {label}, got:\n{combined}"
            )


def test_refresh_hint_minutes_exact_boundaries(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Exact refresh_hint_minutes bounds: 1 and 1440 pass; 0, 1441, and 9999 fail."""
    for valid_val in (1, 1440):
        res, report = _validate_json(
            cli_runner,
            tmp_path,
            minimal_valid_doc(refresh_hint_minutes=valid_val),
            filename=f"refresh_ok_{valid_val}.json",
        )
        _assert_validation_passed(res, report, context=f"refresh={valid_val}")

    invalid_docs = [
        ("zero", minimal_valid_doc(refresh_hint_minutes=0)),
        ("1441", minimal_valid_doc(refresh_hint_minutes=1441)),
        ("9999", oversized_bounds_doc("bad_refresh_hint")),
    ]
    for label, doc in invalid_docs:
        res, report = _validate_json(
            cli_runner, tmp_path, doc, filename=f"refresh_bad_{label}.json"
        )
        _assert_validation_failed(
            res,
            report,
            keywords=("refresh", "1", "1440", "greater", "less", "range", "bound"),
            context=f"refresh={label}",
        )


def test_id_slug_length_and_character_boundaries(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """ID slug accepts exact 40 chars and rejects 41 chars, empty string, and invalid chars."""
    slug_40 = "a" * 40
    valid_40_doc = minimal_valid_doc(
        components=[
            {"id": "root", "type": "column", "children": [slug_40]},
            {"id": slug_40, "type": "text", "content": "Exact 40-char ID slug."},
        ]
    )
    res_ok, rep_ok = _validate_json(cli_runner, tmp_path, valid_40_doc, filename="slug_40.json")
    _assert_validation_passed(res_ok, rep_ok, context="slug_40")

    slug_41 = "a" * 41
    invalid_cases = [
        (
            "slug_41",
            minimal_valid_doc(
                components=[
                    {"id": "root", "type": "column", "children": [slug_41]},
                    {"id": slug_41, "type": "text", "content": "Too long ID slug."},
                ]
            ),
        ),
        (
            "slug_empty",
            minimal_valid_doc(
                components=[
                    {"id": "root", "type": "column", "children": [""]},
                    {"id": "", "type": "text", "content": "Empty ID slug."},
                ]
            ),
        ),
        ("slug_bad_chars", oversized_bounds_doc("bad_id_slug")),
    ]
    for label, doc in invalid_cases:
        res, report = _validate_json(cli_runner, tmp_path, doc, filename=f"{label}.json")
        _assert_validation_failed(
            res,
            report,
            keywords=("id", "slug", "pattern", "character", "length", "match", "empty"),
            context=label,
        )


def test_reject_invalid_schema_version_and_invalid_mode(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Unsupported schema_version and hyphenated/unknown mode strings are rejected."""
    cases = [
        (
            "schema_2_0",
            oversized_bounds_doc("invalid_schema_version"),
            ("schema", "version", "1.0"),
        ),
        (
            "hyphen_mode",
            minimal_valid_doc(mode="morning-brief"),
            ("mode", "morning", "enum", "input"),
        ),
        (
            "unknown_mode",
            minimal_valid_doc(mode="unknown_mode"),
            ("mode", "unknown", "enum", "input"),
        ),
    ]
    for label, doc, keywords in cases:
        res, report = _validate_json(cli_runner, tmp_path, doc, filename=f"{label}.json")
        _assert_validation_failed(res, report, keywords=keywords, context=label)


def test_reject_invalid_icon_and_ui_icon_in_weather_hero(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Unknown icon names and UI-only icons placed in ``weather_hero`` fail validation."""
    res_bad, rep_bad = _validate_json(
        cli_runner,
        tmp_path,
        oversized_bounds_doc("invalid_icon"),
        filename="bad_icon.json",
    )
    _assert_validation_failed(
        res_bad,
        rep_bad,
        keywords=("icon", "literal", "nonexistent", "input"),
        context="invalid_icon",
    )

    ui_in_weather = minimal_valid_doc(
        mode="weather",
        components=[
            {"id": "root", "type": "column", "children": ["wx1"]},
            {
                "id": "wx1",
                "type": "weather_hero",
                "temp": "18 C",
                "condition": "Clear",
                "icon": "coffee",
            },
        ],
    )
    res_wx, rep_wx = _validate_json(cli_runner, tmp_path, ui_in_weather, filename="ui_in_wx.json")
    _assert_validation_failed(
        res_wx,
        rep_wx,
        keywords=("icon", "coffee", "literal", "weather", "input"),
        context="ui_icon_in_weather_hero",
    )


def test_reject_string_and_collection_overflow_bounds(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Over-length title, rationale, text.content, qr_code.data, and >10 checklist items fail."""
    over_text = minimal_valid_doc()
    over_text["components"][1]["content"] = "x" * 601

    over_rationale = minimal_valid_doc(rationale="r" * 241)

    over_qr = qr_showcase_doc(data="https://example.com/" + "a" * 240)
    assert len(over_qr["components"][2]["data"]) > 256

    cases = [
        (
            "title_too_long",
            oversized_bounds_doc("title_too_long"),
            ("title", "80", "length", "long", "most", "character"),
        ),
        (
            "checklist_too_many",
            oversized_bounds_doc("checklist_too_many"),
            ("item", "checklist", "10", "length", "long", "most"),
        ),
        (
            "text_601",
            over_text,
            ("content", "text", "600", "length", "long", "most", "character"),
        ),
        (
            "rationale_241",
            over_rationale,
            ("rationale", "240", "length", "long", "most", "character"),
        ),
        (
            "qr_260",
            over_qr,
            ("data", "qr", "256", "length", "long", "most", "character"),
        ),
    ]
    for label, doc, keywords in cases:
        res, report = _validate_json(cli_runner, tmp_path, doc, filename=f"{label}.json")
        _assert_validation_failed(res, report, keywords=keywords, context=label)


def test_reject_container_children_and_grid_column_bounds(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Empty column, column >12 children, row >6 children, and grid columns 0 or 5 fail."""
    col_empty = minimal_valid_doc(components=[{"id": "root", "type": "column", "children": []}])
    col_13_ids = [f"c{i}" for i in range(13)]
    col_13 = minimal_valid_doc(
        components=[
            {"id": "root", "type": "column", "children": col_13_ids},
            *[{"id": cid, "type": "text", "content": f"Item {cid}"} for cid in col_13_ids],
        ]
    )
    row_7_ids = [f"r{i}" for i in range(7)]
    row_7 = minimal_valid_doc(
        components=[
            {"id": "root", "type": "row", "children": row_7_ids},
            *[{"id": rid, "type": "text", "content": f"Col {rid}"} for rid in row_7_ids],
        ]
    )
    grid_0 = minimal_valid_doc(
        components=[
            {"id": "root", "type": "grid", "columns": 0, "children": ["g0"]},
            {"id": "g0", "type": "text", "content": "Cell"},
        ]
    )
    grid_5 = minimal_valid_doc(
        components=[
            {"id": "root", "type": "grid", "columns": 5, "children": ["g0"]},
            {"id": "g0", "type": "text", "content": "Cell"},
        ]
    )

    for label, doc, keywords in (
        ("col_empty", col_empty, ("children", "least", "1", "empty", "short", "min")),
        ("col_13", col_13, ("children", "12", "most", "long", "max")),
        ("row_7", row_7, ("children", "6", "most", "long", "max")),
        ("grid_0", grid_0, ("columns", "1", "greater", "least", "range", "min")),
        ("grid_5", grid_5, ("columns", "4", "less", "most", "range", "max")),
    ):
        res, report = _validate_json(cli_runner, tmp_path, doc, filename=f"{label}.json")
        _assert_validation_failed(res, report, keywords=keywords, context=label)


def test_reject_sparkline_value_count_bounds(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Sparkline rejects <2 values and >48 values."""
    spark_1 = minimal_valid_doc(
        components=[
            {"id": "root", "type": "column", "children": ["sp"]},
            {"id": "sp", "type": "sparkline", "label": "Short", "values": [12.0]},
        ]
    )
    spark_49 = minimal_valid_doc(
        components=[
            {"id": "root", "type": "column", "children": ["sp"]},
            {
                "id": "sp",
                "type": "sparkline",
                "label": "Too Many",
                "values": [float(i) for i in range(49)],
            },
        ]
    )
    for label, doc, keywords in (
        ("spark_1", spark_1, ("values", "2", "least", "short", "min", "sparkline")),
        ("spark_49", spark_49, ("values", "48", "most", "long", "max", "sparkline")),
    ):
        res, report = _validate_json(cli_runner, tmp_path, doc, filename=f"{label}.json")
        _assert_validation_failed(res, report, keywords=keywords, context=label)


def test_reject_invalid_theme_canvas_bg_and_style(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """ThemeSpec rejects non-white/black canvas_bg and unknown style names."""
    bad_bg = minimal_valid_doc()
    bad_bg["theme"] = copy.deepcopy(bad_bg["theme"])
    bad_bg["theme"]["canvas_bg"] = "blue"

    bad_style = minimal_valid_doc()
    bad_style["theme"] = copy.deepcopy(bad_style["theme"])
    bad_style["theme"]["style"] = "brutalist"

    for label, doc, keywords in (
        ("bad_canvas_bg", bad_bg, ("canvas_bg", "blue", "white", "black", "literal")),
        ("bad_style", bad_style, ("style", "brutalist", "editorial", "literal")),
    ):
        res, report = _validate_json(cli_runner, tmp_path, doc, filename=f"{label}.json")
        _assert_validation_failed(res, report, keywords=keywords, context=label)


# ---------------------------------------------------------------------------
# CLI Error Handling Boundaries (F04, F18)
# ---------------------------------------------------------------------------


def test_cli_error_handling_malformed_json_missing_file_invalid_catalog_format(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Malformed JSON exits 1, missing file exits 1 or 2, unknown catalog --format exits 2."""
    broken_path = tmp_path / "broken.json"
    broken_path.write_text("{broken json", encoding="utf-8")
    res_broken = cli_runner(["validate", broken_path, "--json"]).assert_exit(
        1, "malformed JSON should exit 1"
    )
    combined_broken = res_broken.stdout + " " + res_broken.stderr
    broken_lower = combined_broken.lower()
    assert "Traceback (most recent call last)" not in combined_broken
    assert "no module named" not in broken_lower
    assert any(
        kw in broken_lower for kw in ("json", "parse", "syntax", "decode", "invalid", "expecting")
    ), f"Expected JSON parse diagnostic for malformed JSON, got:\n{combined_broken}"

    missing_path = tmp_path / "does_not_exist.json"
    res_missing = cli_runner(["validate", missing_path]).assert_exit(
        (1, 2), "missing file should exit 1 or 2"
    )
    combined_missing = res_missing.stdout + " " + res_missing.stderr
    missing_lower = combined_missing.lower()
    assert "Traceback (most recent call last)" not in combined_missing
    assert "no module named" not in missing_lower
    assert any(
        kw in missing_lower
        for kw in ("not found", "exist", "missing", "no such file", "file", "path")
    ), f"Expected missing-file diagnostic, got:\n{combined_missing}"

    res_bad_fmt = cli_runner(["catalog", "--format", "xml"]).assert_exit(
        2, "unknown --format xml should exit 2"
    )
    combined_fmt = res_bad_fmt.stdout + " " + res_bad_fmt.stderr
    fmt_lower = combined_fmt.lower()
    assert "Traceback (most recent call last)" not in combined_fmt
    assert "no module named" not in fmt_lower
    assert any(
        kw in fmt_lower for kw in ("format", "xml", "invalid", "choice", "option", "usage")
    ), f"Expected invalid --format diagnostic, got:\n{combined_fmt}"
