"""Tier 1 opaque-box E2E tests for Layout Solver & Crisp Spectra 6 Rasterizer (F14-F16).

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
Exercises only the public ``python -m genui compile`` CLI and inspects the
generated disk artifacts (``ui_document.json``, ``layout_trace.json``,
``frame_hw.png``, ``frame_preview.png``, ``frame_debug.png``) using Pillow 13
warning-free APIs.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ALL_COMPONENT_TYPES,
    DISPLAY_PROFILES,
    PREVIEW_PALETTE,
    UI_ICONS,
    WEATHER_ICONS,
    CLIResult,
    assert_images_180_rotated,
    assert_valid_hw_png,
    assert_valid_preview_png,
    assert_valid_render_artifacts,
    sha256_file,
    verify_qr_in_image,
)
from PIL import Image
from sample_docs import (
    dark_theme_doc,
    grid_layout_doc,
    kitchen_sink_all_19_components_doc,
    minimal_valid_doc,
    qr_showcase_doc,
    ui_icons_showcase_doc,
    weather_icons_showcase_doc,
    weighted_layout_doc,
    write_doc_json,
)

pytestmark = pytest.mark.tier1

_INDEX_TO_INK_NAME = ("black", "white", "yellow", "red", "blue", "green")


def _compile_doc(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    doc: dict[str, Any],
    *,
    name: str = "doc",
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
        crop = img.crop((x, y, x + w, y + h))
        return set(crop.tobytes())


# ---------------------------------------------------------------------------
# Core Compilation, 19-Component Kitchen Sink & 4 Display Profiles (F14-F16)
# ---------------------------------------------------------------------------


def test_compile_minimal_valid_doc_default_profile(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Default compile produces valid 800x480 artifacts and omits debug PNG unless requested."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, minimal_valid_doc(), name="minimal")
    res.assert_ok("compile minimal doc")

    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=False,
    )
    assert not (out_dir / "frame_debug.png").exists(), (
        "frame_debug.png should not be emitted without --debug-boxes"
    )
    nodes_by_id = artifacts["trace_info"]["nodes_by_id"]
    for nid in ("root", "greeting"):
        assert nid in nodes_by_id
        rect = nodes_by_id[nid]["rect"]
        assert rect["w"] > 0 and rect["h"] > 0


def test_compile_kitchen_sink_all_19_components(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """All 19 catalog primitives compile cleanly with zero overlap and rich Spectra 6 ink usage."""
    doc = kitchen_sink_all_19_components_doc()
    res, out_dir = _compile_doc(cli_runner, tmp_path, doc, name="kitchen")
    res.assert_ok("compile kitchen sink")

    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=False,
    )
    nodes_by_id = artifacts["trace_info"]["nodes_by_id"]
    assert len(nodes_by_id) == len(doc["components"]) == 20
    rendered_types = {node["type"] for node in nodes_by_id.values()}
    assert rendered_types == ALL_COMPONENT_TYPES
    for nid, node in nodes_by_id.items():
        rect = node["rect"]
        assert rect["w"] > 0 and rect["h"] > 0, f"Kitchen-sink node {nid!r} collapsed: {rect}"
    assert len(artifacts["hw"]["used_indices"]) >= 4, (
        f"Expected >=4 Spectra 6 inks in kitchen sink, got {artifacts['hw']['used_indices']}"
    )


@pytest.mark.parametrize("profile,expected_size", list(DISPLAY_PROFILES.items()))
def test_compile_all_four_display_profiles(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    profile: str,
    expected_size: tuple[int, int],
) -> None:
    """Kitchen-sink layout adapts cleanly across all 4 Inky Impression display profiles."""
    doc = kitchen_sink_all_19_components_doc()
    safe_name = profile.replace(".", "_")
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        doc,
        name=f"profile_{safe_name}",
        display=profile,
    )
    res.assert_ok(f"compile on {profile}")
    assert_valid_render_artifacts(
        out_dir,
        expected_profile=profile,
        expected_size=expected_size,
        expect_debug=False,
    )


def test_compile_display_auto_off_pi_resolves_to_800x480(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """``--display auto`` off-Pi safely falls back to the 800x480 Inky 7.3 canvas."""
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        minimal_valid_doc(),
        name="auto_profile",
        display="auto",
    )
    res.assert_ok("compile --display auto")
    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile=None,
        expected_size=(800, 480),
        expect_debug=False,
    )
    assert artifacts["trace"]["profile"] in ("inky-7.3", "auto")


# ---------------------------------------------------------------------------
# Spectra 6 Palette & Calibrated Daylight Preview Invariants (F15)
# ---------------------------------------------------------------------------


def test_hw_png_preserves_6color_palette_for_monochrome_doc(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Monochrome 2-ink doc still emits exact 6-color P-mode palette for inky_e673 Dither.NONE."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, minimal_valid_doc(), name="mono_palette")
    res.assert_ok("compile monochrome doc")
    hw_info = assert_valid_hw_png(out_dir / "frame_hw.png", (800, 480), min_colors=2)
    assert set(hw_info["used_indices"]).issubset({0, 1, 2, 3, 4, 5})


def test_preview_png_calibrated_daylight_palette_matches_hw_inks(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Every HW ink index in ``frame_hw.png`` maps 1-to-1 to calibrated ``PREVIEW_PALETTE`` RGB."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, dark_theme_doc(), name="calibrated_preview")
    res.assert_ok("compile dark theme for palette mapping")

    hw_info = assert_valid_hw_png(out_dir / "frame_hw.png", (800, 480), min_colors=5)
    preview_info = assert_valid_preview_png(
        out_dir / "frame_preview.png",
        (800, 480),
        min_colors=5,
        tolerance=0,
    )
    expected_preview_rgbs = {
        PREVIEW_PALETTE[_INDEX_TO_INK_NAME[idx]] for idx in hw_info["used_indices"]
    }
    assert set(preview_info["unique_colors"]) == expected_preview_rgbs


# ---------------------------------------------------------------------------
# Layout Solver Geometry: Weighted Rows & Uniform Grids (F14)
# ---------------------------------------------------------------------------


def test_weighted_row_layout_allocates_proportional_widths(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Weighted row [1.0, 2.0, 1.0] orders cards left-to-right with ~2x center width."""
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        weighted_layout_doc([1.0, 2.0, 1.0]),
        name="weighted_row",
    )
    res.assert_ok("compile weighted row")
    artifacts = assert_valid_render_artifacts(out_dir)
    nodes = artifacts["trace_info"]["nodes_by_id"]

    r0 = nodes["wcard_0"]["rect"]
    r1 = nodes["wcard_1"]["rect"]
    r2 = nodes["wcard_2"]["rect"]

    assert r0["x"] + r0["w"] <= r1["x"]
    assert r1["x"] + r1["w"] <= r2["x"]
    assert abs(r0["w"] - r2["w"]) <= 2, f"Outer equal-weight cards differ: {r0} vs {r2}"
    ratio = r1["w"] / r0["w"]
    assert 1.7 <= ratio <= 2.3, f"Expected center/outer width ratio near 2.0, got {ratio:.3f}"


