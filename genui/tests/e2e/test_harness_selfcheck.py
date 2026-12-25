"""Self-verification tests for the shared opaque-box E2E harness.

Runs immediately with zero dependency on ``genui/src`` implementation code.
Verifies every PNG/trace/QR validator (positive and negative paths), network
helpers, local feed server, WAV/context/Project-1 factories, sample document
builders, and AST-enforced opaque-box import isolation across all E2E files.
"""

from __future__ import annotations

import json
import tempfile
import urllib.error
import wave
from pathlib import Path

import pytest
from helpers import (
    ALL_COMPONENT_TYPES,
    DESATURATED_PALETTE,
    E2E_DIR,
    IMMUTABLE_PROJECT1_FILES,
    IMMUTABLE_PROJECT1_SHA256,
    PREVIEW_PALETTE,
    UI_ICONS,
    WEATHER_ICONS,
    PreviewServerHandle,
    allocate_free_port,
    assert_images_180_rotated,
    assert_valid_debug_png,
    assert_valid_hw_png,
    assert_valid_layout_trace,
    assert_valid_preview_png,
    build_isolated_env,
    decode_qr_with_libzbar,
    find_forbidden_genui_imports,
    http_request,
    make_synthetic_hw_png,
    make_synthetic_preview_png,
    make_synthetic_qr_image,
    verify_qr_in_image,
)
from PIL import Image, ImageDraw
from sample_docs import (
    cycle_doc,
    dangling_child_doc,
    dark_theme_doc,
    degenerate_charts_doc,
    duplicate_id_doc,
    extra_field_doc,
    extreme_overflow_doc,
    grid_layout_doc,
    illegible_contrast_doc,
    invalid_numeric_doc,
    kitchen_sink_all_19_components_doc,
    max_depth_doc,
    minimal_valid_doc,
    n_nodes_doc,
    non_container_root_doc,
    orphan_node_doc,
    oversized_bounds_doc,
    qr_showcase_doc,
    raw_hex_color_doc,
    ui_icons_showcase_doc,
    unknown_type_doc,
    unsafe_qr_doc,
    weather_icons_showcase_doc,
    weighted_layout_doc,
    write_doc_json,
)

pytestmark = pytest.mark.selfcheck


# ---------------------------------------------------------------------------
# 1-6: Hardware PNG Validator Self-Checks
# ---------------------------------------------------------------------------


def test_hw_png_validator_accepts_valid_6color_p_mode(tmp_path: Path) -> None:
    path = make_synthetic_hw_png(tmp_path / "hw_ok.png", size=(800, 480))
    info = assert_valid_hw_png(path, (800, 480))
    assert info["size"] == (800, 480)
    assert info["pixel_count"] == 800 * 480
    assert len(info["used_indices"]) >= 2


def test_hw_png_validator_rejects_rgb_mode(tmp_path: Path) -> None:
    path = make_synthetic_preview_png(tmp_path / "hw_rgb.png", size=(800, 480))
    with pytest.raises(AssertionError, match="mode 'P'"):
        assert_valid_hw_png(path, (800, 480))


def test_hw_png_validator_rejects_wrong_dimensions(tmp_path: Path) -> None:
    path = make_synthetic_hw_png(tmp_path / "hw_600.png", size=(600, 400))
    with pytest.raises(AssertionError, match="size"):
        assert_valid_hw_png(path, (800, 480))


def test_hw_png_validator_rejects_blank_single_color(tmp_path: Path) -> None:
    path = make_synthetic_hw_png(
        tmp_path / "hw_blank.png",
        size=(120, 80),
        stripe_indices=(1,),
    )
    with pytest.raises(AssertionError, match="blank"):
        assert_valid_hw_png(path, (120, 80))


def test_hw_png_validator_rejects_wrong_palette_or_fewer_than_6_colors(
    tmp_path: Path,
) -> None:
    # Fewer than 6 palette entries (violates inky_e673 len(palette.colors) == 6 fast path)
    short_path = make_synthetic_hw_png(
        tmp_path / "hw_short_pal.png",
        size=(120, 80),
        palette_entries=DESATURATED_PALETTE[:4],
        stripe_indices=(0, 1, 2, 3),
    )
    with pytest.raises(AssertionError, match="palette"):
        assert_valid_hw_png(short_path, (120, 80))

    # Wrong RGB tuple in palette
    wrong_palette = list(DESATURATED_PALETTE)
    wrong_palette[4] = (0, 128, 255)
    wrong_path = make_synthetic_hw_png(
        tmp_path / "hw_wrong_pal.png",
        size=(120, 80),
        palette_entries=wrong_palette,
        stripe_indices=(0, 1, 4),
    )
    with pytest.raises(AssertionError, match="DESATURATED_PALETTE"):
        assert_valid_hw_png(wrong_path, (120, 80))


