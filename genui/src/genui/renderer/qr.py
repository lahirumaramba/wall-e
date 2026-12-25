"""Pure-Python ISO/IEC 18004 QR Code encoder (V1-V26, EC Level M) and crisp integer renderer."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageDraw

from genui.renderer.palette import DESATURATED_PALETTE_FLAT

MAX_QR_VERSION: int = 26
# Covers worst-case schema-valid 256 x 4-byte UTF-8 payloads (1,024 bytes).
MAX_QR_BYTES_EC_M: int = 1059

# ISO/IEC 18004 Annex E Table E.1 — Alignment pattern center coordinates (V1..V26).
_ALIGN_CENTERS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
    11: (6, 30, 54),
    12: (6, 32, 58),
    13: (6, 34, 62),
    14: (6, 26, 46, 66),
    15: (6, 26, 48, 70),
    16: (6, 26, 50, 74),
    17: (6, 30, 54, 78),
    18: (6, 30, 56, 82),
    19: (6, 30, 58, 86),
    20: (6, 34, 62, 90),
    21: (6, 28, 50, 72, 94),
    22: (6, 26, 50, 74, 98),
    23: (6, 30, 54, 78, 102),
    24: (6, 28, 54, 80, 106),
    25: (6, 32, 58, 84, 110),
    26: (6, 30, 58, 86, 114),
}

# ISO/IEC 18004 Table 9 — Level M:
# version -> (ec_cw_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw)
_EC_M_TABLE: dict[int, tuple[int, int, int, int, int]] = {
    1: (10, 1, 16, 0, 0),
    2: (16, 1, 28, 0, 0),
    3: (26, 1, 44, 0, 0),
    4: (18, 2, 32, 0, 0),
    5: (24, 2, 43, 0, 0),
    6: (16, 4, 27, 0, 0),
    7: (18, 4, 31, 0, 0),
    8: (22, 2, 38, 2, 39),
    9: (22, 3, 36, 2, 37),
    10: (26, 4, 43, 1, 44),
    11: (30, 1, 50, 4, 51),
    12: (22, 6, 36, 2, 37),
    13: (22, 8, 37, 1, 38),
    14: (24, 4, 40, 5, 41),
    15: (24, 5, 41, 5, 42),
    16: (28, 7, 45, 3, 46),
    17: (28, 10, 46, 1, 47),
    18: (26, 9, 43, 4, 44),
    19: (26, 3, 44, 11, 45),
    20: (26, 3, 41, 13, 42),
    21: (26, 17, 42, 0, 0),
    22: (28, 17, 46, 0, 0),
    23: (28, 4, 47, 14, 48),
    24: (28, 6, 45, 14, 46),
    25: (28, 8, 47, 13, 48),
    26: (28, 19, 46, 4, 47),
}

# ISO/IEC 18004 Table 1 — Remainder zero bits appended after interleaved codewords.
_REMAINDER_BITS: dict[int, int] = {
    1: 0,
    2: 7,
    3: 7,
    4: 7,
    5: 7,
    6: 7,
    7: 0,
    8: 0,
    9: 0,
    10: 0,
    11: 0,
    12: 0,
    13: 0,
    14: 3,
    15: 3,
    16: 3,
    17: 3,
    18: 3,
    19: 3,
    20: 3,
    21: 4,
    22: 4,
    23: 4,
    24: 4,
    25: 4,
    26: 4,
}

# Precomputed GF(256) exp/log tables with primitive polynomial 0x11D.
_GF_EXP: list[int] = [0] * 512
_GF_LOG: list[int] = [0] * 256


def _init_gf256() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf256()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


@lru_cache(maxsize=16)
def _rs_generator(ec_count: int) -> tuple[int, ...]:
    """Compute Reed-Solomon generator polynomial coefficients of degree ``ec_count``."""
    poly = [1]
    for i in range(ec_count):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return tuple(poly)


def _rs_remainder(block: Sequence[int], ec_count: int) -> list[int]:
    gen = _rs_generator(ec_count)
    rem = [0] * ec_count
    for byte in block:
        factor = byte ^ rem[0]
        rem = [*rem[1:], 0]
        if factor:
            for i in range(ec_count):
                rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _max_bytes_for_version(version: int) -> int:
    _, g1_n, g1_d, g2_n, g2_d = _EC_M_TABLE[version]
    total_data_cw = g1_n * g1_d + g2_n * g2_d
    # Byte mode header = 4-bit mode + (8-bit CCI for V1..9, 16-bit CCI for V10..26) -> 2 or 3 bytes.
    header_overhead = 2 if version <= 9 else 3
    return total_data_cw - header_overhead


def _to_bytes(data: str | bytes) -> bytes:
    if isinstance(data, bytes):
        return data
    if isinstance(data, str):
        return data.encode("utf-8")
    raise TypeError(f"QR payload must be str or bytes, got {type(data).__name__}")


@dataclass(frozen=True, slots=True)
class QRCodeMatrix:
    """Encoded ISO/IEC 18004 QR symbol matrix (without quiet zone)."""

    version: int
    size: int
    mask: int
    modules: tuple[tuple[bool, ...], ...]


@dataclass(frozen=True, slots=True)
class QRDrawResult:
    """Outcome metadata from drawing a crisp integer-module QR code in a target Rect."""

    version: int
    size: int
    module_px: int
    quiet_modules: int
    drawn_rect: tuple[int, int, int, int]
    fits: bool
    truncated: bool


def select_qr_version(byte_len: int) -> int:
    """Return the minimum QR version (1..26) fitting ``byte_len`` bytes at EC Level M."""
    if byte_len <= 0:
        raise ValueError("QR payload must be non-empty")
    for version in range(1, MAX_QR_VERSION + 1):
        if byte_len <= _max_bytes_for_version(version):
            return version
    raise ValueError(
        f"QR payload of {byte_len} bytes exceeds EC-M V{MAX_QR_VERSION} "
        f"capacity ({MAX_QR_BYTES_EC_M} bytes)"
    )


def _encode_data_codewords(payload: bytes, version: int) -> list[int]:
    _, g1_n, g1_d, g2_n, g2_d = _EC_M_TABLE[version]
    total_data_cw = g1_n * g1_d + g2_n * g2_d
    total_bits = total_data_cw * 8
    cci_bits = 8 if version <= 9 else 16

    bits: list[int] = []
    # Mode indicator 0b0100 (Byte mode)
    for shift in (3, 2, 1, 0):
        bits.append((0b0100 >> shift) & 1)
    # Character count indicator (MSB first)
    n_bytes = len(payload)
    for shift in range(cci_bits - 1, -1, -1):
        bits.append((n_bytes >> shift) & 1)
    # Payload bytes (MSB first)
    for byte in payload:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    # Up to 4 terminator zero bits
    term = min(4, total_bits - len(bits))
    bits.extend([0] * term)
    # Pad to byte boundary
    rem_pad = (8 - (len(bits) % 8)) % 8
    bits.extend([0] * rem_pad)

    codewords: list[int] = []
    for i in range(0, len(bits), 8):
        val = 0
        for b in bits[i : i + 8]:
            val = (val << 1) | b
        codewords.append(val)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < total_data_cw:
        codewords.append(pad_bytes[pad_idx & 1])
        pad_idx += 1
    return codewords


def _interleave_codewords(data_cw: list[int], version: int) -> list[int]:
    ec_count, g1_n, g1_d, g2_n, g2_d = _EC_M_TABLE[version]
    blocks: list[list[int]] = []
    offset = 0
    for _ in range(g1_n):
        blocks.append(data_cw[offset : offset + g1_d])
        offset += g1_d
    for _ in range(g2_n):
        blocks.append(data_cw[offset : offset + g2_d])
        offset += g2_d

    ec_blocks = [_rs_remainder(blk, ec_count) for blk in blocks]
    max_data_len = max(len(blk) for blk in blocks)

    out: list[int] = []
    for i in range(max_data_len):
        for blk in blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_count):
        for ec_blk in ec_blocks:
            out.append(ec_blk[i])
    return out


def _format_bits_ec_m(mask_id: int) -> int:
    # ISO/IEC 18004 Table 25: EC Level M indicator is 0b00 (L=01, M=00, Q=11, H=10).
    data = (0b00 << 3) | mask_id
    rem = data << 10
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= 0x537 << (bit - 10)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for bit in range(17, 11, -1):
        if (rem >> bit) & 1:
            rem ^= 0x1F25 << (bit - 12)
    return (version << 12) | rem


def _build_base_matrix(version: int) -> tuple[list[list[int]], list[list[bool]]]:
    n = 4 * version + 17
    grid = [[0] * n for _ in range(n)]
    is_func = [[False] * n for _ in range(n)]

    def set_func(r: int, c: int, val: int) -> None:
        grid[r][c] = val
        is_func[r][c] = True

    # 3 finder patterns + 1-module white separators
    for fr, fc in ((0, 0), (0, n - 7), (n - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr = fr + dr
                cc = fc + dc
                if 0 <= rr < n and 0 <= cc < n:
                    dark = (
                        0 <= dr <= 6
                        and 0 <= dc <= 6
                        and (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                    )
                    set_func(rr, cc, 1 if dark else 0)

    # Timing patterns (row 6 and column 6)
    for i in range(8, n - 8):
        bit = 1 if i % 2 == 0 else 0
        set_func(6, i, bit)
        set_func(i, 6, bit)

    # Alignment patterns (V >= 2)
    centers = _ALIGN_CENTERS[version]
    for cr in centers:
        for cc in centers:
            if (cr <= 8 and cc <= 8) or (cr <= 8 and cc >= n - 9) or (cr >= n - 9 and cc <= 8):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if max(abs(dr), abs(dc)) != 1 else 0
                    set_func(cr + dr, cc + dc, val)

    # Reserve format info cells
    for i in range(9):
        if i != 6:
            set_func(8, i, 0)
            set_func(i, 8, 0)
    for i in range(8):
        set_func(8, n - 1 - i, 0)
        set_func(n - 1 - i, 8, 0)

    # Dark module at (4 * V + 9, 8)
    set_func(4 * version + 9, 8, 1)

    # Version info (V >= 7) — placed LSB-first in bottom-left 3x6 and top-right 6x3
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            a = n - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    return (grid, is_func)


def _place_data_bits(
    grid: list[list[int]],
    is_func: list[list[bool]],
    codewords: list[int],
    version: int,
) -> None:
    n = len(grid)
    bit_stream: list[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append((cw >> shift) & 1)
    bit_stream.extend([0] * _REMAINDER_BITS[version])

    idx = 0
    col = n - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        row_iter = range(n - 1, -1, -1) if upward else range(n)
        for r in row_iter:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    grid[r][c] = bit_stream[idx]
                    idx += 1
        upward = not upward
        col -= 2

    if idx != len(bit_stream):
        raise RuntimeError(
            f"QR bit placement mismatch for V{version}: placed {idx} of {len(bit_stream)} bits"
        )


def _mask_condition(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _write_format_info(mat: list[list[int]], mask_id: int) -> None:
    n = len(mat)
    fmt = _format_bits_ec_m(mask_id)
    copy1 = (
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
    copy2 = (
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
    for bit_idx in range(15):
        bit = (fmt >> (14 - bit_idx)) & 1
        r1, c1 = copy1[bit_idx]
        r2, c2 = copy2[bit_idx]
        mat[r1][c1] = bit
        mat[r2][c2] = bit


def _apply_mask(base: list[list[int]], is_func: list[list[bool]], mask_id: int) -> list[list[int]]:
    n = len(base)
    mat = [row[:] for row in base]
    for r in range(n):
        row_m = mat[r]
        row_f = is_func[r]
        for c in range(n):
            if not row_f[c] and _mask_condition(mask_id, r, c):
                row_m[c] ^= 1
    _write_format_info(mat, mask_id)
    return mat


_FINDER_PAT_A = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
_FINDER_PAT_B = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)


def _penalty_score(mat: list[list[int]]) -> int:
    n = len(mat)
    score = 0

    # Rule 1: runs of >= 5 identical modules horizontally and vertically
    for r in range(n):
        row = mat[r]
        run_val = row[0]
        run_len = 1
        for c in range(1, n):
            if row[c] == run_val:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_val = row[c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    for c in range(n):
        run_val = mat[0][c]
        run_len = 1
        for r in range(1, n):
            v = mat[r][c]
            if v == run_val:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_val = v
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    # Rule 2: 2x2 blocks of identical modules
    for r in range(n - 1):
        row0 = mat[r]
        row1 = mat[r + 1]
        for c in range(n - 1):
            v = row0[c]
            if v == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3

    # Rule 3: 1:1:3:1:1 finder-like patterns in rows and columns
    for r in range(n):
        row = mat[r]
        for c in range(n - 10):
            window = tuple(row[c : c + 11])
            if window in (_FINDER_PAT_A, _FINDER_PAT_B):
                score += 40

    for c in range(n):
        for r in range(n - 10):
            window = tuple(mat[r + k][c] for k in range(11))
            if window in (_FINDER_PAT_A, _FINDER_PAT_B):
                score += 40

    # Rule 4: proportion of dark modules in 5% deviations from 50%
    dark_count = sum(sum(row) for row in mat)
    pct = (dark_count * 100) // (n * n)
    prev_5 = (pct // 5) * 5
    next_5 = prev_5 + 5
    score += min(abs(prev_5 - 50) // 5, abs(next_5 - 50) // 5) * 10
    return score


@lru_cache(maxsize=64)
def _encode_qr_cached(payload: bytes, force_mask: int | None) -> QRCodeMatrix:
    version = select_qr_version(len(payload))
    data_cw = _encode_data_codewords(payload, version)
    interleaved = _interleave_codewords(data_cw, version)
    base, is_func = _build_base_matrix(version)
    _place_data_bits(base, is_func, interleaved, version)

    if force_mask is not None:
        chosen_mask = force_mask
        chosen_mat = _apply_mask(base, is_func, force_mask)
    else:
        best_mask = 0
        best_mat = _apply_mask(base, is_func, 0)
        best_score = _penalty_score(best_mat)
        for mask_id in range(1, 8):
            cand = _apply_mask(base, is_func, mask_id)
            cand_score = _penalty_score(cand)
            if cand_score < best_score:
                best_score = cand_score
                best_mask = mask_id
                best_mat = cand
        chosen_mask = best_mask
        chosen_mat = best_mat

    modules = tuple(tuple(bool(cell) for cell in row) for row in chosen_mat)
    return QRCodeMatrix(
        version=version,
        size=len(chosen_mat),
        mask=chosen_mask,
        modules=modules,
    )


def encode_qr(data: str | bytes, *, force_mask: int | None = None) -> QRCodeMatrix:
    """Encode ``data`` (UTF-8 str or raw bytes) into an ISO/IEC 18004 EC-M QR matrix."""
    payload = _to_bytes(data)
    if force_mask is not None and not (0 <= force_mask <= 7):
        raise ValueError(f"force_mask must be in 0..7, got {force_mask!r}")
    return _encode_qr_cached(payload, force_mask)


def qr_min_pixel_size(
    data: str | bytes,
    *,
    module_px: int = 2,
    quiet_modules: int = 4,
) -> int:
    """Fast O(1) pixel dimension estimate for ``layout.py`` without building the QR matrix."""
    if module_px <= 0:
        raise ValueError(f"module_px must be positive, got {module_px}")
    if quiet_modules < 0:
        raise ValueError(f"quiet_modules must be non-negative, got {quiet_modules}")
    payload = _to_bytes(data)
    version = select_qr_version(len(payload))
    size = 4 * version + 17
    return (size + 2 * quiet_modules) * module_px


def render_qr_image(
    data: str | bytes,
    *,
    module_px: int = 4,
    quiet_modules: int = 4,
    fg_index: int = 0,
    bg_index: int = 1,
    palette: Sequence[int] | None = None,
) -> Image.Image:
    """Render a standalone crisp ``'P'``-mode QR image with exact Spectra 6 18-byte palette."""
    if module_px <= 0:
        raise ValueError(f"module_px must be positive, got {module_px}")
    if quiet_modules < 0:
        raise ValueError(f"quiet_modules must be non-negative, got {quiet_modules}")

    qr = encode_qr(data)
    total_px = (qr.size + 2 * quiet_modules) * module_px
    img = Image.new("P", (total_px, total_px), color=int(bg_index))
    img.putpalette(list(palette) if palette is not None else DESATURATED_PALETTE_FLAT)
    draw_qr_in_rect(
        img,
        (0, 0, total_px, total_px),
        data,
        fg=int(fg_index),
        bg=int(bg_index),
        quiet_modules=quiet_modules,
    )
    return img


def draw_qr_in_rect(
    img: Image.Image,
    rect: tuple[int, int, int, int],
    data: str | bytes,
    *,
    fg: int | tuple[int, int, int] = 0,
    bg: int | tuple[int, int, int] = 1,
    quiet_modules: int = 4,
) -> QRDrawResult:
    """Draw a crisp integer-module QR code centered strictly inside ``rect = (x, y, w, h)``."""
    x, y, w, h = rect
    qr = encode_qr(data)
    size = qr.size

    if w <= 0 or h <= 0:
        return QRDrawResult(
            version=qr.version,
            size=size,
            module_px=0,
            quiet_modules=0,
            drawn_rect=(x, y, 0, 0),
            fits=False,
            truncated=True,
        )

    draw = ImageDraw.Draw(img)
    available = min(w, h)
    full_modules = size + 2 * max(0, quiet_modules)

    if available >= full_modules:
        module_px = available // full_modules
        eff_quiet = max(0, quiet_modules)
        fits = True
        truncated = False
    elif available >= size:
        module_px = 1
        eff_quiet = (available - size) // 2
        fits = False
        truncated = True
    else:
        # Box is smaller than 1px/module: draw a safe crisp framed placeholder inside rect.
        if w >= 4 and h >= 4:
            draw.rectangle((x, y, x + w - 1, y + h - 1), fill=bg, outline=fg, width=1)
        elif w >= 1 and h >= 1:
            draw.rectangle((x, y, x + w - 1, y + h - 1), fill=bg)
        return QRDrawResult(
            version=qr.version,
            size=size,
            module_px=0,
            quiet_modules=0,
            drawn_rect=(x, y, w, h),
            fits=False,
            truncated=True,
        )

    qr_px = (size + 2 * eff_quiet) * module_px
    ox = x + (w - qr_px) // 2
    oy = y + (h - qr_px) // 2

    # Inclusive bottom-right (-1) guarantees zero off-by-one module bloat!
    draw.rectangle((ox, oy, ox + qr_px - 1, oy + qr_px - 1), fill=bg)

    base_x = ox + eff_quiet * module_px
    base_y = oy + eff_quiet * module_px
    for r, row in enumerate(qr.modules):
        ry0 = base_y + r * module_px
        ry1 = ry0 + module_px - 1
        for c, dark in enumerate(row):
            if dark:
                rx0 = base_x + c * module_px
                draw.rectangle((rx0, ry0, rx0 + module_px - 1, ry1), fill=fg)

    return QRDrawResult(
        version=qr.version,
        size=size,
        module_px=module_px,
        quiet_modules=eff_quiet,
        drawn_rect=(ox, oy, qr_px, qr_px),
        fits=fits,
        truncated=truncated,
    )
