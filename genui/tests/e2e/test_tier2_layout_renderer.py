"""Tier 2 boundary & edge-case opaque-box E2E tests for Layout & Spectra 6 Renderer (F14-F16).

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
Covers edge cases E04-E09 (contrast auto-snap vs strict, tiny 600x400 compaction,
extreme text/list overflow, degenerate finite charts, tiny QR graceful fallback,
depth-5 containment, 60-node stress, weight extremes, ragged grids, theme styles,
high-res scaling, and invalid CLI inputs).
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    THEME_STYLES,
    CLIResult,
    assert_valid_hw_png,
    assert_valid_render_artifacts,
    verify_qr_in_image,
)
from PIL import Image
from sample_docs import (
    cycle_doc,
    degenerate_charts_doc,
    extreme_overflow_doc,
    grid_layout_doc,
    illegible_contrast_doc,
    kitchen_sink_all_19_components_doc,
    max_depth_doc,
    minimal_valid_doc,
    n_nodes_doc,
    orphan_node_doc,
    qr_showcase_doc,
    weighted_layout_doc,
    write_doc_json,
)

pytestmark = pytest.mark.tier2


def _compile_doc(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    doc: dict[str, Any],
    *,
    name: str,
    display: str | None = None,
    rotation: int | None = None,
    debug_boxes: bool = False,
    strict: bool = False,
) -> tuple[CLIResult, Path]:
    doc_path = write_doc_json(tmp_path, doc, f"{name}.json")
    out_dir = tmp_path / f"out_{name}"
    args: list[str | Path] = ["compile", doc_path, "--out", out_dir]
    if display is not None:
        args.extend(["--display", display])
    if rotation is not None:
        args.extend(["--rotation", str(rotation)])
    if debug_boxes:
        args.append("--debug-boxes")
    if strict:
        args.append("--strict")
    return cli_runner(args), out_dir


def _crop_hw_unique_indices(hw_path: Path, rect: dict[str, int]) -> set[int]:
    x, y, w, h = rect["x"], rect["y"], rect["w"], rect["h"]
    assert w > 0 and h > 0, f"Expected positive rect area, got {rect}"
    with Image.open(hw_path) as img:
        return set(img.crop((x, y, x + w, y + h)).tobytes())


def _rect_contains(parent: dict[str, int], child: dict[str, int]) -> bool:
    return (
        child["x"] >= parent["x"]
        and child["y"] >= parent["y"]
        and child["x"] + child["w"] <= parent["x"] + parent["w"]
        and child["y"] + child["h"] <= parent["y"] + parent["h"]
    )


def _warnings_contain_keywords(warnings: list[dict[str, Any]], keywords: tuple[str, ...]) -> bool:
    for warn in warnings:
        blob = (
            f"{warn.get('node_id', '')} {warn.get('kind', '')} {warn.get('message', '')}"
        ).lower()
        if any(kw in blob for kw in keywords):
            return True
    return False


# ---------------------------------------------------------------------------
# E07: Degenerate Finite Charts
# ---------------------------------------------------------------------------


def test_degenerate_charts_constant_negative_zero_and_clamped_progress(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Flat sparkline, negative sparkline, all-zero bars, and >100% progress render cleanly."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, degenerate_charts_doc(), name="deg_charts")
    res.assert_ok("compile degenerate charts")
    artifacts = assert_valid_render_artifacts(out_dir)
    nodes = artifacts["trace_info"]["nodes_by_id"]
    hw_path = out_dir / "frame_hw.png"

    for chart_id in ("spark_flat", "spark_neg", "bar_zero", "prog_over"):
        assert chart_id in nodes, f"Missing degenerate chart node {chart_id!r}"
        used = _crop_hw_unique_indices(hw_path, nodes[chart_id]["rect"])
        assert len(used) >= 2, f"Degenerate chart {chart_id!r} rendered blank: indices={used}"


# ---------------------------------------------------------------------------
# E05 / E06: Extreme Overflow Compaction & Truncation on 7.3" and 4.0"
# ---------------------------------------------------------------------------


def test_extreme_overflow_compacts_and_truncates_safely_on_7_3(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Max-length prose, unbroken token, and full lists compact/truncate cleanly on 800x480."""
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        extreme_overflow_doc(),
        name="overflow_73",
        display="inky-7.3",
    )
    res.assert_ok("compile extreme overflow on inky-7.3")
    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
    )
    nodes = artifacts["trace_info"]["nodes_by_id"]
    assert _rect_contains(nodes["col_left"]["rect"], nodes["txt_unbroken"]["rect"])
    trace = artifacts["trace"]
    assert trace["truncated_count"] >= 1 or len(trace["warnings"]) >= 1, (
        "Expected truncation or overflow warning on dense extreme_overflow_doc()"
    )