def test_hw_png_validator_rejects_out_of_range_index(tmp_path: Path) -> None:
    # 7-color palette with pixel index 6 used
    extended_palette = [*DESATURATED_PALETTE, (128, 128, 128)]
    path = make_synthetic_hw_png(
        tmp_path / "hw_oob.png",
        size=(120, 80),
        palette_entries=extended_palette,
        stripe_indices=(0, 1, 6),
    )
    with pytest.raises(AssertionError):
        assert_valid_hw_png(path, (120, 80))

    # Also test exact 6-color palette where a pixel carries out-of-range index 7
    img = Image.new("P", (60, 40), color=1)
    flat: list[int] = []
    for rgb in DESATURATED_PALETTE:
        flat.extend(rgb)
    img.putpalette(flat)
    raw = bytearray(img.tobytes())
    raw[0] = 7
    img.frombytes(bytes(raw))
    oob_idx_path = tmp_path / "hw_oob_idx7.png"
    img.save(oob_idx_path, format="PNG")
    with pytest.raises(AssertionError, match="out-of-range"):
        assert_valid_hw_png(oob_idx_path, (60, 40))


# ---------------------------------------------------------------------------
# 7-9: Preview & Debug PNG Validator Self-Checks
# ---------------------------------------------------------------------------


def test_preview_png_validator_accepts_calibrated_daylight_rgb(tmp_path: Path) -> None:
    path = make_synthetic_preview_png(tmp_path / "preview_ok.png", size=(800, 480))
    info = assert_valid_preview_png(path, (800, 480))
    assert info["size"] == (800, 480)
    assert info["color_count"] >= 2


def test_preview_png_validator_rejects_raw_desaturated_or_p_mode(tmp_path: Path) -> None:
    # P-mode rejected
    p_path = make_synthetic_hw_png(tmp_path / "prev_p.png", size=(120, 80))
    with pytest.raises(AssertionError, match="mode 'RGB'"):
        assert_valid_preview_png(p_path, (120, 80))

    # Lazy hw.convert("RGB") using uncalibrated raw DESATURATED_PALETTE rejected
    raw_rgb_path = make_synthetic_preview_png(
        tmp_path / "prev_raw.png",
        size=(120, 80),
        stripe_colors=((0, 0, 0), (255, 255, 255), (255, 0, 0)),
    )
    with pytest.raises(AssertionError):
        assert_valid_preview_png(raw_rgb_path, (120, 80))


def test_debug_png_validator_detects_wireframe_diff_and_rejects_identical(
    tmp_path: Path,
) -> None:
    preview_path = make_synthetic_preview_png(tmp_path / "prev.png", size=(200, 120))

    # Identical image must be rejected when compared against preview
    identical_path = tmp_path / "debug_identical.png"
    identical_path.write_bytes(preview_path.read_bytes())
    with pytest.raises(AssertionError, match="pixel-identical"):
        assert_valid_debug_png(identical_path, (200, 120), preview_path=preview_path)

    # Drawing wireframe boxes over preview must be accepted with diff >= 20 px
    with Image.open(preview_path) as img:
        dbg = img.copy()
    draw = ImageDraw.Draw(dbg)
    draw.rectangle([10, 10, 189, 109], outline=(255, 0, 255), width=2)
    debug_path = tmp_path / "debug_ok.png"
    dbg.save(debug_path, format="PNG")

    info = assert_valid_debug_png(debug_path, (200, 120), preview_path=preview_path)
    assert info["changed_pixels"] is not None and info["changed_pixels"] >= 20


# ---------------------------------------------------------------------------
# 10-12: Layout Trace Validator Self-Checks
# ---------------------------------------------------------------------------


