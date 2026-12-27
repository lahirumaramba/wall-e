"""Unit tests for Spectra 6 palette, fonts, 26 icons, and pure-Python ISO 18004 QR encoder."""

from __future__ import annotations

import ctypes
import ctypes.util
import io
import warnings

import pytest
from PIL import Image

from genui.renderer import (
    DESATURATED_PALETTE,
    DESATURATED_PALETTE_FLAT,
    MAX_QR_BYTES_EC_M,
    MAX_QR_VERSION,
    PREVIEW_PALETTE,
    Ink,
    contrasting_ink,
    draw_crisp_text,
    draw_icon,
    draw_qr_in_rect,
    encode_qr,
    fill_stipple_rect,
    font_for_variant,
    get_font,
    hw_to_preview,
    make_bayer_mask,
    measure_text,
    new_hw_canvas,
    qr_min_pixel_size,
    render_qr_image,
    resolve_font_path,
    resolve_ink,
    select_qr_version,
    truncate_line,
    wrap_text,
)
from genui.renderer.qr import _ALIGN_CENTERS, _max_bytes_for_version
from genui.schema import ICON_NAMES, ThemeSpec

# ---------------------------------------------------------------------------
# Optional libzbar.so.0 ctypes optical QR verification helper
# ---------------------------------------------------------------------------

_ZBAR_PATH = ctypes.util.find_library("zbar")


def _zbar_decode(img: Image.Image) -> list[bytes]:
    """Decode QR symbols from a Pillow image using system libzbar.so.0 via ctypes."""
    assert _ZBAR_PATH is not None
    zbar = ctypes.CDLL(_ZBAR_PATH)
    zbar.zbar_image_scanner_create.restype = ctypes.c_void_p
    zbar.zbar_image_scanner_set_config.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    zbar.zbar_image_create.restype = ctypes.c_void_p
    zbar.zbar_image_set_format.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    zbar.zbar_image_set_size.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
    zbar.zbar_image_set_data.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    zbar.zbar_scan_image.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    zbar.zbar_scan_image.restype = ctypes.c_int
    zbar.zbar_image_first_symbol.argtypes = [ctypes.c_void_p]
    zbar.zbar_image_first_symbol.restype = ctypes.c_void_p
    zbar.zbar_symbol_next.argtypes = [ctypes.c_void_p]
    zbar.zbar_symbol_next.restype = ctypes.c_void_p
    zbar.zbar_symbol_get_data.argtypes = [ctypes.c_void_p]
    zbar.zbar_symbol_get_data.restype = ctypes.c_void_p
    zbar.zbar_symbol_get_data_length.argtypes = [ctypes.c_void_p]
    zbar.zbar_symbol_get_data_length.restype = ctypes.c_uint
    zbar.zbar_image_destroy.argtypes = [ctypes.c_void_p]
    zbar.zbar_image_scanner_destroy.argtypes = [ctypes.c_void_p]

    gray = img.convert("L")
    w, h = gray.size
    buf = ctypes.create_string_buffer(gray.tobytes())

    scanner = zbar.zbar_image_scanner_create()
    zimg = zbar.zbar_image_create()
    try:
        # 0 = ZBAR_NONE (all symbols), 0 = ZBAR_CFG_ENABLE, 1 = on
        zbar.zbar_image_scanner_set_config(scanner, 0, 0, 1)
        # FourCC 'Y800'
        fourcc = int.from_bytes(b"Y800", "little")
        zbar.zbar_image_set_format(zimg, fourcc)
        zbar.zbar_image_set_size(zimg, w, h)
        zbar.zbar_image_set_data(zimg, ctypes.byref(buf), w * h, None)
        zbar.zbar_scan_image(scanner, zimg)

        decoded: list[bytes] = []
        sym = zbar.zbar_image_first_symbol(zimg)
        while sym:
            ptr = zbar.zbar_symbol_get_data(sym)
            length = zbar.zbar_symbol_get_data_length(sym)
            decoded.append(ctypes.string_at(ptr, length))
            sym = zbar.zbar_symbol_next(sym)
        return decoded
    finally:
        zbar.zbar_image_destroy(zimg)
        zbar.zbar_image_scanner_destroy(scanner)