def test_extreme_overflow_on_compact_inky_4_0_zero_overlap(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Extreme overflow doc on compact 600x400 inky-4.0 keeps zero overlap and valid bounds."""
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        extreme_overflow_doc(),
        name="overflow_40",
        display="inky-4.0",
    )
    res.assert_ok("compile extreme overflow on inky-4.0")
    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-4.0",
        expected_size=(600, 400),
    )
    trace = artifacts["trace"]
    assert trace["truncated_count"] >= 1 or len(trace["warnings"]) >= 1, (
        "Expected truncation or overflow warning on compact 600x400 canvas"
    )


# ---------------------------------------------------------------------------
# E08: QR Edge Cases (Tiny Fallback, Near-Max Payload, Inverted & Chromatic)
# ---------------------------------------------------------------------------


def test_tiny_qr_code_on_inky_4_0_triggers_graceful_qr_too_small(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Long QR inside a tiny 600x400 grid cell warns gracefully without crashing or overflowing."""
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        qr_showcase_doc(tiny=True),
        name="qr_tiny_40",
        display="inky-4.0",
    )
    res.assert_ok("compile tiny QR on inky-4.0")
    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-4.0",
        expected_size=(600, 400),
    )
    nodes = artifacts["trace_info"]["nodes_by_id"]
    assert "cell_0" in nodes and "tight_grid" in nodes
    assert _rect_contains(nodes["tight_grid"]["rect"], nodes["cell_0"]["rect"])
    warnings = artifacts["trace"]["warnings"]
    assert _warnings_contain_keywords(warnings, ("cell_0", "qr", "small", "overflow")), (
        f"Expected qr_too_small / cell_0 warning in trace warnings, got: {warnings}"
    )