def _sample_valid_trace_and_doc() -> tuple[dict, dict]:
    doc = {
        "schema_version": "1.0",
        "mode": "morning_brief",
        "title": "Sample",
        "root_id": "root",
        "components": [
            {"id": "root", "type": "column", "children": ["hdr", "body_row"]},
            {"id": "hdr", "type": "header", "title": "Top"},
            {"id": "body_row", "type": "row", "children": ["left_txt", "right_txt"]},
            {"id": "left_txt", "type": "text", "content": "Left"},
            {"id": "right_txt", "type": "text", "content": "Right"},
        ],
    }
    trace = {
        "profile": "inky-7.3",
        "canvas_width": 800,
        "canvas_height": 480,
        "node_count": 5,
        "truncated_count": 0,
        "utilization_pct": 82.5,
        "nodes": [
            {
                "id": "root",
                "type": "column",
                "rect": {"x": 0, "y": 0, "w": 800, "h": 480},
                "truncated": False,
                "font_size": None,
            },
            {
                "id": "hdr",
                "type": "header",
                "rect": {"x": 10, "y": 10, "w": 780, "h": 60},
                "truncated": False,
                "font_size": 24,
            },
            {
                "id": "body_row",
                "type": "row",
                "rect": {"x": 10, "y": 80, "w": 780, "h": 390},
                "truncated": False,
                "font_size": None,
            },
            {
                "id": "left_txt",
                "type": "text",
                "rect": {"x": 10, "y": 80, "w": 380, "h": 390},
                "truncated": False,
                "font_size": 16,
            },
            {
                "id": "right_txt",
                "type": "text",
                "rect": {"x": 400, "y": 80, "w": 390, "h": 390},
                "truncated": False,
                "font_size": 16,
            },
        ],
        "warnings": [],
    }
    return trace, doc


def test_layout_trace_validator_accepts_valid_non_overlapping_trace() -> None:
    trace, doc = _sample_valid_trace_and_doc()
    info = assert_valid_layout_trace(trace, "inky-7.3", (800, 480), doc_dict=doc)
    assert info["node_count"] == 5
    assert info["truncated_count"] == 0
    assert info["warning_count"] == 0


def test_layout_trace_validator_rejects_out_of_bounds_and_negative_size() -> None:
    trace_oob, _ = _sample_valid_trace_and_doc()
    trace_oob["nodes"][1]["rect"]["w"] = 850  # x=10, w=850 -> 860 > 800
    with pytest.raises(AssertionError, match="exceeds canvas"):
        assert_valid_layout_trace(trace_oob, "inky-7.3", (800, 480))

    trace_neg, _ = _sample_valid_trace_and_doc()
    trace_neg["nodes"][3]["rect"]["h"] = -5
    with pytest.raises(AssertionError, match="negative dimension"):
        assert_valid_layout_trace(trace_neg, "inky-7.3", (800, 480))


def test_layout_trace_validator_rejects_sibling_and_leaf_overlap() -> None:
    trace_overlap, doc = _sample_valid_trace_and_doc()
    # Make right_txt start at x=350 while left_txt ends at x=390 -> 40px overlap
    trace_overlap["nodes"][4]["rect"]["x"] = 350
    with pytest.raises(AssertionError, match="overlap"):
        assert_valid_layout_trace(trace_overlap, "inky-7.3", (800, 480), doc_dict=doc)

    # Test sibling container overlap caught via doc_dict even if leaf overlap check is off
    trace_sib, doc_sib = _sample_valid_trace_and_doc()
    trace_sib["nodes"][2]["rect"]["y"] = 50  # body_row overlaps hdr (y=10..70)
    trace_sib["nodes"][3]["rect"]["y"] = 75
    trace_sib["nodes"][4]["rect"]["y"] = 75
    with pytest.raises(AssertionError, match="Sibling nodes"):
        assert_valid_layout_trace(
            trace_sib,
            "inky-7.3",
            (800, 480),
            doc_dict=doc_sib,
            check_leaf_non_overlap=False,
        )