def test_grid_layout_uniform_columns_and_equal_row_heights(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """3-column 6-item equal_height grid produces aligned rows, uniform widths, equal heights."""
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        grid_layout_doc(columns=3, item_count=6),
        name="grid_3x2",
    )
    res.assert_ok("compile 3x2 grid")
    artifacts = assert_valid_render_artifacts(out_dir)
    nodes = artifacts["trace_info"]["nodes_by_id"]
    rects = [nodes[f"gitem_{i}"]["rect"] for i in range(6)]

    row0 = rects[:3]
    row1 = rects[3:]
    # Row y alignment
    assert max(r["y"] for r in row0) - min(r["y"] for r in row0) <= 2
    assert max(r["y"] for r in row1) - min(r["y"] for r in row1) <= 2
    # Row 1 sits strictly below Row 0
    assert min(r["y"] for r in row1) >= max(r["y"] + r["h"] for r in row0)
    # Column widths uniform within 2px
    widths = [r["w"] for r in rects]
    assert max(widths) - min(widths) <= 2, f"Non-uniform grid widths: {widths}"
    # Row heights equal within 2px
    heights = [r["h"] for r in rects]
    assert max(heights) - min(heights) <= 2, f"Non-uniform grid equal_height values: {heights}"


# ---------------------------------------------------------------------------
# Procedural Vector Icons (26 Total), Crisp ISO 18004 QR & Bayer Stipple (F15)
# ---------------------------------------------------------------------------