def test_qr_code_near_max_250_char_payload_renders_and_decodes(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Near-maximum ~246-char QR payload renders crisp ISO 18004 modules and decodes cleanly."""
    payload = "https://example.com/walle?" + "k=v&" * 55
    assert 240 <= len(payload) <= 256
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        qr_showcase_doc(data=payload, label="Long Payload", tiny=False),
        name="qr_246",
        display="inky-7.3",
    )
    res.assert_ok("compile 246-char QR")
    artifacts = assert_valid_render_artifacts(out_dir)
    qr_rect = artifacts["trace_info"]["nodes_by_id"]["qr_main"]["rect"]
    info = verify_qr_in_image(
        out_dir / "frame_hw.png",
        rect=qr_rect,
        expected_data=payload,
        min_module_px=2,
        quiet_modules=2,
    )
    assert info["module_px"] >= 2
    assert info["version"] >= 6


def test_qr_code_inverted_and_chromatic_ink_pairs_decode(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Both white-on-black dark QR and blue-on-white chromatic QR render crisply and decode."""
    payload = "https://example.com/wall-e/spectra6"

    dark_qr = copy.deepcopy(qr_showcase_doc(data=payload, label="Inverted QR", tiny=False))
    dark_qr["theme"] = {
        "canvas_bg": "black",
        "accent": "yellow",
        "style": "poster",
        "border_ink": "white",
    }
    dark_qr["components"][0]["bg"] = "black"
    dark_qr["components"][1]["accent"] = "yellow"
    dark_qr["components"][2]["fg"] = "white"
    dark_qr["components"][2]["bg"] = "black"

    blue_qr = copy.deepcopy(qr_showcase_doc(data=payload, label="Blue Ink QR", tiny=False))
    blue_qr["components"][2]["fg"] = "blue"
    blue_qr["components"][2]["bg"] = "white"

    for name, doc in (("qr_inverted", dark_qr), ("qr_blue", blue_qr)):
        res, out_dir = _compile_doc(cli_runner, tmp_path, doc, name=name)
        res.assert_ok(f"compile {name}")
        artifacts = assert_valid_render_artifacts(out_dir)
        qr_rect = artifacts["trace_info"]["nodes_by_id"]["qr_main"]["rect"]
        for img_name in ("frame_hw.png", "frame_preview.png"):
            info = verify_qr_in_image(
                out_dir / img_name,
                rect=qr_rect,
                expected_data=payload,
                min_module_px=2,
                quiet_modules=2,
            )
            assert info["module_px"] >= 2
            if info["decoded_all"] is not None:
                assert info["decoded"] == payload


# ---------------------------------------------------------------------------
# E04: Contrast Enforcement (Strict Reject vs Default Reject-or-AutoSnap)
# ---------------------------------------------------------------------------


def test_yellow_on_white_body_contrast_strict_vs_default_compile(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Yellow body text on white fails ``--strict`` and either fails or auto-snaps cleanly."""
    doc = illegible_contrast_doc("yellow_on_white_body")

    res_strict, out_strict = _compile_doc(
        cli_runner,
        tmp_path,
        doc,
        name="yellow_strict",
        strict=True,
    )
    res_strict.assert_exit(1, "yellow-on-white --strict should exit 1")
    strict_combined = res_strict.stdout + " " + res_strict.stderr
    strict_text = strict_combined.lower()
    assert "Traceback (most recent call last)" not in strict_combined
    assert "no module named" not in strict_text
    assert any(
        kw in strict_text for kw in ("contrast", "legib", "color", "yellow", "ink", "white")
    ), f"Expected contrast diagnostic in strict compile output, got:\n{strict_combined}"
    assert not (out_strict / "frame_hw.png").exists()

    res_def, out_def = _compile_doc(
        cli_runner,
        tmp_path,
        doc,
        name="yellow_default",
        strict=False,
    )
    res_def.assert_exit((0, 1), "yellow-on-white default compile")
    if res_def.returncode == 0:
        artifacts = assert_valid_render_artifacts(out_def)
        assert_valid_hw_png(out_def / "frame_hw.png", (800, 480), min_colors=2)
        assert _warnings_contain_keywords(
            artifacts["trace"]["warnings"],
            ("contrast", "color", "yellow", "legib", "snap", "ink"),
        ), (
            f"Expected contrast warning on auto-snapped compile, got "
            f"{artifacts['trace']['warnings']}"
        )
    else:
        assert "no module named" not in (res_def.stdout + " " + res_def.stderr).lower()
        assert not (out_def / "frame_hw.png").exists()


def test_same_ink_white_on_white_contrast_strict_vs_default_compile(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """White-on-white text fails ``--strict`` and never produces a blank default frame."""
    doc = illegible_contrast_doc("same_ink")

    res_strict, out_strict = _compile_doc(
        cli_runner,
        tmp_path,
        doc,
        name="same_ink_strict",
        strict=True,
    )
    res_strict.assert_exit(1, "same_ink --strict should exit 1")
    strict_combined = res_strict.stdout + " " + res_strict.stderr
    strict_text = strict_combined.lower()
    assert "Traceback (most recent call last)" not in strict_combined
    assert "no module named" not in strict_text
    assert any(
        kw in strict_text
        for kw in ("contrast", "legib", "color", "white", "same", "ink", "visible", "strict")
    ), f"Expected contrast diagnostic in strict compile output, got:\n{strict_combined}"
    assert not (out_strict / "frame_hw.png").exists()

    res_def, out_def = _compile_doc(
        cli_runner,
        tmp_path,
        doc,
        name="same_ink_default",
        strict=False,
    )
    res_def.assert_exit((0, 1), "same_ink default compile")
    if res_def.returncode == 0:
        artifacts = assert_valid_render_artifacts(out_def)
        assert_valid_hw_png(out_def / "frame_hw.png", (800, 480), min_colors=2)
        assert _warnings_contain_keywords(
            artifacts["trace"]["warnings"],
            ("contrast", "color", "white", "same", "legib", "snap", "ink"),
        ), (
            f"Expected contrast warning on auto-snapped compile, got "
            f"{artifacts['trace']['warnings']}"
        )
    else:
        assert "no module named" not in (res_def.stdout + " " + res_def.stderr).lower()
        assert not (out_def / "frame_hw.png").exists()


# ---------------------------------------------------------------------------
# Structural Layout Stress: 60 Nodes, Depth-5 Chain, Weights, Ragged Grids
# ---------------------------------------------------------------------------


def test_max_nodes_60_layout_stress_renders_without_overlap(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Maximum 60-component tree lays out and renders cleanly without overlap."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, n_nodes_doc(60), name="nodes_60")
    res.assert_ok("compile 60-node stress doc")
    artifacts = assert_valid_render_artifacts(out_dir)
    assert 1 <= artifacts["trace"]["node_count"] <= 60


def test_deep_nested_containers_depth_5_strict_containment(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Depth-5 nested container chain maintains strict parent-child containment to leaf_text."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, max_depth_doc(5), name="depth_5")
    res.assert_ok("compile depth-5 doc")
    artifacts = assert_valid_render_artifacts(out_dir)
    nodes = artifacts["trace_info"]["nodes_by_id"]

    chain = ["lvl_0", "lvl_1", "lvl_2", "lvl_3", "lvl_4", "leaf_text"]
    for nid in chain:
        assert nid in nodes, f"Expected node {nid!r} in depth-5 layout trace"
    for parent_id, child_id in zip(chain, chain[1:], strict=False):
        assert _rect_contains(nodes[parent_id]["rect"], nodes[child_id]["rect"]), (
            f"{child_id} {nodes[child_id]['rect']} escapes {parent_id} {nodes[parent_id]['rect']}"
        )
    leaf_rect = nodes["leaf_text"]["rect"]
    assert leaf_rect["w"] > 0 and leaf_rect["h"] > 0


def test_extreme_row_and_column_weight_ratios(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Extreme 1:5 row weights and 1:4 column weights allocate strongly skewed dimensions."""
    res_row, out_row = _compile_doc(
        cli_runner,
        tmp_path,
        weighted_layout_doc([1.0, 5.0]),
        name="weight_row_1_5",
    )
    res_row.assert_ok("compile 1:5 row weights")
    art_row = assert_valid_render_artifacts(out_row)
    rn = art_row["trace_info"]["nodes_by_id"]
    assert rn["wcard_1"]["rect"]["w"] > 3.5 * rn["wcard_0"]["rect"]["w"]

    col_weight_doc = minimal_valid_doc(
        title="Weighted Column 1:4",
        components=[
            {
                "id": "root",
                "type": "column",
                "children": ["top_card", "bot_card"],
                "weights": [1.0, 4.0],
                "gap": 8,
                "padding": 10,
            },
            {
                "id": "top_card",
                "type": "card",
                "title": "Top Slot",
                "padding": 6,
                "children": ["top_txt"],
            },
            {"id": "top_txt", "type": "text", "content": "Weight 1", "variant": "body"},
            {
                "id": "bot_card",
                "type": "card",
                "title": "Bottom Slot",
                "padding": 6,
                "children": ["bot_txt"],
            },
            {"id": "bot_txt", "type": "text", "content": "Weight 4", "variant": "body"},
        ],
    )
    res_col, out_col = _compile_doc(
        cli_runner,
        tmp_path,
        col_weight_doc,
        name="weight_col_1_4",
    )
    res_col.assert_ok("compile 1:4 column weights")
    art_col = assert_valid_render_artifacts(out_col)
    cn = art_col["trace_info"]["nodes_by_id"]
    assert cn["bot_card"]["rect"]["h"] > 2.5 * cn["top_card"]["rect"]["h"]


def test_ragged_grid_partial_row_and_single_column_grid(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Partial bottom grid row (3 cols x 5 items) and 1-column grid (1x4) lay out cleanly."""
    res_rag, out_rag = _compile_doc(
        cli_runner,
        tmp_path,
        grid_layout_doc(columns=3, item_count=5),
        name="grid_ragged_3x5",
    )
    res_rag.assert_ok("compile 3x5 ragged grid")
    art_rag = assert_valid_render_artifacts(out_rag)
    rn = art_rag["trace_info"]["nodes_by_id"]
    rag_rects = [rn[f"gitem_{i}"]["rect"] for i in range(5)]
    for rect in rag_rects:
        assert rect["w"] > 0 and rect["h"] > 0
    # Items 0,1,2 on row 0; items 3,4 on row 1 below row 0
    assert max(r["y"] for r in rag_rects[:3]) - min(r["y"] for r in rag_rects[:3]) <= 2
    assert abs(rag_rects[3]["y"] - rag_rects[4]["y"]) <= 2
    assert min(rag_rects[3]["y"], rag_rects[4]["y"]) >= max(r["y"] + r["h"] for r in rag_rects[:3])

    res_one, out_one = _compile_doc(
        cli_runner,
        tmp_path,
        grid_layout_doc(columns=1, item_count=4),
        name="grid_single_1x4",
    )
    res_one.assert_ok("compile 1x4 grid")
    art_one = assert_valid_render_artifacts(out_one)
    on = art_one["trace_info"]["nodes_by_id"]
    one_rects = [on[f"gitem_{i}"]["rect"] for i in range(4)]
    for prev_r, next_r in zip(one_rects, one_rects[1:], strict=False):
        assert prev_r["w"] > 0 and prev_r["h"] > 0
        assert next_r["y"] >= prev_r["y"] + prev_r["h"]
        assert abs(next_r["x"] - prev_r["x"]) <= 2


# ---------------------------------------------------------------------------
# Theme Styles, High-Res Scaling, Orphan Compile & Invalid CLI Flags
# ---------------------------------------------------------------------------


def test_all_three_theme_styles_render_valid_artifacts(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """All three ThemeSpec styles (editorial, swiss_grid, poster) compile cleanly."""
    base_doc = kitchen_sink_all_19_components_doc()
    for style in THEME_STYLES:
        doc = copy.deepcopy(base_doc)
        doc["theme"]["style"] = style
        res, out_dir = _compile_doc(cli_runner, tmp_path, doc, name=f"style_{style}")
        res.assert_ok(f"compile style={style}")
        assert_valid_render_artifacts(out_dir)


def test_high_res_13_3_scales_layout_and_fonts_above_4_0(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Inky 13.3 (1600x1200) scales component area (>3x) and font sizes above Inky 4.0."""
    doc = minimal_valid_doc()
    res_4, out_4 = _compile_doc(cli_runner, tmp_path, doc, name="scale_4_0", display="inky-4.0")
    res_13, out_13 = _compile_doc(
        cli_runner,
        tmp_path,
        doc,
        name="scale_13_3",
        display="inky-13.3",
    )
    res_4.assert_ok("compile scale 4.0")
    res_13.assert_ok("compile scale 13.3")

    art_4 = assert_valid_render_artifacts(
        out_4,
        expected_profile="inky-4.0",
        expected_size=(600, 400),
    )
    art_13 = assert_valid_render_artifacts(
        out_13,
        expected_profile="inky-13.3",
        expected_size=(1600, 1200),
    )

    g4 = art_4["trace_info"]["nodes_by_id"]["greeting"]
    g13 = art_13["trace_info"]["nodes_by_id"]["greeting"]
    area_4 = g4["rect"]["w"] * g4["rect"]["h"]
    area_13 = g13["rect"]["w"] * g13["rect"]["h"]
    assert area_13 > 3 * area_4, f"Expected 13.3 area ({area_13}) > 3x 4.0 area ({area_4})"

    fs_4 = g4.get("font_size")
    fs_13 = g13.get("font_size")
    if isinstance(fs_4, int) and isinstance(fs_13, int):
        assert fs_13 > fs_4, f"Expected scaled font_size on 13.3 ({fs_13}) > 4.0 ({fs_4})"


def test_orphan_node_doc_strict_rejected_and_default_safe(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Orphan node document fails ``compile --strict`` and handles default compile cleanly."""
    doc = orphan_node_doc()
    res_strict, out_strict = _compile_doc(
        cli_runner,
        tmp_path,
        doc,
        name="orphan_strict",
        strict=True,
    )
    res_strict.assert_exit(1, "orphan compile --strict should exit 1")
    strict_combined = res_strict.stdout + " " + res_strict.stderr
    strict_text = strict_combined.lower()
    assert "Traceback (most recent call last)" not in strict_combined
    assert "no module named" not in strict_text
    assert any(kw in strict_text for kw in ("orphan", "unreach", "unused", "orphan_1", "strict")), (
        f"Expected orphan diagnostic in strict compile output, got:\n{strict_combined}"
    )
    assert not (out_strict / "frame_hw.png").exists()

    res_def, out_def = _compile_doc(
        cli_runner,
        tmp_path,
        doc,
        name="orphan_default",
        strict=False,
    )
    res_def.assert_exit((0, 1), "orphan compile default")
    if res_def.returncode == 0:
        artifacts = assert_valid_render_artifacts(out_def)
        nodes = artifacts["trace_info"]["nodes_by_id"]
        assert "root" in nodes and "visible" in nodes
        assert nodes["visible"]["rect"]["w"] > 0 and nodes["visible"]["rect"]["h"] > 0
    else:
        assert "no module named" not in (res_def.stdout + " " + res_def.stderr).lower()


def test_compile_invalid_flags_and_bad_inputs_exit_codes(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Invalid CLI flags exit 2; malformed JSON/cycles exit 1; missing file exits 1 or 2."""
    valid_path = write_doc_json(tmp_path, minimal_valid_doc(), "valid_for_flags.json")

    out_bad_disp = tmp_path / "out_bad_disp"
    res_disp = cli_runner(
        ["compile", valid_path, "--display", "inky-99.9", "--out", out_bad_disp]
    ).assert_exit(2, "unknown --display profile should exit 2")
    disp_combined = res_disp.stdout + " " + res_disp.stderr
    disp_lower = disp_combined.lower()
    assert "Traceback (most recent call last)" not in disp_combined
    assert "no module named" not in disp_lower
    assert any(
        kw in disp_lower
        for kw in ("display", "profile", "inky-99.9", "invalid", "choice", "unknown", "usage")
    ), f"Expected invalid --display diagnostic, got:\n{disp_combined}"
    assert not (out_bad_disp / "frame_hw.png").exists()

    out_bad_rot = tmp_path / "out_bad_rot"
    res_rot = cli_runner(
        ["compile", valid_path, "--rotation", "90", "--out", out_bad_rot]
    ).assert_exit(2, "invalid --rotation 90 should exit 2")
    rot_combined = res_rot.stdout + " " + res_rot.stderr
    rot_lower = rot_combined.lower()
    assert "Traceback (most recent call last)" not in rot_combined
    assert "no module named" not in rot_lower
    assert any(
        kw in rot_lower for kw in ("rotation", "90", "invalid", "choice", "0", "180", "usage")
    ), f"Expected invalid --rotation diagnostic, got:\n{rot_combined}"
    assert not (out_bad_rot / "frame_hw.png").exists()

    out_missing = tmp_path / "out_missing"
    res_missing = cli_runner(
        ["compile", tmp_path / "nonexistent_surface.json", "--out", out_missing]
    ).assert_exit((1, 2), "missing compile input should exit 1 or 2")
    missing_combined = res_missing.stdout + " " + res_missing.stderr
    missing_lower = missing_combined.lower()
    assert "Traceback (most recent call last)" not in missing_combined
    assert "no module named" not in missing_lower
    assert any(
        kw in missing_lower
        for kw in ("not found", "exist", "missing", "no such file", "file", "path")
    ), f"Expected missing-file diagnostic, got:\n{missing_combined}"
    assert not (out_missing / "frame_hw.png").exists()

    broken_path = tmp_path / "broken_compile.json"
    broken_path.write_text("{broken json", encoding="utf-8")
    out_broken = tmp_path / "out_broken"
    res_broken = cli_runner(["compile", broken_path, "--out", out_broken]).assert_exit(
        1, "malformed JSON compile should exit 1"
    )
    broken_combined = res_broken.stdout + " " + res_broken.stderr
    broken_lower = broken_combined.lower()
    assert "Traceback (most recent call last)" not in broken_combined
    assert "no module named" not in broken_lower
    assert any(
        kw in broken_lower for kw in ("json", "parse", "syntax", "decode", "invalid", "expecting")
    ), f"Expected malformed JSON diagnostic, got:\n{broken_combined}"
    assert not (out_broken / "frame_hw.png").exists()

    cycle_path = write_doc_json(tmp_path, cycle_doc("two_node"), "cycle_compile.json")
    out_cycle = tmp_path / "out_cycle"
    res_cycle = cli_runner(["compile", cycle_path, "--out", out_cycle]).assert_exit(
        1, "cyclic AST compile should exit 1"
    )
    cycle_combined = res_cycle.stdout + " " + res_cycle.stderr
    cycle_lower = cycle_combined.lower()
    assert "Traceback (most recent call last)" not in cycle_combined
    assert "no module named" not in cycle_lower
    assert any(
        kw in cycle_lower for kw in ("cycle", "loop", "circular", "acyclic", "recursive", "valid")
    ), f"Expected cycle validation diagnostic, got:\n{cycle_combined}"
    assert not (out_cycle / "frame_hw.png").exists()