def test_layout_trace_validator_rejects_zero_area_bad_truncated_and_doc_mismatch() -> None:
    # 1. All-zero-area layout trace rejected
    trace_zero, _ = _sample_valid_trace_and_doc()
    for node in trace_zero["nodes"]:
        node["rect"] = {"x": 0, "y": 0, "w": 0, "h": 0}
    with pytest.raises(AssertionError, match="positive area"):
        assert_valid_layout_trace(trace_zero, "inky-7.3", (800, 480))

    # 2. Non-bool "truncated": "false" rejected (must not treat string as truthy)
    trace_str_trunc, _ = _sample_valid_trace_and_doc()
    trace_str_trunc["nodes"][3]["truncated"] = "false"
    trace_str_trunc["truncated_count"] = 1
    with pytest.raises(AssertionError, match="truncated must be bool"):
        assert_valid_layout_trace(trace_str_trunc, "inky-7.3", (800, 480))

    # 3. Missing "truncated" key rejected
    trace_no_trunc, _ = _sample_valid_trace_and_doc()
    del trace_no_trunc["nodes"][1]["truncated"]
    with pytest.raises(AssertionError, match="truncated must be bool"):
        assert_valid_layout_trace(trace_no_trunc, "inky-7.3", (800, 480))

    # 4. Non-int (bool or str) font_size rejected
    trace_bool_fs, _ = _sample_valid_trace_and_doc()
    trace_bool_fs["nodes"][1]["font_size"] = True
    with pytest.raises(AssertionError, match="font_size must be int or None"):
        assert_valid_layout_trace(trace_bool_fs, "inky-7.3", (800, 480))

    # 5. Missing root_id rejected when doc_dict is supplied
    trace_no_root, doc = _sample_valid_trace_and_doc()
    trace_no_root["nodes"] = [n for n in trace_no_root["nodes"] if n["id"] != "root"]
    trace_no_root["node_count"] = len(trace_no_root["nodes"])
    with pytest.raises(AssertionError, match="root_id.*missing"):
        assert_valid_layout_trace(trace_no_root, "inky-7.3", (800, 480), doc_dict=doc)

    # 6. Zero-area root_id rejected when doc_dict is supplied
    trace_zero_root, doc = _sample_valid_trace_and_doc()
    trace_zero_root["nodes"][0]["rect"] = {"x": 0, "y": 0, "w": 0, "h": 0}
    with pytest.raises(AssertionError, match="root_id.*zero-area"):
        assert_valid_layout_trace(trace_zero_root, "inky-7.3", (800, 480), doc_dict=doc)

    # 7. Bogus node ID not in doc_dict["components"] rejected
    trace_bogus, doc = _sample_valid_trace_and_doc()
    trace_bogus["nodes"].append(
        {
            "id": "bogus_not_in_doc",
            "type": "text",
            "rect": {"x": 790, "y": 470, "w": 5, "h": 5},
            "truncated": False,
            "font_size": 12,
        }
    )
    trace_bogus["node_count"] = len(trace_bogus["nodes"])
    with pytest.raises(AssertionError, match="not present in doc_dict"):
        assert_valid_layout_trace(trace_bogus, "inky-7.3", (800, 480), doc_dict=doc)


# ---------------------------------------------------------------------------
# 13-15: QR Verifier & libzbar Decoder Self-Checks
# ---------------------------------------------------------------------------


def test_qr_verifier_accepts_synthetic_valid_v1_qr_with_finders_timing_and_quiet_zone() -> None:
    payload = "https://example.com/wall-e"
    qr_img = make_synthetic_qr_image(
        payload,
        module_px=4,
        quiet_modules=4,
        fg=PREVIEW_PALETTE["black"],
        bg=PREVIEW_PALETTE["white"],
    )
    info = verify_qr_in_image(qr_img, expected_data=payload, min_module_px=2, quiet_modules=4)
    assert info["module_px"] == 4
    assert info["modules"] >= 21 and (info["modules"] - 21) % 4 == 0
    assert info["version"] >= 1


def test_qr_verifier_decodes_payload_with_libzbar_and_detects_mismatch() -> None:
    payload = "https://example.com/spectra6"
    qr_img = make_synthetic_qr_image(payload, module_px=4, quiet_modules=4)
    decoded = decode_qr_with_libzbar(qr_img)
    if decoded is None:
        pytest.skip("libzbar.so.0 not present on this host")

    assert payload in decoded
    info = verify_qr_in_image(qr_img, expected_data=payload)
    assert info["decoded"] == payload

    with pytest.raises(AssertionError, match="libzbar QR decode mismatch"):
        verify_qr_in_image(qr_img, expected_data="https://wrong.example.com/")