class TestPaletteAndStipple:
    def test_exact_spectra_6_and_daylight_palettes(self) -> None:
        assert DESATURATED_PALETTE == (
            (0, 0, 0),
            (255, 255, 255),
            (255, 255, 0),
            (255, 0, 0),
            (0, 0, 255),
            (0, 255, 0),
        )
        assert len(DESATURATED_PALETTE_FLAT) == 18
        assert PREVIEW_PALETTE == (
            (0x1B, 0x1B, 0x1D),
            (0xF2, 0xF1, 0xEA),
            (0xDF, 0xC8, 0x3C),
            (0xA8, 0x32, 0x32),
            (0x2F, 0x4A, 0x7D),
            (0x2F, 0x6B, 0x48),
        )

    def test_hw_canvas_zero_dither_png_and_rotation_roundtrip(self) -> None:
        img = new_hw_canvas(64, 32, bg=Ink.WHITE)
        assert img.mode == "P"
        assert img.palette is not None
        assert len(img.palette.colors) == 6
        assert img.getpalette() == list(DESATURATED_PALETTE_FLAT)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        reloaded = Image.open(buf)
        reloaded.load()
        assert reloaded.mode == "P"
        assert reloaded.palette is not None
        assert len(reloaded.palette.colors) == 6
        assert reloaded.getpalette() == list(DESATURATED_PALETTE_FLAT)

        rotated = reloaded.transpose(Image.Transpose.ROTATE_180)
        assert rotated.mode == "P"
        assert rotated.palette is not None
        assert len(rotated.palette.colors) == 6
        assert rotated.getpalette() == list(DESATURATED_PALETTE_FLAT)

    def test_hw_to_preview_maps_all_6_inks_exactly(self) -> None:
        img = new_hw_canvas(6, 1, bg=Ink.BLACK)
        for i in range(6):
            img.putpixel((i, 0), i)
        prev = hw_to_preview(img)
        assert prev.mode == "RGB"
        assert prev.size == (6, 1)
        for i in range(6):
            assert prev.getpixel((i, 0)) == PREVIEW_PALETTE[i]
        # Original palette must remain untouched
        assert img.getpalette() == list(DESATURATED_PALETTE_FLAT)

    def test_color_token_resolution_contrast_and_bayer_stipple(self) -> None:
        theme = ThemeSpec(canvas_bg="white", accent="red")
        assert resolve_ink("accent", theme, Ink.WHITE) == (Ink.RED, False)
        assert resolve_ink("muted", theme, Ink.WHITE) == (Ink.BLACK, True)
        assert resolve_ink("muted", theme, Ink.BLACK) == (Ink.WHITE, True)

        assert contrasting_ink(Ink.WHITE) == Ink.BLACK
        assert contrasting_ink(Ink.YELLOW) == Ink.BLACK
        assert contrasting_ink(Ink.BLACK) == Ink.WHITE
        assert contrasting_ink(Ink.BLUE) == Ink.WHITE
        assert contrasting_ink(Ink.RED) == Ink.WHITE
        assert contrasting_ink(Ink.GREEN) == Ink.WHITE

        # Verify 2x2 Bayer densities produce exact 25%/50%/75% ink ratios
        for density, expected_ratio in ((1, 0.25), (2, 0.50), (3, 0.75)):
            mask = make_bayer_mask(20, 20, density=density)
            lit = sum(1 for b in mask.tobytes() for bit in range(8) if (b >> bit) & 1)
            # Check via canvas fill_stipple_rect for exact byte count
            canvas = new_hw_canvas(20, 20, bg=Ink.WHITE)
            fill_stipple_rect(canvas, (0, 0, 19, 19), Ink.BLACK, density=density)
            raw = canvas.tobytes()
            assert set(raw) == {int(Ink.BLACK), int(Ink.WHITE)}
            ratio = raw.count(int(Ink.BLACK)) / len(raw)
            assert abs(ratio - expected_ratio) < 1e-6
            assert lit > 0