def test_all_11_weather_icons_render_visible_geometry(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """All 11 procedural WeatherIconName primitives render visible multi-ink geometry."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, weather_icons_showcase_doc(), name="wx_icons")
    res.assert_ok("compile weather icons showcase")
    artifacts = assert_valid_render_artifacts(out_dir)
    nodes = artifacts["trace_info"]["nodes_by_id"]
    hw_path = out_dir / "frame_hw.png"

    for idx, icon in enumerate(WEATHER_ICONS):
        nid = f"wx_{idx}_{icon}"[:40]
        assert nid in nodes, f"Weather icon node {nid!r} missing from trace"
        used = _crop_hw_unique_indices(hw_path, nodes[nid]["rect"])
        assert len(used) >= 2, f"Weather icon {icon!r} ({nid}) appears blank: indices={used}"


def test_all_15_ui_icons_render_visible_geometry(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """All 15 procedural UI IconName primitives render visible multi-ink geometry."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, ui_icons_showcase_doc(), name="ui_icons")
    res.assert_ok("compile UI icons showcase")
    artifacts = assert_valid_render_artifacts(out_dir)
    nodes = artifacts["trace_info"]["nodes_by_id"]
    hw_path = out_dir / "frame_hw.png"

    for name in UI_ICONS:
        nid = f"ui_{name}"
        assert nid in nodes, f"UI icon node {nid!r} missing from trace"
        used = _crop_hw_unique_indices(hw_path, nodes[nid]["rect"])
        assert len(used) >= 2, f"UI icon {name!r} ({nid}) appears blank: indices={used}"


def test_qr_code_renders_crisp_iso18004_and_decodes_payload(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """QR code renders crisp integer modules with quiet zone (>=2 modules) and decodes payload."""
    payload = "https://example.com/wall-e"
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        qr_showcase_doc(data=payload, tiny=False),
        name="qr_crisp",
    )
    res.assert_ok("compile QR showcase")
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
        assert info["version"] >= 1
        if info["decoded_all"] is not None:
            assert info["decoded"] == payload


def test_dark_theme_and_muted_bayer_stipple_render_crisp(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Dark canvas uses dominant black ink, >=5 inks, and crisp 2-ink Bayer stipple for muted."""
    res, out_dir = _compile_doc(cli_runner, tmp_path, dark_theme_doc(), name="dark_stipple")
    res.assert_ok("compile dark theme stipple")
    artifacts = assert_valid_render_artifacts(out_dir)

    assert len(artifacts["hw"]["used_indices"]) >= 5
    hw_path = out_dir / "frame_hw.png"
    with Image.open(hw_path) as hw_img:
        counts = Counter(hw_img.tobytes())
        dominant_idx, _ = counts.most_common(1)[0]
        assert dominant_idx == 0, f"Expected BLACK (0) dominant on dark canvas, got {dominant_idx}"

        card_rect = artifacts["trace_info"]["nodes_by_id"]["card_right"]["rect"]
        border_inset = 4
        assert card_rect["w"] > 2 * border_inset and card_rect["h"] > 2 * border_inset, (
            f"card_right rect too small to verify interior stipple: {card_rect}"
        )
        interior = hw_img.crop(
            (
                card_rect["x"] + border_inset,
                card_rect["y"] + border_inset,
                card_rect["x"] + card_rect["w"] - border_inset,
                card_rect["y"] + card_rect["h"] - border_inset,
            )
        )
        iw, ih = interior.size
        pixels = interior.tobytes()

        mixed_2x2 = 0
        for y in range(0, ih - 1, 2):
            row0 = y * iw
            row1 = (y + 1) * iw
            for x in range(0, iw - 1, 2):
                block = (
                    pixels[row0 + x],
                    pixels[row0 + x + 1],
                    pixels[row1 + x],
                    pixels[row1 + x + 1],
                )
                if 0 in block and 1 in block:
                    mixed_2x2 += 1

        transitions_01 = 0
        for y in range(ih):
            row = y * iw
            for x in range(iw - 1):
                a = pixels[row + x]
                b = pixels[row + x + 1]
                if (a == 0 and b == 1) or (a == 1 and b == 0):
                    transitions_01 += 1
        for y in range(ih - 1):
            row0 = y * iw
            row1 = (y + 1) * iw
            for x in range(iw):
                a = pixels[row0 + x]
                b = pixels[row1 + x]
                if (a == 0 and b == 1) or (a == 1 and b == 0):
                    transitions_01 += 1

        assert mixed_2x2 >= 200 and transitions_01 >= 500, (
            f"Expected interior 2x2 Bayer halftone stipple on muted card_right, "
            f"got mixed_2x2={mixed_2x2}, transitions_01={transitions_01} "
            f"(interior size {iw}x{ih})"
        )


# ---------------------------------------------------------------------------
# Rotation, Debug Overlay, LayoutTrace Roundtrip & Determinism (F14-F16)
# ---------------------------------------------------------------------------


def test_rotation_180_rotates_hw_and_preview_pixel_exact(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """``--rotation 180`` produces exact 180-degree pixel rotations of both HW and preview PNGs."""
    doc = kitchen_sink_all_19_components_doc()
    res_0, out_0 = _compile_doc(cli_runner, tmp_path, doc, name="rot_0", rotation=0)
    res_180, out_180 = _compile_doc(cli_runner, tmp_path, doc, name="rot_180", rotation=180)
    res_0.assert_ok("compile --rotation 0")
    res_180.assert_ok("compile --rotation 180")

    assert_valid_render_artifacts(out_0, expected_size=(800, 480))
    assert_valid_render_artifacts(out_180, expected_size=(800, 480))

    assert_images_180_rotated(out_0 / "frame_hw.png", out_180 / "frame_hw.png")
    assert_images_180_rotated(out_0 / "frame_preview.png", out_180 / "frame_preview.png")


def test_debug_boxes_flag_emits_wireframe_overlay(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """``--debug-boxes`` writes ``frame_debug.png`` with visible wireframe diff over preview."""
    res, out_dir = _compile_doc(
        cli_runner,
        tmp_path,
        kitchen_sink_all_19_components_doc(),
        name="debug_overlay",
        debug_boxes=True,
    )
    res.assert_ok("compile --debug-boxes")
    artifacts = assert_valid_render_artifacts(out_dir, expect_debug=True)
    assert artifacts["debug"] is not None
    assert artifacts["debug"]["changed_pixels"] >= 20


def test_layout_trace_metrics_and_document_roundtrip(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """``layout_trace.json`` metrics match ``ui_document.json`` node IDs and component types."""
    doc = kitchen_sink_all_19_components_doc()
    res, out_dir = _compile_doc(cli_runner, tmp_path, doc, name="trace_roundtrip")
    res.assert_ok("compile trace roundtrip")
    artifacts = assert_valid_render_artifacts(out_dir)

    trace = artifacts["trace"]
    out_doc = artifacts["document"]
    assert trace["utilization_pct"] > 0.0
    assert trace["node_count"] == 20
    assert trace["truncated_count"] >= 0
    assert out_doc["root_id"] == "root"

    doc_types = {comp["id"]: comp["type"] for comp in out_doc["components"]}
    for node in trace["nodes"]:
        assert node["type"] == doc_types[node["id"]], (
            f"Trace type mismatch for {node['id']!r}: {node['type']!r} != {doc_types[node['id']]!r}"
        )


def test_compile_repeat_runs_are_byte_identical_deterministic(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    """Two sequential compiles of the same AST produce byte-identical PNGs and equal JSON."""
    doc = kitchen_sink_all_19_components_doc()
    res_a, out_a = _compile_doc(cli_runner, tmp_path, doc, name="det_a")
    res_b, out_b = _compile_doc(cli_runner, tmp_path, doc, name="det_b")
    res_a.assert_ok("deterministic run A")
    res_b.assert_ok("deterministic run B")

    art_a = assert_valid_render_artifacts(out_a)
    art_b = assert_valid_render_artifacts(out_b)

    assert sha256_file(out_a / "frame_hw.png") == sha256_file(out_b / "frame_hw.png")
    assert sha256_file(out_a / "frame_preview.png") == sha256_file(out_b / "frame_preview.png")
    assert art_a["trace"] == art_b["trace"]
    assert art_a["document"] == art_b["document"]