def test_qr_verifier_rejects_missing_finder_sub2px_module_dither_and_quiet_intrusion() -> None:
    payload = "https://example.com/test"

    # 1. Sub-2px module rejected when min_module_px=2
    tiny_qr = make_synthetic_qr_image(payload, module_px=1, quiet_modules=4)
    with pytest.raises(AssertionError, match="Failed to locate 3 valid"):
        verify_qr_in_image(tiny_qr, min_module_px=2)

    # 2. Missing finder pattern (paint over top-right finder)
    broken_finder = make_synthetic_qr_image(payload, module_px=3, quiet_modules=4)
    draw = ImageDraw.Draw(broken_finder)
    w, _ = broken_finder.size
    draw.rectangle([w - 40, 0, w - 1, 40], fill=(255, 255, 255))
    with pytest.raises(AssertionError, match="Failed to locate 3 valid"):
        verify_qr_in_image(broken_finder, min_module_px=2)

    # 3. Dither / anti-aliasing inside a module cell rejected
    dithered = make_synthetic_qr_image(payload, module_px=4, quiet_modules=4)
    info = verify_qr_in_image(dithered, min_module_px=2)
    qx, qy = info["origin"]
    # Corrupt one single sub-pixel inside a data module (row 10, col 10)
    cx, cy = qx + 10 * 4, qy + 10 * 4
    orig = dithered.getpixel((cx, cy))
    alt_color = (128, 128, 128) if orig != (128, 128, 128) else (64, 64, 64)
    dithered.putpixel((cx + 1, cy + 1), alt_color)
    with pytest.raises(AssertionError, match="Non-uniform QR module"):
        verify_qr_in_image(dithered, min_module_px=2)

    # 4. Quiet-zone intrusion rejected
    intruded = make_synthetic_qr_image(payload, module_px=4, quiet_modules=4)
    intruded.putpixel((qx - 2, qy + 10), (0, 0, 0))
    with pytest.raises(AssertionError, match="quiet-zone intrusion"):
        verify_qr_in_image(intruded, min_module_px=2, quiet_modules=2)

    # 5. Hollowed 7x7 finder corners rejected (even when center cross stays intact)
    hollow = make_synthetic_qr_image(payload, module_px=4, quiet_modules=4)
    draw_h = ImageDraw.Draw(hollow)
    for mr in (0, 6):
        for mc in (0, 1, 2, 4, 5, 6):
            x0, y0 = qx + mc * 4, qy + mr * 4
            draw_h.rectangle([x0, y0, x0 + 3, y0 + 3], fill=(255, 255, 255))
    with pytest.raises(AssertionError, match="7x7 finder bitmask"):
        verify_qr_in_image(hollow, min_module_px=2)

    # 6. Broken 1-module light separator rejected (off-center so 1:1:3:1:1 cross stays intact)
    bad_sep = make_synthetic_qr_image(payload, module_px=4, quiet_modules=4)
    draw_s = ImageDraw.Draw(bad_sep)
    sx0, sy0 = qx + 1 * 4, qy + 7 * 4  # TL bottom separator (row 7, col 1)
    draw_s.rectangle([sx0, sy0, sx0 + 3, sy0 + 3], fill=(0, 0, 0))
    with pytest.raises(AssertionError, match="1-module separator"):
        verify_qr_in_image(bad_sep, min_module_px=2)


def test_qr_verifier_handles_dark_canvas_borders_inverted_and_chromatic_qrs() -> None:
    payload = "https://example.com/dark-theme"
    dark_bg = PREVIEW_PALETTE["black"]
    light_bg = PREVIEW_PALETTE["white"]

    # 1. Black-on-white QR pasted on dark-theme #1B1B1D canvas (rect=None AND padded rect)
    qr_card = make_synthetic_qr_image(
        payload, module_px=4, quiet_modules=4, fg=dark_bg, bg=light_bg
    )
    canvas = Image.new("RGB", (400, 300), color=dark_bg)
    ox, oy = 80, 50
    canvas.paste(qr_card, (ox, oy))

    info_full = verify_qr_in_image(canvas, rect=None, expected_data=payload, quiet_modules=4)
    assert info_full["module_px"] == 4
    assert info_full["fg_color"] == dark_bg
    assert info_full["bg_color"] == light_bg

    padded_rect = {
        "x": ox - 12,
        "y": oy - 12,
        "w": qr_card.width + 24,
        "h": qr_card.height + 24,
    }
    info_padded = verify_qr_in_image(
        canvas, rect=padded_rect, expected_data=payload, quiet_modules=4
    )
    assert info_padded["module_px"] == 4

    # 2. Black-on-white QR inside a 1px black-bordered card rect
    bordered = Image.new("RGB", (qr_card.width + 2, qr_card.height + 2), color=dark_bg)
    bordered.paste(qr_card, (1, 1))
    info_bordered = verify_qr_in_image(bordered, expected_data=payload, quiet_modules=4)
    assert info_bordered["module_px"] == 4

    # 3. Inverted QRs (white-on-black, yellow-on-black, white-on-blue) decode via libzbar
    for fg_tok, bg_tok in (("white", "black"), ("yellow", "black"), ("white", "blue")):
        inv_qr = make_synthetic_qr_image(
            payload,
            module_px=4,
            quiet_modules=4,
            fg=PREVIEW_PALETTE[fg_tok],
            bg=PREVIEW_PALETTE[bg_tok],
        )
        inv_info = verify_qr_in_image(inv_qr, expected_data=payload, quiet_modules=4)
        assert inv_info["fg_color"] == PREVIEW_PALETTE[fg_tok]
        assert inv_info["bg_color"] == PREVIEW_PALETTE[bg_tok]

    # 4. Close-luminance chromatic QR (blue on green) decodes via binarized fallback
    chrom_qr = make_synthetic_qr_image(
        payload,
        module_px=4,
        quiet_modules=4,
        fg=PREVIEW_PALETTE["blue"],
        bg=PREVIEW_PALETTE["green"],
    )
    chrom_info = verify_qr_in_image(chrom_qr, expected_data=payload, quiet_modules=4)
    assert chrom_info["fg_color"] == PREVIEW_PALETTE["blue"]
    assert chrom_info["bg_color"] == PREVIEW_PALETTE["green"]

    # 5. Empty-size guard on decode_qr_with_libzbar
    empty_res = decode_qr_with_libzbar(Image.new("RGB", (0, 0)))
    assert empty_res is None or empty_res == []