class TestFontsAndCrispText:
    def test_system_ttf_resolution_and_variants(self) -> None:
        for family in ("sans", "serif", "mono"):
            for weight in ("regular", "bold"):
                path = resolve_font_path(family, weight)  # type: ignore[arg-type]
                assert path is not None
                f = get_font(family, weight, 16)  # type: ignore[arg-type]
                w, h = measure_text("Hello °C — •", f)
                assert w > 0 and h > 0

        for style in ("editorial", "swiss_grid", "poster"):
            theme = ThemeSpec(style=style)  # type: ignore[arg-type]
            for variant in ("display", "h1", "h2", "body", "caption", "mono"):
                font, px, lh = font_for_variant(variant, theme, scale=1.0)  # type: ignore[arg-type]
                assert px >= 9
                assert lh >= px

    def test_wrap_and_truncate_edge_cases(self) -> None:
        font = get_font("sans", "regular", 14)
        assert wrap_text("", font, 200) == ([], False)
        assert truncate_line("", font, 100) == ("", False)

        # Ultra-long unbroken token must hard-break without infinite loop
        token = "A" * 200
        lines, trunc = wrap_text(token, font, 80, max_lines=3)
        assert len(lines) == 3
        assert trunc is True
        assert all(measure_text(line, font)[0] <= 80 for line in lines)

        # Explicit newlines preserved
        para_lines, para_trunc = wrap_text("Line one\nLine two\nLine three", font, 300, max_lines=5)
        assert para_lines == ["Line one", "Line two", "Line three"]
        assert para_trunc is False

    def test_crisp_one_bit_text_zero_antialiasing_fringe(self) -> None:
        font = get_font("sans", "bold", 20)
        for ink in (Ink.BLACK, Ink.RED, Ink.BLUE, Ink.GREEN):
            canvas = new_hw_canvas(240, 48, bg=Ink.WHITE)
            draw_crisp_text(canvas, (8, 8), "Spectra 6 Crisp 1-Bit", font, ink)
            indices = set(canvas.tobytes())
            # Must contain ONLY background WHITE and exact target ink (ZERO rainbow fringe!)
            assert indices == {int(Ink.WHITE), int(ink)}

        # Muted stippled text must also contain strictly {WHITE, BLACK}
        muted_canvas = new_hw_canvas(240, 48, bg=Ink.WHITE)
        draw_crisp_text(muted_canvas, (8, 8), "Muted Stipple Text", font, Ink.BLACK, stippled=True)
        assert set(muted_canvas.tobytes()) == {int(Ink.WHITE), int(Ink.BLACK)}


class TestIcons:
    @pytest.mark.parametrize("icon_name", ICON_NAMES)
    @pytest.mark.parametrize("size", [16, 32, 64])
    @pytest.mark.parametrize("bg", [Ink.WHITE, Ink.BLACK])
    def test_all_26_icons_render_strictly_in_bounds(
        self, icon_name: str, size: int, bg: Ink
    ) -> None:
        pad = 10
        canvas = new_hw_canvas(size + 2 * pad, size + 2 * pad, bg=bg)
        fg = contrasting_ink(bg)
        draw_icon(canvas, icon_name, pad, pad, size, fg=fg, bg=bg, accent=Ink.BLUE)

        raw = canvas.tobytes()
        assert set(raw) <= {0, 1, 2, 3, 4, 5}

        # Verify ZERO pixels changed outside (pad, pad, size, size)
        w = canvas.width
        non_bg_inside = 0
        for y in range(canvas.height):
            row_off = y * w
            for x in range(w):
                pix = raw[row_off + x]
                inside = pad <= x < pad + size and pad <= y < pad + size
                if not inside:
                    assert pix == int(bg), f"Icon {icon_name} bled outside bounds at ({x},{y})"
                elif pix != int(bg):
                    non_bg_inside += 1
        assert non_bg_inside > 0, f"Icon {icon_name} drew 0 visible pixels at size={size}"

    def test_weather_icons_use_multi_ink_accents_and_tiny_sizes_safe(self) -> None:
        sun_canvas = new_hw_canvas(64, 64, bg=Ink.WHITE)
        draw_icon(sun_canvas, "sun", 0, 0, 64, fg=Ink.BLACK, bg=Ink.WHITE, accent=Ink.BLUE)
        assert int(Ink.YELLOW) in set(sun_canvas.tobytes())

        rain_canvas = new_hw_canvas(64, 64, bg=Ink.WHITE)
        draw_icon(rain_canvas, "rain", 0, 0, 64, fg=Ink.BLACK, bg=Ink.WHITE, accent=Ink.BLUE)
        assert int(Ink.BLUE) in set(rain_canvas.tobytes())

        # Edge cases: tiny sizes and unknown icon fallback never crash
        tiny = new_hw_canvas(32, 32, bg=Ink.WHITE)
        draw_icon(tiny, "sun", 4, 4, 0, fg=Ink.BLACK, bg=Ink.WHITE, accent=Ink.BLUE)
        draw_icon(tiny, "sun", 4, 4, 4, fg=Ink.BLACK, bg=Ink.WHITE, accent=Ink.BLUE)
        draw_icon(tiny, "unknown_future_icon", 4, 4, 20, fg=Ink.BLACK, bg=Ink.WHITE, accent=Ink.RED)
        assert set(tiny.tobytes()) <= {0, 1, 2, 3, 4, 5}