# ---------------------------------------------------------------------------
# 16-19: Networking, Feed Server, WAV, Context, Rotation, Proxy & Sample Docs
# ---------------------------------------------------------------------------


def test_ephemeral_port_allocator_and_local_feed_server(local_feed_server) -> None:
    p1 = allocate_free_port()
    p2 = allocate_free_port()
    assert 1024 <= p1 <= 65535 and 1024 <= p2 <= 65535

    rss = http_request(local_feed_server.url("/rss.xml"))
    assert rss.status == 200
    assert "Spectra 6 E-Ink" in rss.text()

    atom = http_request(local_feed_server.url("/atom.xml"))
    assert atom.status == 200
    assert "Europa Clipper" in atom.text()

    dirty = http_request(local_feed_server.url("/dirty.xml"))
    assert dirty.status == 200
    assert "&lt;script&gt;" in dirty.text()

    broken = http_request(local_feed_server.url("/broken.xml"))
    assert broken.status == 200
    assert "Unclosed" in broken.text()

    err = http_request(local_feed_server.url("/error.xml"))
    assert err.status == 500


def test_wav_factory_writes_valid_16khz_mono_pcm_and_silence(wav_factory) -> None:
    tone_path = wav_factory.tone(duration_s=0.25)
    with wave.open(str(tone_path), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 4000
        frames = wf.readframes(wf.getnframes())
        assert any(b != 0 for b in frames)

    silent_path = wav_factory.silent(duration_s=0.25)
    with wave.open(str(silent_path), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 16000
        frames = wf.readframes(wf.getnframes())
        assert all(b == 0 for b in frames)

    corrupt_path = wav_factory.corrupt()
    assert corrupt_path.read_bytes().startswith(b"NOT_A_VALID")


def test_sample_docs_kitchen_sink_and_parametric_builders_invariants(
    tmp_path: Path,
    context_file_factory,
) -> None:
    ks = kitchen_sink_all_19_components_doc()
    ks_types = {c["type"] for c in ks["components"]}
    assert ks_types == ALL_COMPONENT_TYPES, f"Missing types: {ALL_COMPONENT_TYPES - ks_types}"
    ids = [c["id"] for c in ks["components"]]
    assert len(ids) == len(set(ids)) <= 40

    # All 11 weather icons & all 15 UI icons covered
    wx_doc = weather_icons_showcase_doc()
    wx_used = {c["icon"] for c in wx_doc["components"] if c["type"] == "weather_hero"}
    assert wx_used == set(WEATHER_ICONS)

    ui_doc = ui_icons_showcase_doc()
    ui_used = {c["icon"] for c in ui_doc["components"] if c["type"] == "badge"}
    assert ui_used == set(UI_ICONS)

    # Parametric depth & node count builders
    d5 = max_depth_doc(5)
    assert len(d5["components"]) == 6  # 5 containers + 1 leaf
    d8 = max_depth_doc(8)
    assert len(d8["components"]) == 9  # 8 containers + 1 leaf

    n60 = n_nodes_doc(60)
    assert len(n60["components"]) == 60
    assert all(1 <= len(c["children"]) <= 12 for c in n60["components"] if "children" in c)
    n61 = n_nodes_doc(61)
    assert len(n61["components"]) == 61

    # Sanity-check remaining valid & invalid builders serialize cleanly
    for doc in (
        minimal_valid_doc(),
        qr_showcase_doc(tiny=False),
        qr_showcase_doc(tiny=True),
        degenerate_charts_doc(),
        dark_theme_doc(),
        extreme_overflow_doc(),
        weighted_layout_doc(),
        grid_layout_doc(),
        cycle_doc("self"),
        cycle_doc("two_node"),
        cycle_doc("three_node"),
        dangling_child_doc(),
        duplicate_id_doc(),
        orphan_node_doc(),
        non_container_root_doc(),
        unknown_type_doc(),
        extra_field_doc("document"),
        extra_field_doc("theme"),
        extra_field_doc("component"),
        raw_hex_color_doc(),
        unsafe_qr_doc(),
        illegible_contrast_doc("same_ink"),
        illegible_contrast_doc("yellow_on_white_body"),
        invalid_numeric_doc("weights_mismatch"),
        invalid_numeric_doc("zero_max_progress"),
        invalid_numeric_doc("negative_bar"),
        invalid_numeric_doc("non_positive_weight"),
        oversized_bounds_doc("title_too_long"),
        oversized_bounds_doc("checklist_too_many"),
        oversized_bounds_doc("bad_id_slug"),
        oversized_bounds_doc("bad_refresh_hint"),
    ):
        written = write_doc_json(tmp_path, doc, "check.json")
        parsed = json.loads(written.read_text(encoding="utf-8"))
        assert "components" in parsed

    # Context file factory sanity
    ics_path = context_file_factory.valid_ics()
    assert "BEGIN:VCALENDAR" in ics_path.read_text(encoding="utf-8")
    sched_path = context_file_factory.valid_schedule_json()
    assert "events" in json.loads(sched_path.read_text(encoding="utf-8"))
    assert len(IMMUTABLE_PROJECT1_FILES) == len(IMMUTABLE_PROJECT1_SHA256) == 9


def test_images_180_rotated_and_closed_loopback_proxy(
    tmp_path: Path,
    closed_loopback_proxy: str,
    project1_shim_factory,
) -> None:
    p0 = make_synthetic_hw_png(tmp_path / "rot0.png", size=(100, 60), stripe_indices=(1, 0, 3))
    p180 = tmp_path / "rot180.png"
    with Image.open(p0) as img:
        img.rotate(180).save(p180, format="PNG")
    assert_images_180_rotated(p0, p180)
    with pytest.raises(AssertionError, match="not an exact 180-degree rotation"):
        assert_images_180_rotated(p0, p0)

    # Closed loopback proxy fails immediately with URLError / ConnectionRefusedError
    # (uses http_request so it bypasses ambient HTTP_PROXY)
    with pytest.raises((urllib.error.URLError, OSError)):
        http_request(closed_loopback_proxy, timeout=2.0)

    # Project 1 shim factory creates isolated workdir and runs Python cleanly
    shim = project1_shim_factory()
    res = shim.run_python("import dotenv, google.genai, gpiod, gpiodevice, inky; print('SHIM_OK')")
    res.assert_ok("project1 shim smoke check")
    assert "SHIM_OK" in res.stdout


def test_project1_shim_dotenv_gpiodevice_and_aplay_argv_logging(
    project1_shim_factory,
) -> None:
    # 1. dotenv parses .env without overwriting explicit env vars, and honors override=True
    shim = project1_shim_factory(
        env_file_content=(
            "# comment line\n"
            "\n"
            "GEMINI_API_KEY='from-dotenv-key'\n"
            'MODEL_ID="dotenv-model-id"\n'
            "EXTRA_FLAG=yes\n"
        )
    )
    res_env = shim.run_python(
        "import json, os, dotenv\n"
        "loaded = dotenv.load_dotenv()\n"
        "first = {\n"
        "    'loaded': loaded,\n"
        "    'key': os.getenv('GEMINI_API_KEY'),\n"
        "    'model': os.getenv('MODEL_ID'),\n"
        "    'extra': os.getenv('EXTRA_FLAG'),\n"
        "}\n"
        "dotenv.load_dotenv(override=True)\n"
        "second = {'model': os.getenv('MODEL_ID')}\n"
        "print(json.dumps({'first': first, 'second': second}))\n",
        env_overrides={"MODEL_ID": "explicit-override-model"},
    )
    res_env.assert_ok("dotenv parsing selfcheck")
    parsed_env = res_env.json_stdout()
    assert parsed_env["first"]["loaded"] is True
    assert parsed_env["first"]["key"] == "from-dotenv-key"
    assert parsed_env["first"]["model"] == "explicit-override-model"
    assert parsed_env["first"]["extra"] == "yes"
    assert parsed_env["second"]["model"] == "dotenv-model-id"

    # 2. gpiodevice supports None idle delimiters and raises KeyboardInterrupt (not Exception)
    # on EOF so brain.main()'s `except Exception:` never triggers spurious fallback execution.
    res_gpio = shim.run_python(
        "import json, brain\n"
        "triggers = []\n"
        "fallbacks = []\n"
        "brain.trigger_brain = lambda: triggers.append('trigger')\n"
        "brain.record_audio = lambda: (fallbacks.append('fallback'), False)[1]\n"
        "eof_kind = None\n"
        "try:\n"
        "    brain.main()\n"
        "except KeyboardInterrupt as exc:\n"
        "    eof_kind = f'KeyboardInterrupt:{exc}'\n"
        "summary = {'triggers': len(triggers), 'fallbacks': len(fallbacks), 'eof': eof_kind}\n"
        "print('RESULT=' + json.dumps(summary))\n",
        env_overrides={"WALL_E_GPIO_EVENTS": "[[5], [5], null, [5], [5]]"},
    )
    res_gpio.assert_ok("brain.main GPIO idle-delimiter and KeyboardInterrupt EOF selfcheck")
    result_line = [ln for ln in res_gpio.stdout.splitlines() if ln.startswith("RESULT=")]
    assert result_line, f"Missing RESULT line in stdout:\n{res_gpio.stdout}"
    gpio_data = json.loads(result_line[-1].split("RESULT=", 1)[1])
    assert gpio_data["triggers"] == 2
    assert gpio_data["fallbacks"] == 0
    assert gpio_data["eof"] == "KeyboardInterrupt:EOF_GPIO_EVENTS"

    # 3. aplay_argv.log records exact JSON-line argv preserving spaces & shell metacharacters
    evil_speaker = "plughw:CARD=My Speaker; echo INJECTED"
    shim_aplay = project1_shim_factory(aplay_exit_code=1, aplay_sleep_s=0.0, counter=2)
    res_aplay = shim_aplay.run_python(
        "import brain\n"
        "proc = brain.play_sound('processing.wav', loop=True)\n"
        "assert proc is not None\n"
        "proc.wait(timeout=5)\n",
        env_overrides={"SPEAKER_HW": evil_speaker},
    )
    res_aplay.assert_ok("aplay_argv.log exact quoting selfcheck")
    argv_lines = [
        json.loads(line)
        for line in shim_aplay.aplay_argv_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(argv_lines) == 1
    assert argv_lines[0] == ["-D", evil_speaker, "sounds/processing.wav"]


def test_isolated_env_strips_ambient_genui_vars_and_preview_handle_cleans_owned_log_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. build_isolated_env strips ambient GENUI_* vars except GENUI_TEST_PYTHON
    monkeypatch.setenv("GENUI_MODE", "leaked_mode")
    monkeypatch.setenv("GENUI_LOCATION", "Leaked City")
    monkeypatch.setenv("GENUI_TEST_PYTHON", "/custom/python")
    iso = build_isolated_env(env_overrides={"GENUI_UNITS": "metric"})
    assert "GENUI_MODE" not in iso
    assert "GENUI_LOCATION" not in iso
    assert iso["GENUI_TEST_PYTHON"] == "/custom/python"
    assert iso["GENUI_UNITS"] == "metric"

    # 2. PreviewServerHandle(log_dir=None).close() removes its owned temp log directory
    tmp_root = Path(tempfile.gettempdir())
    before = set(tmp_root.glob("genui_preview_log_*"))
    monkeypatch.setenv("GENUI_TEST_PYTHON", "/nonexistent/python_binary_for_selfcheck")
    with pytest.raises(OSError):
        PreviewServerHandle(log_dir=None, startup_timeout=1.0)
    after = set(tmp_root.glob("genui_preview_log_*"))
    assert after == before, f"PreviewServerHandle leaked owned log dirs: {after - before}"


# ---------------------------------------------------------------------------
# 20: Opaque-Box AST Import Audit (Scans EVERY file under genui/tests/e2e/)
# ---------------------------------------------------------------------------


def test_opaque_box_audit_zero_internal_genui_imports(tmp_path: Path) -> None:
    # 1. Verify the AST auditor catches all forbidden import patterns
    #    (static, positional dynamic, keyword-arg dynamic, and aliased dynamic imports)
    probe = tmp_path / "bad_probe.py"
    probe.write_text(
        "import genui\n"
        "from genui.schema import catalog\n"
        "import importlib\n"
        "import importlib as il\n"
        "from importlib import import_module as im\n"
        "importlib.import_module('genui.config')\n"
        "importlib.import_module(name='genui.context')\n"
        "il.import_module(name='genui.server')\n"
        "im('genui.schema')\n"
        "im(name='genui.agent')\n"
        "__import__('genui.renderer')\n"
        "__import__(name='genui')\n"
        "# Allowed non-genui imports / subprocess strings (must not trigger)\n"
        "import genui_unrelated\n"
        "cmd = ['python', '-m', 'genui', 'render']\n",
        encoding="utf-8",
    )
    caught = find_forbidden_genui_imports(probe)
    assert len(caught) == 9, f"Expected auditor to catch 9 violations, caught: {caught}"

    # 2. Scan EVERY Python file in genui/tests/e2e/ for zero internal genui imports
    py_files = sorted(E2E_DIR.rglob("*.py"))
    assert len(py_files) >= 5, f"Expected >=5 E2E Python files, found {py_files}"
    all_violations: list[str] = []
    for py_file in py_files:
        all_violations.extend(find_forbidden_genui_imports(py_file))
    assert not all_violations, (
        "Opaque-box violation! E2E tests must NEVER import internal genui modules:\n"
        + "\n".join(all_violations)
    )