class TestQrEncoder:
    def test_iso18004_structural_invariants_across_versions(self) -> None:
        for payload in ("A", "https://wall-e.local", "x" * 120, "y" * 200, "z" * 1024):
            qr = encode_qr(payload)
            n = qr.size
            assert n == 4 * qr.version + 17
            assert 0 <= qr.mask <= 7

            # 3 Finder patterns (7x7) + 1-module white separator
            for fr, fc in ((0, 0), (0, n - 7), (n - 7, 0)):
                for dr in range(-1, 8):
                    for dc in range(-1, 8):
                        rr, cc = fr + dr, fc + dc
                        if 0 <= rr < n and 0 <= cc < n:
                            expected = (
                                0 <= dr <= 6
                                and 0 <= dc <= 6
                                and (
                                    dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                                )
                            )
                            assert qr.modules[rr][cc] is expected

            # Timing patterns (row 6 and col 6)
            for i in range(8, n - 8):
                expected = i % 2 == 0
                assert qr.modules[6][i] is expected
                assert qr.modules[i][6] is expected

            # Dark module
            assert qr.modules[4 * qr.version + 9][8] is True

            # Alignment patterns (V >= 2)
            for cr in _ALIGN_CENTERS[qr.version]:
                for cc in _ALIGN_CENTERS[qr.version]:
                    if (
                        (cr <= 8 and cc <= 8)
                        or (cr <= 8 and cc >= n - 9)
                        or (cr >= n - 9 and cc <= 8)
                    ):
                        continue
                    for dr in range(-2, 3):
                        for dc in range(-2, 3):
                            assert qr.modules[cr + dr][cc + dc] is (max(abs(dr), abs(dc)) != 1)

            # Format info BCH(15, 5) parity on BOTH copies & EC Level M (0b00)
            copy1_coords = (
                (8, 0),
                (8, 1),
                (8, 2),
                (8, 3),
                (8, 4),
                (8, 5),
                (8, 7),
                (8, 8),
                (7, 8),
                (5, 8),
                (4, 8),
                (3, 8),
                (2, 8),
                (1, 8),
                (0, 8),
            )
            copy2_coords = (
                (n - 1, 8),
                (n - 2, 8),
                (n - 3, 8),
                (n - 4, 8),
                (n - 5, 8),
                (n - 6, 8),
                (n - 7, 8),
                (8, n - 8),
                (8, n - 7),
                (8, n - 6),
                (8, n - 5),
                (8, n - 4),
                (8, n - 3),
                (8, n - 2),
                (8, n - 1),
            )
            for coords in (copy1_coords, copy2_coords):
                val = 0
                for rr, cc in coords:
                    val = (val << 1) | (1 if qr.modules[rr][cc] else 0)
                unmasked = val ^ 0x5412
                # Verify BCH(15,5) divisibility by 0x537
                rem = unmasked
                for bit in range(14, 9, -1):
                    if (rem >> bit) & 1:
                        rem ^= 0x537 << (bit - 10)
                assert rem == 0
                ec_bits = (unmasked >> 13) & 0b11
                mask_bits = (unmasked >> 10) & 0b111
                assert ec_bits == 0b00  # EC Level M
                assert mask_bits == qr.mask

            # Version info BCH(18, 6) parity on BOTH copies for V >= 7
            if qr.version >= 7:
                for is_top_right in (False, True):
                    vbits = 0
                    for i in range(18):
                        a = n - 11 + (i % 3)
                        b = i // 3
                        bit = qr.modules[b][a] if is_top_right else qr.modules[a][b]
                        if bit:
                            vbits |= 1 << i
                    assert (vbits >> 12) == qr.version
                    rem = vbits
                    for bit in range(17, 11, -1):
                        if (rem >> bit) & 1:
                            rem ^= 0x1F25 << (bit - 12)
                    assert rem == 0

    def test_integer_module_scaling_and_validation_and_tight_box(self) -> None:
        img = render_qr_image("https://example.com", module_px=3, quiet_modules=4)
        qr = encode_qr("https://example.com")
        expected_side = (qr.size + 8) * 3
        assert img.size == (expected_side, expected_side)
        assert img.mode == "P"
        assert img.getpalette() == list(DESATURATED_PALETTE_FLAT)
        assert (
            qr_min_pixel_size("https://example.com", module_px=3, quiet_modules=4) == expected_side
        )

        # Verify 4-module white quiet zone on all 4 borders
        for x in range(expected_side):
            for qy in range(12):
                assert img.getpixel((x, qy)) == int(Ink.WHITE)
                assert img.getpixel((x, expected_side - 1 - qy)) == int(Ink.WHITE)

        # Verify uniform 3x3 integer module blocks (no off-by-one bloat)
        for r in range(qr.size):
            for c in range(qr.size):
                expected_ink = int(Ink.BLACK) if qr.modules[r][c] else int(Ink.WHITE)
                bx = (c + 4) * 3
                by = (r + 4) * 3
                for dy in range(3):
                    for dx in range(3):
                        assert img.getpixel((bx + dx, by + dy)) == expected_ink

        # Validation errors
        with pytest.raises(ValueError):
            select_qr_version(0)
        with pytest.raises(ValueError):
            encode_qr("")
        with pytest.raises(ValueError):
            encode_qr(b"x" * (MAX_QR_BYTES_EC_M + 1))

        # Tight box fallback: never draws outside rect, never crashes
        canvas = new_hw_canvas(40, 40, bg=Ink.WHITE)
        res = draw_qr_in_rect(
            canvas, (10, 10, 12, 12), "https://example.com", fg=int(Ink.BLACK), bg=int(Ink.WHITE)
        )
        assert res.fits is False
        assert res.truncated is True
        assert res.module_px == 0
        raw = canvas.tobytes()
        for y in range(40):
            for x in range(40):
                if not (10 <= x < 22 and 10 <= y < 22):
                    assert raw[y * 40 + x] == int(Ink.WHITE)

    @pytest.mark.skipif(_ZBAR_PATH is None, reason="libzbar.so.0 not installed")
    def test_libzbar_decode_all_26_versions_at_max_capacity(self) -> None:
        for version in range(1, MAX_QR_VERSION + 1):
            max_len = _max_bytes_for_version(version)
            payload = bytes((65 + ((i * 7 + version) % 26)) for i in range(max_len))
            qr = encode_qr(payload)
            assert qr.version == version
            img = render_qr_image(payload, module_px=3, quiet_modules=4)
            decoded = _zbar_decode(img)
            assert decoded == [payload], f"libzbar decode failed for V{version} ({max_len} bytes)"

    @pytest.mark.skipif(_ZBAR_PATH is None, reason="libzbar.so.0 not installed")
    def test_libzbar_decode_all_8_masks_utf8_emoji_and_spectra6_colors(self) -> None:
        # All 8 masks on V1 (8-bit CCI, 1 block) and V10 (16-bit CCI, V>=7 version info, G1+G2)
        for sample in (b"Hello V1!", b"V10-" + b"abcdefghij" * 20):
            for mask_id in range(8):
                qr = encode_qr(sample, force_mask=mask_id)
                assert qr.mask == mask_id
                side = (qr.size + 8) * 3
                img = new_hw_canvas(side, side, bg=Ink.WHITE)
                # Render directly from forced-mask matrix
                for r, row in enumerate(qr.modules):
                    for c, dark in enumerate(row):
                        if dark:
                            for dy in range(3):
                                for dx in range(3):
                                    img.putpixel(
                                        ((c + 4) * 3 + dx, (r + 4) * 3 + dy), int(Ink.BLACK)
                                    )
                assert _zbar_decode(img) == [sample]

        # Boundary payloads including 256 x 4-byte emoji (1,024 UTF-8 bytes!)
        boundaries: list[str] = [
            "a",
            "x" * 14,
            "x" * 15,
            "x" * 106,
            "x" * 107,
            "x" * 122,
            "x" * 123,
            "x" * 180,
            "x" * 181,
            "日本語のテスト 🌤️",
            "🎉" * 256,
        ]
        for text in boundaries:
            img = render_qr_image(text, module_px=3, quiet_modules=4)
            assert _zbar_decode(img) == [text.encode("utf-8")]

        # Spectra 6 colored QR codes
        for fg_ink in (Ink.BLACK, Ink.BLUE, Ink.RED):
            colored = render_qr_image(
                "https://wall-e.eink/spectra6",
                module_px=4,
                quiet_modules=4,
                fg_index=int(fg_ink),
                bg_index=int(Ink.WHITE),
            )
            assert _zbar_decode(hw_to_preview(colored)) == [b"https://wall-e.eink/spectra6"]

    def test_no_pillow_deprecation_warnings(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            canvas = new_hw_canvas(120, 80, bg=Ink.WHITE)
            draw_icon(canvas, "thunderstorm", 4, 4, 48, fg=Ink.BLACK, bg=Ink.WHITE, accent=Ink.BLUE)
            draw_crisp_text(
                canvas, (56, 12), "Zero warnings", get_font("sans", "bold", 14), Ink.BLUE
            )
            draw_qr_in_rect(canvas, (56, 32, 44, 44), "https://example.com")
            _ = hw_to_preview(canvas)
        dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        assert dep_warnings == [], f"Unexpected DeprecationWarnings: {dep_warnings}"


class TestFontsLineBreakAndOverflowRegressions:
    @pytest.mark.parametrize(
        "raw",
        [
            "\n",
            "\n\n\n",
            " \n ",
            "Line1\nLine2",
            "CR\rBreak",
            "CRLF\r\nBreak",
            "NEL\x85Break",
            "LS\u2028Break",
            "PS\u2029Break",
        ],
    )
    def test_single_line_apis_sanitize_ascii_and_unicode_line_breaks(self, raw: str) -> None:
        font = get_font("sans", "regular", 14)
        w, h = measure_text(raw, font)
        assert w >= 0 and h > 0

        trunc, _ = truncate_line(raw, font, 120)
        assert "\n" not in trunc and "\r" not in trunc
        assert "\x85" not in trunc and "\u2028" not in trunc and "\u2029" not in trunc

        lines, _ = wrap_text(raw, font, 120, max_lines=3)
        for line in lines:
            assert "\n" not in line and "\r" not in line
            assert "\x85" not in line and "\u2028" not in line and "\u2029" not in line

        canvas = new_hw_canvas(160, 48, bg=Ink.WHITE)
        draw_crisp_text(canvas, (4, 4), raw, font, Ink.BLACK)
        draw_crisp_text(canvas, (4, 24), raw, font, Ink.BLUE, stippled=True)
        assert set(canvas.tobytes()) <= {int(Ink.WHITE), int(Ink.BLACK), int(Ink.BLUE)}

    def test_wrap_text_flags_single_char_horizontal_overflow(self) -> None:
        font = get_font("sans", "bold", 18)
        w_single, _ = measure_text("W", font)
        assert w_single > 4

        lines_one, trunc_one = wrap_text("W", font, max_width=4, max_lines=4)
        assert lines_one == ["W"]
        assert trunc_one is True

        lines_two, trunc_two = wrap_text("WW", font, max_width=4, max_lines=4)
        assert lines_two == ["W", "W"]
        assert trunc_two is True

        lines_ok, trunc_ok = wrap_text("W", font, max_width=w_single + 4, max_lines=4)
        assert lines_ok == ["W"]
        assert trunc_ok is False
