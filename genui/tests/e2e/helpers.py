"""Shared opaque-box E2E test helpers for Wall-E / genui.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
Uses Python stdlib + Pillow (warning-free Pillow 13 APIs) + optional
system ``libzbar.so.0`` / ``libqrencode.so.4`` via ``ctypes``.
"""

from __future__ import annotations

import ast
import contextlib
import ctypes
import hashlib
import json
import math
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops

# ---------------------------------------------------------------------------
# Path & Hardware / Schema Constants (exact contracts from PROJECT.md)
# ---------------------------------------------------------------------------

E2E_DIR: Path = Path(__file__).resolve().parent
GENUI_ROOT: Path = E2E_DIR.parent.parent
GENUI_SRC: Path = GENUI_ROOT / "src"
REPO_ROOT: Path = GENUI_ROOT.parent

DEFAULT_PYTHON_BIN: str = "/opt/pyenv/versions/3.12.16/bin/python"

# Spectra 6 exact 6-ink DESATURATED_PALETTE in index order 0..5 (inky_e673.py)
DESATURATED_PALETTE: tuple[tuple[int, int, int], ...] = (
    (0, 0, 0),  # 0: BLACK
    (255, 255, 255),  # 1: WHITE
    (255, 255, 0),  # 2: YELLOW
    (255, 0, 0),  # 3: RED
    (0, 0, 255),  # 4: BLUE  (remapped to hw code 5 by inky_e673)
    (0, 255, 0),  # 5: GREEN (remapped to hw code 6 by inky_e673)
)
DESATURATED_PALETTE_SET: frozenset[tuple[int, int, int]] = frozenset(DESATURATED_PALETTE)

# Calibrated reflective Spectra 6 daylight preview RGB targets (PROJECT.md:62)
PREVIEW_PALETTE: dict[str, tuple[int, int, int]] = {
    "black": (27, 27, 29),  # #1B1B1D
    "white": (242, 241, 234),  # #F2F1EA
    "yellow": (223, 200, 60),  # #DFC83C
    "red": (168, 50, 50),  # #A83232
    "blue": (47, 74, 125),  # #2F4A7D
    "green": (47, 107, 72),  # #2F6B48
}
PREVIEW_PALETTE_SET: frozenset[tuple[int, int, int]] = frozenset(PREVIEW_PALETTE.values())

DISPLAY_PROFILES: dict[str, tuple[int, int]] = {
    "inky-7.3": (800, 480),
    "inky-5.7": (600, 448),
    "inky-4.0": (600, 400),
    "inky-13.3": (1600, 1200),
}

ALL_MODES: tuple[str, ...] = (
    "weather",
    "morning_brief",
    "focus_hud",
    "paperzine",
    "commute_glance",
    "auto",
    "prompt",
)

AMBIENT_MODES: tuple[str, ...] = (
    "auto",
    "weather",
    "morning_brief",
    "focus_hud",
    "paperzine",
    "commute_glance",
)

ALL_FIXTURES: tuple[str, ...] = (
    "weather_sunny",
    "weather_storm",
    "morning_busy",
    "focus_deep_work",
    "paperzine_space",
    "commute_rainy",
)

CONTAINER_TYPES: frozenset[str] = frozenset({"column", "row", "grid", "card"})
EDITORIAL_TYPES: frozenset[str] = frozenset(
    {"header", "text", "badge", "banner", "quote", "divider"}
)
DATAVIZ_TYPES: frozenset[str] = frozenset(
    {
        "kpi_metric",
        "weather_hero",
        "sparkline",
        "bar_chart",
        "progress_bar",
        "checklist",
        "timeline",
        "key_value_list",
        "qr_code",
    }
)
ALL_COMPONENT_TYPES: frozenset[str] = CONTAINER_TYPES | EDITORIAL_TYPES | DATAVIZ_TYPES

WEATHER_ICONS: tuple[str, ...] = (
    "sun",
    "partly_cloudy",
    "cloud",
    "fog",
    "drizzle",
    "rain",
    "heavy_rain",
    "snow",
    "thunderstorm",
    "wind",
    "moon_clear",
)

UI_ICONS: tuple[str, ...] = (
    "alert",
    "check",
    "clock",
    "calendar",
    "umbrella",
    "coffee",
    "bolt",
    "compass",
    "book",
    "train",
    "bike",
    "flame",
    "spark",
    "wifi",
    "pin",
)

ALL_ICONS: tuple[str, ...] = UI_ICONS + WEATHER_ICONS

COLOR_TOKENS: tuple[str, ...] = (
    "black",
    "white",
    "red",
    "yellow",
    "blue",
    "green",
    "accent",
    "muted",
)

THEME_STYLES: tuple[str, ...] = ("editorial", "swiss_grid", "poster")

GEMINI_FORBIDDEN_SCHEMA_KEYWORDS: frozenset[str] = frozenset(
    {
        "minLength",
        "maxLength",
        "minProperties",
        "maxProperties",
        "uniqueItems",
        "contains",
        "allOf",
    }
)

IMMUTABLE_PROJECT1_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "wall_e.service",
    "sounds/activate.wav",
    "sounds/fail.wav",
    "sounds/processing.wav",
    "sounds/success.wav",
    "sounds/tada.wav",
)

IMMUTABLE_PROJECT1_SHA256: dict[str, str] = {
    "pyproject.toml": "a8ee2ccbd23e0c5c632256affbaa81ea8657028206af0228b793a941305a861f",
    "uv.lock": "7d8aaaf331634ea12b63def91f2c88dcf987ab14f36cfde208331ef0722cfeeb",
    ".python-version": "a876e0b10411037a012498b9fe18d9bc1df32ed8b722a13564dc944ddcfd9135",
    "wall_e.service": "036fb364d71cbbe12ce5d60b1782c65e1a71612f7b62f6d8665c10d13d087e98",
    "sounds/activate.wav": "2dda4ea0883b6f746a913a6dcbea9cf776a2f789044ebd8f3aae40d172c96723",
    "sounds/fail.wav": "04342f4e5443f2b37d01e2ea24b535e86a1a039b71a655482d1d95752ea77b6f",
    "sounds/processing.wav": "037a08457ce18e75c36e530ad63f68ef6d4ae091d5c22d701cf2934bee5f23d1",
    "sounds/success.wav": "46f0a0a5b23e1412fac2259dad4ae21bbe5d951786119c204fbfc8f5967ec859",
    "sounds/tada.wav": "e59c24c71905ab57f1a71af3a8a705e8ba5411284be3f43a9964713d7ce617bf",
}

DEFAULT_STRIP_ENV: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "GEMINI_RAW_API_KEY",
    "GOOGLE_API_KEY",
)


def sha256_file(path: Path | str) -> str:
    """Compute hex SHA-256 digest of a file."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Subprocess CLI Runner
# ---------------------------------------------------------------------------


def resolve_python_bin() -> str:
    """Return the canonical Python 3.12.16 interpreter for CLI subprocesses."""
    override = os.environ.get("GENUI_TEST_PYTHON")
    if override:
        return override
    if os.path.isfile(DEFAULT_PYTHON_BIN) and os.access(DEFAULT_PYTHON_BIN, os.X_OK):
        return DEFAULT_PYTHON_BIN
    return sys.executable


def build_isolated_env(
    *,
    env_overrides: Mapping[str, str | None] | None = None,
    strip_env: Sequence[str] = DEFAULT_STRIP_ENV,
) -> dict[str, str]:
    """Construct an isolated environment with GENUI_SRC on PYTHONPATH."""
    env = dict(os.environ)
    for key in strip_env:
        env.pop(key, None)
    for key in list(env.keys()):
        if key.startswith("GENUI_") and key != "GENUI_TEST_PYTHON":
            env.pop(key, None)

    if env_overrides:
        for key, value in env_overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = str(value)

    existing_pp = env.get("PYTHONPATH", "")
    parts = [p for p in existing_pp.split(os.pathsep) if p]
    src_str = str(GENUI_SRC)
    if src_str not in parts:
        parts.insert(0, src_str)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("PYENV_VERSION", "3.12.16")
    return env


@dataclass(frozen=True)
class CLIResult:
    """Captured result from a subprocess CLI execution."""

    returncode: int
    stdout: str
    stderr: str
    cmd: list[str]
    duration_s: float

    def _format_failure(self, detail: str, context: str = "") -> str:
        prefix = f"[{context}] " if context else ""
        return (
            f"{prefix}{detail}\n"
            f"  cmd: {self.cmd}\n"
            f"  returncode: {self.returncode} (duration={self.duration_s:.2f}s)\n"
            f"  stdout (tail):\n{self.stdout[-1500:]}\n"
            f"  stderr (tail):\n{self.stderr[-1500:]}"
        )

    def json_stdout(self) -> Any:
        """Parse stdout as JSON with clear diagnostics on failure."""
        raw = self.stdout.strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AssertionError(self._format_failure(f"stdout is not valid JSON: {exc}")) from exc

    def assert_ok(self, context: str = "") -> CLIResult:
        """Assert exit code 0."""
        if self.returncode != 0:
            raise AssertionError(
                self._format_failure(f"expected exit 0, got {self.returncode}", context)
            )
        return self

    def assert_exit(
        self,
        expected: int | tuple[int, ...],
        context: str = "",
    ) -> CLIResult:
        """Assert exit code matches expected integer or tuple of allowed codes."""
        allowed = (expected,) if isinstance(expected, int) else tuple(expected)
        if self.returncode not in allowed:
            raise AssertionError(
                self._format_failure(
                    f"expected exit in {allowed}, got {self.returncode}",
                    context,
                )
            )
        return self


def run_genui_cli(
    args: Sequence[str | os.PathLike[str]],
    *,
    env_overrides: Mapping[str, str | None] | None = None,
    strip_env: Sequence[str] = DEFAULT_STRIP_ENV,
    cwd: Path | None = None,
    timeout: float = 30.0,
) -> CLIResult:
    """Invoke ``python -m genui <args...>`` in an isolated subprocess."""
    cmd = [resolve_python_bin(), "-m", "genui", *(str(a) for a in args)]
    env = build_isolated_env(env_overrides=env_overrides, strip_env=strip_env)
    start = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd or REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - start
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        try:
            out, err = proc.communicate(timeout=5.0)
        except subprocess.TimeoutExpired:
            out = (
                exc.stdout.decode("utf-8", errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            err = (
                exc.stderr.decode("utf-8", errors="replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
        raise AssertionError(
            f"CLI timed out after {elapsed:.2f}s (limit={timeout}s)\n"
            f"  cmd: {cmd}\n"
            f"  partial stdout:\n{out[-1500:]}\n"
            f"  partial stderr:\n{err[-1500:]}"
        ) from exc

    return CLIResult(
        returncode=proc.returncode,
        stdout=stdout,
        stderr=stderr,
        cmd=cmd,
        duration_s=time.monotonic() - start,
    )


# ---------------------------------------------------------------------------
# Artifact Verifiers (Pillow 13 warning-free APIs)
# ---------------------------------------------------------------------------


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def assert_valid_hw_png(
    path: Path | str,
    expected_size: tuple[int, int],
    *,
    min_colors: int = 2,
) -> dict[str, Any]:
    """Verify exact 6-color P-mode DESATURATED_PALETTE hardware PNG invariant."""
    p = Path(path)
    assert p.is_file() and p.stat().st_size > 0, f"HW PNG missing or empty: {p}"

    with Image.open(p) as img:
        assert img.format == "PNG", f"Expected PNG format, got {img.format!r} ({p})"
        assert img.size == tuple(expected_size), (
            f"Expected HW PNG size {tuple(expected_size)}, got {img.size} ({p})"
        )
        assert img.mode == "P", f"Expected HW PNG mode 'P', got {img.mode!r} ({p})"
        img.load()

        palette = img.getpalette()
        assert palette is not None and len(palette) >= 18, (
            f"HW PNG palette missing or too short: len={0 if palette is None else len(palette)}"
        )
        first_six = [(palette[3 * i], palette[3 * i + 1], palette[3 * i + 2]) for i in range(6)]
        assert first_six == list(DESATURATED_PALETTE), (
            f"HW PNG first 6 palette RGBs {first_six} != "
            f"DESATURATED_PALETTE {list(DESATURATED_PALETTE)}"
        )

        # Exact inky_e673 zero-dither fast-path condition:
        # len(img.palette.colors) == 6 with exact 6 unique DESATURATED_PALETTE RGB tuples.
        assert img.palette is not None, "HW PNG img.palette is None"
        palette_colors = img.palette.colors
        assert len(palette_colors) == 6, (
            f"Expected len(img.palette.colors) == 6 for inky_e673 Dither.NONE fast path, "
            f"got {len(palette_colors)} ({list(palette_colors.keys())[:10]})"
        )
        assert set(palette_colors.keys()) == DESATURATED_PALETTE_SET, (
            f"HW PNG palette color set mismatch: {set(palette_colors.keys())}"
        )

        raw = img.tobytes()
        used = set(raw)
        invalid_indices = used - {0, 1, 2, 3, 4, 5}
        assert not invalid_indices, (
            f"HW PNG contains out-of-range palette indices: {sorted(invalid_indices)}"
        )
        assert len(used) >= min_colors, (
            f"HW PNG appears blank: used indices {sorted(used)} (< min_colors={min_colors})"
        )
        return {
            "size": img.size,
            "used_indices": sorted(used),
            "pixel_count": len(raw),
        }


def assert_valid_preview_png(
    path: Path | str,
    expected_size: tuple[int, int],
    *,
    min_colors: int = 2,
    tolerance: int = 0,
) -> dict[str, Any]:
    """Verify calibrated daylight Spectra 6 RGB preview PNG."""
    p = Path(path)
    assert p.is_file() and p.stat().st_size > 0, f"Preview PNG missing or empty: {p}"

    with Image.open(p) as img:
        assert img.format == "PNG", f"Expected PNG format, got {img.format!r} ({p})"
        assert img.size == tuple(expected_size), (
            f"Expected preview PNG size {tuple(expected_size)}, got {img.size} ({p})"
        )
        assert img.mode == "RGB", f"Expected preview PNG mode 'RGB', got {img.mode!r} ({p})"
        img.load()

        colors = img.getcolors(maxcolors=4096)
        assert colors is not None, (
            f"Preview PNG has >4096 unique colors (uncalibrated anti-aliased noise): {p}"
        )
        assert len(colors) >= min_colors, (
            f"Preview PNG appears blank: only {len(colors)} unique color(s) (< {min_colors})"
        )

        unique_rgbs = [rgb for _, rgb in colors]
        for rgb in unique_rgbs:
            dist = min(
                max(abs(rgb[0] - ref[0]), abs(rgb[1] - ref[1]), abs(rgb[2] - ref[2]))
                for ref in PREVIEW_PALETTE_SET
            )
            assert dist <= tolerance, (
                f"Preview PNG pixel color {rgb} exceeds tolerance={tolerance} from "
                f"calibrated PREVIEW_PALETTE {sorted(PREVIEW_PALETTE_SET)}"
            )

        assert any(rgb not in DESATURATED_PALETTE_SET for rgb in unique_rgbs), (
            f"Preview PNG uses only raw DESATURATED_PALETTE colors {unique_rgbs} "
            "(likely uncalibrated hw.convert('RGB'))"
        )
        return {
            "size": img.size,
            "unique_colors": unique_rgbs,
            "color_count": len(unique_rgbs),
        }


def assert_valid_debug_png(
    path: Path | str,
    expected_size: tuple[int, int],
    *,
    preview_path: Path | str | None = None,
    min_diff_pixels: int = 20,
) -> dict[str, Any]:
    """Verify debug wireframe overlay PNG (and pixel diff vs preview if given)."""
    p = Path(path)
    assert p.is_file() and p.stat().st_size > 0, f"Debug PNG missing or empty: {p}"

    with Image.open(p) as img:
        assert img.format == "PNG", f"Expected PNG format, got {img.format!r} ({p})"
        assert img.size == tuple(expected_size), (
            f"Expected debug PNG size {tuple(expected_size)}, got {img.size} ({p})"
        )
        assert img.mode in ("RGB", "RGBA"), (
            f"Expected debug PNG mode 'RGB' or 'RGBA', got {img.mode!r} ({p})"
        )
        img.load()
        rgb_img = img.convert("RGB")
        colors = rgb_img.getcolors(maxcolors=4096)
        if colors is not None:
            assert len(colors) >= 2, f"Debug PNG appears blank (only {len(colors)} color)"

        changed_pixels: int | None = None
        if preview_path is not None:
            with Image.open(preview_path) as prev:
                assert prev.size == img.size, (
                    f"Debug PNG size {img.size} != preview PNG size {prev.size}"
                )
                diff = ImageChops.difference(rgb_img, prev.convert("RGB"))
                assert diff.getbbox() is not None, (
                    "Debug PNG is pixel-identical to preview PNG (no wireframe drawn)"
                )
                r_band, g_band, b_band = diff.split()
                max_diff = ImageChops.lighter(ImageChops.lighter(r_band, g_band), b_band)
                changed_pixels = sum(max_diff.histogram()[1:])
                assert changed_pixels >= min_diff_pixels, (
                    f"Debug PNG differs from preview by only {changed_pixels} pixels "
                    f"(< min_diff_pixels={min_diff_pixels})"
                )

        return {
            "size": img.size,
            "mode": img.mode,
            "changed_pixels": changed_pixels,
        }


def _rects_overlap(a: Mapping[str, int], b: Mapping[str, int]) -> bool:
    if a["w"] <= 0 or a["h"] <= 0 or b["w"] <= 0 or b["h"] <= 0:
        return False
    return (
        a["x"] < b["x"] + b["w"]
        and b["x"] < a["x"] + a["w"]
        and a["y"] < b["y"] + b["h"]
        and b["y"] < a["y"] + a["h"]
    )


def _rect_contains(parent: Mapping[str, int], child: Mapping[str, int]) -> bool:
    return (
        child["x"] >= parent["x"]
        and child["y"] >= parent["y"]
        and child["x"] + child["w"] <= parent["x"] + parent["w"]
        and child["y"] + child["h"] <= parent["y"] + parent["h"]
    )


def assert_valid_layout_trace(
    trace_dict: Mapping[str, Any],
    expected_profile: str | None,
    expected_size: tuple[int, int],
    *,
    doc_dict: Mapping[str, Any] | None = None,
    check_leaf_non_overlap: bool = True,
) -> dict[str, Any]:
    """Validate layout_trace.json schema, canvas bounds, containment, and non-overlap."""
    required_keys = {
        "profile",
        "canvas_width",
        "canvas_height",
        "node_count",
        "truncated_count",
        "utilization_pct",
        "nodes",
        "warnings",
    }
    missing = required_keys - set(trace_dict.keys())
    assert not missing, f"layout_trace missing required keys: {sorted(missing)}"

    if expected_profile is not None:
        assert trace_dict["profile"] == expected_profile, (
            f"Expected profile {expected_profile!r}, got {trace_dict['profile']!r}"
        )

    cw = trace_dict["canvas_width"]
    ch = trace_dict["canvas_height"]
    assert _is_strict_int(cw) and _is_strict_int(ch), (
        f"canvas_width/height must be ints, got ({cw!r}, {ch!r})"
    )
    assert (cw, ch) == tuple(expected_size), (
        f"Expected canvas size {tuple(expected_size)}, got ({cw}, {ch})"
    )

    nodes = trace_dict["nodes"]
    nodes_len = len(nodes) if isinstance(nodes, list) else "N/A"
    assert isinstance(nodes, list) and len(nodes) >= 1, (
        f"Expected non-empty list for nodes, got {type(nodes).__name__} len={nodes_len}"
    )
    node_count = trace_dict["node_count"]
    assert _is_strict_int(node_count) and node_count == len(nodes), (
        f"node_count ({node_count!r}) != len(nodes) ({len(nodes)})"
    )

    truncated_count = trace_dict["truncated_count"]
    assert _is_strict_int(truncated_count), f"truncated_count must be int, got {truncated_count!r}"

    util = trace_dict["utilization_pct"]
    assert isinstance(util, (int, float)) and not isinstance(util, bool), (
        f"utilization_pct must be numeric, got {util!r}"
    )
    assert math.isfinite(float(util)) and 0.0 <= float(util) <= 100.0, (
        f"utilization_pct out of [0, 100]: {util!r}"
    )

    warnings = trace_dict["warnings"]
    assert isinstance(warnings, list), f"warnings must be list, got {type(warnings).__name__}"
    for idx, warn in enumerate(warnings):
        assert isinstance(warn, Mapping), f"warnings[{idx}] must be dict"
        for field in ("node_id", "kind", "message"):
            assert isinstance(warn.get(field), str), (
                f"warnings[{idx}].{field} must be str, got {warn.get(field)!r}"
            )

    nodes_by_id: dict[str, Mapping[str, Any]] = {}
    actual_truncated = 0
    for idx, node in enumerate(nodes):
        assert isinstance(node, Mapping), f"nodes[{idx}] must be dict"
        nid = node.get("id")
        ntype = node.get("type")
        rect = node.get("rect")
        assert isinstance(nid, str) and nid, f"nodes[{idx}].id invalid: {nid!r}"
        assert nid not in nodes_by_id, f"Duplicate node id in layout_trace: {nid!r}"
        assert isinstance(ntype, str) and ntype, f"nodes[{idx}].type invalid: {ntype!r}"
        assert "truncated" in node and isinstance(node["truncated"], bool), (
            f"Node {nid!r} truncated must be bool, got {node.get('truncated')!r}"
        )
        if node["truncated"]:
            actual_truncated += 1
        if "font_size" in node:
            fs = node["font_size"]
            assert fs is None or _is_strict_int(fs), (
                f"Node {nid!r} font_size must be int or None, got {fs!r}"
            )
        assert isinstance(rect, Mapping), f"nodes[{idx}].rect must be dict"
        for coord in ("x", "y", "w", "h"):
            val = rect.get(coord)
            assert _is_strict_int(val), f"Node {nid!r} rect.{coord} must be int, got {val!r}"
        x, y, w, h = rect["x"], rect["y"], rect["w"], rect["h"]
        assert w >= 0 and h >= 0, f"Node {nid!r} has negative dimension: {rect}"
        assert x >= 0 and y >= 0, f"Node {nid!r} has negative origin: {rect}"
        assert x + w <= cw and y + h <= ch, f"Node {nid!r} exceeds canvas ({cw}x{ch}): {rect}"
        nodes_by_id[nid] = node

    assert truncated_count == actual_truncated, (
        f"truncated_count ({truncated_count!r}) != actual truncated nodes ({actual_truncated})"
    )

    assert any(n["rect"]["w"] > 0 and n["rect"]["h"] > 0 for n in nodes_by_id.values()), (
        "layout_trace has no nodes with positive area (all rects collapsed to zero area)"
    )

    if check_leaf_non_overlap:
        leaves = [
            n
            for n in nodes
            if n["type"] not in CONTAINER_TYPES and n["rect"]["w"] > 0 and n["rect"]["h"] > 0
        ]
        for i in range(len(leaves)):
            for j in range(i + 1, len(leaves)):
                a, b = leaves[i], leaves[j]
                assert not _rects_overlap(a["rect"], b["rect"]), (
                    f"Leaf nodes overlap: {a['id']} {a['rect']} vs {b['id']} {b['rect']}"
                )

    if doc_dict is not None:
        comps = doc_dict.get("components", [])
        doc_comp_ids = {
            comp["id"]
            for comp in comps
            if isinstance(comp, Mapping) and isinstance(comp.get("id"), str)
        }
        root_id = doc_dict.get("root_id")
        assert isinstance(root_id, str) and root_id in nodes_by_id, (
            f"Document root_id {root_id!r} missing from layout_trace nodes "
            f"(present: {sorted(nodes_by_id.keys())})"
        )
        root_rect = nodes_by_id[root_id]["rect"]
        assert root_rect["w"] > 0 and root_rect["h"] > 0, (
            f"Document root_id {root_id!r} has zero-area rect: {root_rect}"
        )
        unknown_node_ids = sorted(set(nodes_by_id.keys()) - doc_comp_ids)
        assert not unknown_node_ids, (
            f"layout_trace contains node IDs not present in doc_dict['components']: "
            f"{unknown_node_ids}"
        )

        for comp in comps:
            if not isinstance(comp, Mapping):
                continue
            children = comp.get("children")
            cid = comp.get("id")
            if not isinstance(children, list) or cid not in nodes_by_id:
                continue
            parent_rect = nodes_by_id[cid]["rect"]
            laid_out_children = [
                nodes_by_id[ch_id]
                for ch_id in children
                if ch_id in nodes_by_id
                and nodes_by_id[ch_id]["rect"]["w"] > 0
                and nodes_by_id[ch_id]["rect"]["h"] > 0
            ]
            for child in laid_out_children:
                assert _rect_contains(parent_rect, child["rect"]), (
                    f"Child {child['id']!r} {child['rect']} escapes parent {cid!r} {parent_rect}"
                )
            for i in range(len(laid_out_children)):
                for j in range(i + 1, len(laid_out_children)):
                    a, b = laid_out_children[i], laid_out_children[j]
                    assert not _rects_overlap(a["rect"], b["rect"]), (
                        f"Sibling nodes under {cid!r} overlap: "
                        f"{a['id']} {a['rect']} vs {b['id']} {b['rect']}"
                    )

    return {
        "node_count": node_count,
        "truncated_count": truncated_count,
        "warning_count": len(warnings),
        "nodes_by_id": nodes_by_id,
    }


def assert_valid_render_artifacts(
    out_dir: Path | str,
    *,
    expected_profile: str | None = "inky-7.3",
    expected_size: tuple[int, int] = (800, 480),
    expect_debug: bool = False,
) -> dict[str, Any]:
    """Verify the full FileSimulatorBackend artifact set on disk."""
    out = Path(out_dir)
    doc_path = out / "ui_document.json"
    trace_path = out / "layout_trace.json"
    hw_path = out / "frame_hw.png"
    preview_path = out / "frame_preview.png"
    debug_path = out / "frame_debug.png"

    assert doc_path.is_file(), f"Missing ui_document.json in {out}"
    assert trace_path.is_file(), f"Missing layout_trace.json in {out}"

    doc = json.loads(doc_path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict), "ui_document.json must be a JSON object"
    for key in ("schema_version", "mode", "title", "root_id", "components"):
        assert key in doc, f"ui_document.json missing key {key!r}"
    assert doc["schema_version"] == "1.0"
    assert isinstance(doc["components"], list) and len(doc["components"]) >= 1

    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    trace_info = assert_valid_layout_trace(
        trace,
        expected_profile=expected_profile,
        expected_size=expected_size,
        doc_dict=doc,
    )
    hw_info = assert_valid_hw_png(hw_path, expected_size)
    preview_info = assert_valid_preview_png(preview_path, expected_size)

    debug_info: dict[str, Any] | None = None
    if expect_debug:
        debug_info = assert_valid_debug_png(
            debug_path,
            expected_size,
            preview_path=preview_path,
        )

    return {
        "document": doc,
        "trace": trace,
        "trace_info": trace_info,
        "hw": hw_info,
        "preview": preview_info,
        "debug": debug_info,
    }


def assert_images_180_rotated(path_0: Path | str, path_180: Path | str) -> None:
    """Assert two images are exact 180-degree pixel rotations of each other."""
    with Image.open(path_0) as img0, Image.open(path_180) as img180:
        assert img0.size == img180.size, f"Size mismatch: {img0.size} vs {img180.size}"
        assert img0.mode == img180.mode, f"Mode mismatch: {img0.mode} vs {img180.mode}"
        rotated = img0.rotate(180)
        assert rotated.tobytes() == img180.tobytes(), (
            f"Image {path_180} is not an exact 180-degree rotation of {path_0}"
        )


# ---------------------------------------------------------------------------
# QR Code Verification (ISO 18004 Pure-Python + Optional libzbar.so.0)
# ---------------------------------------------------------------------------


def decode_qr_with_libzbar(img: Image.Image) -> list[str] | None:
    """Decode QR payloads from a PIL Image via system ``libzbar.so.0``.

    Restricts scanning to ``ZBAR_QRCODE`` (64) only and retries once with
    inverted grayscale so light-on-dark QR codes decode reliably.

    Returns a list of decoded UTF-8 strings (possibly empty if no QR decoded),
    or ``None`` if ``libzbar.so.0`` is unavailable on this host.
    """
    try:
        libzbar = ctypes.CDLL("libzbar.so.0")
    except OSError:
        return None

    gray = img.convert("L")
    width, height = gray.size
    if width <= 0 or height <= 0:
        return []

    libzbar.zbar_image_scanner_create.argtypes = []
    libzbar.zbar_image_scanner_create.restype = ctypes.c_void_p
    libzbar.zbar_image_scanner_destroy.argtypes = [ctypes.c_void_p]
    libzbar.zbar_image_scanner_destroy.restype = None
    libzbar.zbar_image_scanner_set_config.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    libzbar.zbar_image_scanner_set_config.restype = ctypes.c_int

    libzbar.zbar_image_create.argtypes = []
    libzbar.zbar_image_create.restype = ctypes.c_void_p
    libzbar.zbar_image_destroy.argtypes = [ctypes.c_void_p]
    libzbar.zbar_image_destroy.restype = None
    libzbar.zbar_image_set_format.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    libzbar.zbar_image_set_format.restype = None
    libzbar.zbar_image_set_size.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
    ]
    libzbar.zbar_image_set_size.restype = None
    libzbar.zbar_image_set_data.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    libzbar.zbar_image_set_data.restype = None

    libzbar.zbar_scan_image.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    libzbar.zbar_scan_image.restype = ctypes.c_int
    libzbar.zbar_image_first_symbol.argtypes = [ctypes.c_void_p]
    libzbar.zbar_image_first_symbol.restype = ctypes.c_void_p
    libzbar.zbar_symbol_next.argtypes = [ctypes.c_void_p]
    libzbar.zbar_symbol_next.restype = ctypes.c_void_p
    libzbar.zbar_symbol_get_data.argtypes = [ctypes.c_void_p]
    libzbar.zbar_symbol_get_data.restype = ctypes.c_char_p

    fourcc_y800 = int.from_bytes(b"Y800", "little")
    scanner = libzbar.zbar_image_scanner_create()
    if not scanner:
        return None

    def _scan_raw(raw_bytes: bytes) -> list[str]:
        zimg = libzbar.zbar_image_create()
        if not zimg:
            return []
        try:
            buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
            libzbar.zbar_image_set_format(zimg, fourcc_y800)
            libzbar.zbar_image_set_size(zimg, width, height)
            libzbar.zbar_image_set_data(zimg, ctypes.addressof(buf), len(raw_bytes), None)
            libzbar.zbar_scan_image(scanner, zimg)

            decoded: list[str] = []
            sym = libzbar.zbar_image_first_symbol(zimg)
            while sym:
                data = libzbar.zbar_symbol_get_data(sym)
                if data is not None:
                    decoded.append(data.decode("utf-8", errors="replace"))
                sym = libzbar.zbar_symbol_next(sym)
            return decoded
        finally:
            libzbar.zbar_image_destroy(zimg)

    try:
        # Disable all symbologies, then enable ZBAR_QRCODE (64) only
        libzbar.zbar_image_scanner_set_config(scanner, 0, 0, 0)
        libzbar.zbar_image_scanner_set_config(scanner, 64, 0, 1)

        raw = gray.tobytes()
        decoded = _scan_raw(raw)
        if not decoded:
            inverted = bytes(255 - b for b in raw)
            decoded = _scan_raw(inverted)
        return decoded
    finally:
        libzbar.zbar_image_scanner_destroy(scanner)


def _rle_ints(seq: Sequence[int]) -> list[tuple[int, int, int]]:
    """Run-length encode an integer sequence as (value, start_index, length)."""
    if not seq:
        return []
    runs: list[tuple[int, int, int]] = []
    cur = seq[0]
    start = 0
    for idx in range(1, len(seq)):
        val = seq[idx]
        if val != cur:
            runs.append((cur, start, idx - start))
            cur = val
            start = idx
    runs.append((cur, start, len(seq) - start))
    return runs


def _unpack_rgb(packed: int) -> tuple[int, int, int]:
    return ((packed >> 16) & 0xFF, (packed >> 8) & 0xFF, packed & 0xFF)


def _crop_image_for_qr(
    img_or_path: Path | str | Image.Image,
    rect: Mapping[str, int] | tuple[int, int, int, int] | None,
) -> Image.Image:
    if isinstance(img_or_path, Image.Image):
        base = img_or_path.convert("RGB")
    else:
        with Image.open(img_or_path) as opened:
            base = opened.convert("RGB")

    if rect is None:
        return base
    if isinstance(rect, Mapping):
        x, y, w, h = int(rect["x"]), int(rect["y"]), int(rect["w"]), int(rect["h"])
    else:
        x, y, w, h = (int(v) for v in rect)
    assert w > 0 and h > 0, f"QR crop rect must have positive size, got {(x, y, w, h)}"
    return base.crop((x, y, x + w, y + h))


def verify_qr_in_image(
    img_or_path: Path | str | Image.Image,
    rect: Mapping[str, int] | tuple[int, int, int, int] | None = None,
    *,
    expected_data: str | None = None,
    min_module_px: int = 2,
    quiet_modules: int = 2,
    check_timing: bool = True,
) -> dict[str, Any]:
    """Verify ISO 18004 QR structure, crisp integer modules, quiet zone, and payload."""
    crop = _crop_image_for_qr(img_or_path, rect)
    width, height = crop.size
    assert width > 0 and height > 0, "QR crop is empty"
    raw_rgb = crop.tobytes()

    # Unpack each row into packed 24-bit RGB ints: (r << 16) | (g << 8) | b
    row_stride = width * 3
    rows: list[list[int]] = []
    for y in range(height):
        row_bytes = raw_rgb[y * row_stride : (y + 1) * row_stride]
        rows.append(
            [
                (r << 16) | (g << 8) | b
                for r, g, b in zip(row_bytes[0::3], row_bytes[1::3], row_bytes[2::3], strict=True)
            ]
        )

    # Cache vertical RGB RLE per column on demand
    col_rle_cache: dict[int, list[tuple[int, int, int]]] = {}

    def get_col_rle(cx: int) -> list[tuple[int, int, int]]:
        if cx not in col_rle_cache:
            col_rle_cache[cx] = _rle_ints([rows[y][cx] for y in range(height)])
        return col_rle_cache[cx]

    # Scan for exact RGB 1:1:3:1:1 horizontal AND vertical finder patterns:
    # (c0, m), (c1, m), (c0, 3m), (c1, m), (c0, m) where c0 != c1.
    finder_hits: Counter[tuple[int, int, int, int, int]] = Counter()
    for y in range(height):
        h_runs = _rle_ints(rows[y])
        for i in range(len(h_runs) - 4):
            c0, x0, r0 = h_runs[i]
            if r0 < min_module_px:
                continue
            c1, _, r1 = h_runs[i + 1]
            c2, x2, r2 = h_runs[i + 2]
            c3, _, r3 = h_runs[i + 3]
            c4, _, r4 = h_runs[i + 4]
            if (
                c0 != c1
                and c0 == c2 == c4
                and c1 == c3
                and r1 == r0
                and r2 == 3 * r0
                and r3 == r0
                and r4 == r0
            ):
                m = r0
                cx = x2 + r2 // 2
                v_runs = get_col_rle(cx)
                for j in range(len(v_runs) - 4):
                    vc0, vy0, vr0 = v_runs[j]
                    if vc0 != c0 or vr0 != m:
                        continue
                    vc1, _, vr1 = v_runs[j + 1]
                    vc2, vy2, vr2 = v_runs[j + 2]
                    vc3, _, vr3 = v_runs[j + 3]
                    vc4, _, vr4 = v_runs[j + 4]
                    if (
                        vc1 == c1
                        and vc2 == c0
                        and vc3 == c1
                        and vc4 == c0
                        and vr1 == m
                        and vr2 == 3 * m
                        and vr3 == m
                        and vr4 == m
                        and vy2 <= y < vy2 + vr2
                    ):
                        finder_hits[(x0, vy0, m, c0, c1)] += 1
                        break

    # Cluster verified finder centers by (m, fg_int, bg_int); each spans >= m center rows
    by_key: dict[tuple[int, int, int], list[tuple[int, int]]] = {}
    for (fx, fy, m, fg_int, bg_int), count in finder_hits.items():
        if count >= m:
            by_key.setdefault((m, fg_int, bg_int), []).append((fx, fy))

    # Select valid 3-corner right-angled square triad sharing the same (m, fg_int, bg_int)
    triad: tuple[int, int, int, int, int, int] | None = None
    for m, fg_int, bg_int in sorted(by_key.keys(), key=lambda k: (-k[0], k[1], k[2])):
        pts = set(by_key[(m, fg_int, bg_int)])
        for fx0, fy0 in sorted(pts):
            for fx1, fy_tr in sorted(pts):
                if fy_tr != fy0 or fx1 <= fx0:
                    continue
                span = fx1 - fx0
                if span % m != 0:
                    continue
                if (fx0, fy0 + span) in pts:
                    n_modules = span // m + 7
                    if n_modules >= 21 and (n_modules - 21) % 4 == 0:
                        triad = (fx0, fy0, m, n_modules, fg_int, bg_int)
                        break
            if triad is not None:
                break
        if triad is not None:
            break

    if triad is None:
        detected_summary = ", ".join(
            f"({k[0]}, {_unpack_rgb(k[1])}, {_unpack_rgb(k[2])}): {v}" for k, v in by_key.items()
        )
        raise AssertionError(
            f"Failed to locate 3 valid ISO 18004 QR finder patterns with "
            f"module_px >= {min_module_px} "
            f"(detected finder candidates by (module_px, fg, bg): {{{detected_summary}}})"
        )

    qr_x0, qr_y0, m, n_modules, fg_int, bg_int = triad
    fg_color = _unpack_rgb(fg_int)
    qr_bg_color = _unpack_rgb(bg_int)
    qr_px = n_modules * m
    assert qr_x0 + qr_px <= width and qr_y0 + qr_px <= height, (
        f"QR matrix ({qr_x0},{qr_y0})+{qr_px}px exceeds crop bounds ({width}x{height})"
    )

    # Crisp integer-module uniformity check: every m x m cell must be 100% uniform
    # and strictly one of {fg_color, qr_bg_color}.
    module_dark: list[list[bool]] = []
    qr_colors: set[tuple[int, int, int]] = set()
    for mr in range(n_modules):
        row_bits: list[bool] = []
        py0 = qr_y0 + mr * m
        for mc in range(n_modules):
            px0 = qr_x0 + mc * m
            cell_int = rows[py0][px0]
            cell_color = _unpack_rgb(cell_int)
            qr_colors.add(cell_color)
            for dy in range(m):
                r_ints = rows[py0 + dy]
                for dx in range(m):
                    px_int = r_ints[px0 + dx]
                    assert px_int == cell_int, (
                        f"Non-uniform QR module at ({mr},{mc}) pixel ({px0 + dx},{py0 + dy}): "
                        f"{_unpack_rgb(px_int)} != {cell_color} "
                        "(antialiasing or dithering detected)"
                    )
            assert cell_int in (fg_int, bg_int), (
                f"QR module at ({mr},{mc}) has unexpected color {cell_color} "
                f"outside finder pair {{{fg_color}, {qr_bg_color}}}"
            )
            row_bits.append(cell_int == fg_int)
        module_dark.append(row_bits)

    assert qr_colors == {fg_color, qr_bg_color}, (
        f"QR matrix should contain exactly 2 crisp colors {{{fg_color}, {qr_bg_color}}}, "
        f"found {len(qr_colors)}: {qr_colors}"
    )

    # Full 7x7 ISO 18004 finder bitmask at all 3 finder corners
    for finder_name, r0, c0 in (
        ("TL", 0, 0),
        ("TR", 0, n_modules - 7),
        ("BL", n_modules - 7, 0),
    ):
        for dr in range(7):
            for dc in range(7):
                expected_dark = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                assert module_dark[r0 + dr][c0 + dc] == expected_dark, (
                    f"ISO 18004 7x7 finder bitmask mismatch in {finder_name} finder "
                    f"at ({r0 + dr},{c0 + dc}): expected dark={expected_dark}, "
                    f"got {module_dark[r0 + dr][c0 + dc]}"
                )

    # 1-module light separators around all 3 finder patterns (must all be False / qr_bg_color)
    separator_coords: list[tuple[str, int, int]] = []
    for idx in range(8):
        separator_coords.append(("TL", 7, idx))
        separator_coords.append(("TL", idx, 7))
        separator_coords.append(("TR", 7, n_modules - 8 + idx))
        separator_coords.append(("TR", idx, n_modules - 8))
        separator_coords.append(("BL", n_modules - 8, idx))
        separator_coords.append(("BL", n_modules - 8 + idx, 7))
    for sep_name, sr, sc in separator_coords:
        assert not module_dark[sr][sc], (
            f"ISO 18004 1-module separator mismatch near {sep_name} finder "
            f"at (row={sr}, col={sc}): expected light (bg), got dark (fg)"
        )

    # Timing patterns (row 6 and col 6 between separators)
    if check_timing:
        for idx in range(8, n_modules - 8):
            expected_dark = (idx % 2) == 0
            assert module_dark[6][idx] == expected_dark, (
                f"Horizontal timing pattern mismatch at (row=6, col={idx}): "
                f"expected dark={expected_dark}, got {module_dark[6][idx]}"
            )
            assert module_dark[idx][6] == expected_dark, (
                f"Vertical timing pattern mismatch at (row={idx}, col=6): "
                f"expected dark={expected_dark}, got {module_dark[idx][6]}"
            )

    # Quiet zone check around all 4 sides using detected qr_bg_color
    qz = quiet_modules * m
    assert qr_x0 >= qz and qr_y0 >= qz, (
        f"Insufficient top/left QR quiet zone: origin=({qr_x0},{qr_y0}), required >= {qz}px"
    )
    assert qr_x0 + qr_px + qz <= width and qr_y0 + qr_px + qz <= height, (
        f"Insufficient bottom/right QR quiet zone: end=({qr_x0 + qr_px},{qr_y0 + qr_px}), "
        f"crop=({width},{height}), required margin >= {qz}px"
    )
    for y in range(qr_y0 - qz, qr_y0 + qr_px + qz):
        row_ints = rows[y]
        for x in range(qr_x0 - qz, qr_x0 + qr_px + qz):
            if qr_x0 <= x < qr_x0 + qr_px and qr_y0 <= y < qr_y0 + qr_px:
                continue
            if row_ints[x] != bg_int:
                raise AssertionError(
                    f"QR quiet-zone intrusion at pixel ({x},{y}): "
                    f"{_unpack_rgb(row_ints[x])} != bg {qr_bg_color}"
                )

    # Optional real payload decoding via libzbar.so.0
    decoded_all = decode_qr_with_libzbar(crop)
    if decoded_all is not None and not decoded_all:
        # Chromatic close-luminance fallback: binarize verified QR + quiet-zone box
        # (fg_color -> black 0, qr_bg_color -> white 255) and retry libzbar decode.
        x_start = qr_x0 - qz
        y_start = qr_y0 - qz
        box_w = qr_px + 2 * qz
        box_h = qr_px + 2 * qz
        bin_buf = bytearray(box_w * box_h)
        out_idx = 0
        for y in range(y_start, y_start + box_h):
            row_ints = rows[y]
            for x in range(x_start, x_start + box_w):
                bin_buf[out_idx] = 0 if row_ints[x] == fg_int else 255
                out_idx += 1
        bin_img = Image.frombytes("L", (box_w, box_h), bytes(bin_buf))
        decoded_all = decode_qr_with_libzbar(bin_img)

    decoded_primary: str | None = None
    if decoded_all is not None:
        if expected_data is not None:
            assert expected_data in decoded_all, (
                f"libzbar QR decode mismatch: expected {expected_data!r}, got {decoded_all!r}"
            )
        decoded_primary = decoded_all[0] if decoded_all else None

    return {
        "module_px": m,
        "modules": n_modules,
        "version": (n_modules - 17) // 4,
        "origin": (qr_x0, qr_y0),
        "fg_color": fg_color,
        "bg_color": qr_bg_color,
        "decoded": decoded_primary,
        "decoded_all": decoded_all,
    }


# ---------------------------------------------------------------------------
# Networking, Ephemeral Ports & Preview Server Handle
# ---------------------------------------------------------------------------


def allocate_free_port() -> int:
    """Allocate an available ephemeral TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass(frozen=True)
class HTTPResult:
    """Response container for stdlib urllib HTTP requests."""

    status: int
    headers: dict[str, str]
    body: bytes
    url: str

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AssertionError(
                f"HTTP {self.status} from {self.url} is not valid JSON: {exc}\n"
                f"body: {self.text()[:500]}"
            ) from exc

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)


def http_request(
    url: str,
    *,
    method: str = "GET",
    json_body: Any = None,
    raw_body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 10.0,
) -> HTTPResult:
    """Perform a localhost-safe stdlib HTTP request (no httpx/requests dependency)."""
    req_headers: dict[str, str] = {}
    if headers:
        req_headers.update(headers)

    data: bytes | None = raw_body
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    # Bypass ambient HTTP_PROXY/HTTPS_PROXY when hitting local test servers
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HTTPResult(
                status=int(resp.status),
                headers=resp_headers,
                body=resp.read(),
                url=url,
            )
    except urllib.error.HTTPError as err:
        err_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        body = err.read() if err.fp is not None else b""
        return HTTPResult(
            status=int(err.code),
            headers=err_headers,
            body=body,
            url=url,
        )


class PreviewServerHandle:
    """Managed subprocess handle for ``python -m genui preview``."""

    def __init__(
        self,
        *,
        extra_args: Sequence[str] = (),
        host: str = "127.0.0.1",
        port: int | None = None,
        env_overrides: Mapping[str, str | None] | None = None,
        log_dir: Path | None = None,
        startup_timeout: float = 15.0,
    ) -> None:
        self.host = host
        self.port = port if port is not None else allocate_free_port()
        self.base_url = f"http://{self.host}:{self.port}"
        self._owns_log_dir = log_dir is None
        self._log_dir = log_dir or Path(tempfile.mkdtemp(prefix="genui_preview_log_"))
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self.stdout_path = self._log_dir / f"preview_{self.port}.stdout.log"
        self.stderr_path = self._log_dir / f"preview_{self.port}.stderr.log"

        self.cmd = [
            resolve_python_bin(),
            "-m",
            "genui",
            "preview",
            "--host",
            self.host,
            "--port",
            str(self.port),
            *(str(a) for a in extra_args),
        ]
        env = build_isolated_env(env_overrides=env_overrides)
        self._stdout_fh = self.stdout_path.open("wb")
        self._stderr_fh = self.stderr_path.open("wb")
        self._closed = False
        self.proc: subprocess.Popen[bytes] | None = None
        try:
            self.proc = subprocess.Popen(
                self.cmd,
                cwd=str(REPO_ROOT),
                env=env,
                stdout=self._stdout_fh,
                stderr=self._stderr_fh,
                start_new_session=True,
            )
            self._wait_until_ready(startup_timeout)
        except Exception:
            self.close()
            raise

    def _wait_until_ready(self, timeout: float) -> None:
        assert self.proc is not None
        deadline = time.monotonic() + timeout
        last_err: str = "no response yet"
        while time.monotonic() < deadline:
            rc = self.proc.poll()
            if rc is not None:
                raise AssertionError(
                    f"Preview server exited prematurely with code {rc}.\n"
                    f"cmd: {self.cmd}\n{self.logs()}"
                )
            try:
                res = self.get("/api/state", timeout=1.5)
                if res.status == 200:
                    return
                last_err = f"HTTP {res.status}: {res.text()[:200]}"
            except Exception as exc:
                last_err = str(exc)
            time.sleep(0.05)

        raise AssertionError(
            f"Preview server failed to become ready at {self.base_url}/api/state "
            f"within {timeout}s (last_err={last_err}).\n"
            f"cmd: {self.cmd}\n{self.logs()}"
        )

    def url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"

    def get(self, path: str, *, timeout: float = 10.0) -> HTTPResult:
        return http_request(self.url(path), method="GET", timeout=timeout)

    def post(
        self,
        path: str,
        *,
        json_body: Any = None,
        raw_body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
    ) -> HTTPResult:
        return http_request(
            self.url(path),
            method="POST",
            json_body=json_body,
            raw_body=raw_body,
            headers=headers,
            timeout=timeout,
        )

    def logs(self) -> str:
        self._stdout_fh.flush()
        self._stderr_fh.flush()
        out = (
            self.stdout_path.read_text(encoding="utf-8", errors="replace")
            if self.stdout_path.exists()
            else ""
        )
        err = (
            self.stderr_path.read_text(encoding="utf-8", errors="replace")
            if self.stderr_path.exists()
            else ""
        )
        return f"--- stdout ---\n{out[-2000:]}\n--- stderr ---\n{err[-2000:]}"

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc is not None and self.proc.poll() is None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    pgid = os.getpgid(self.proc.pid)
                    os.killpg(pgid, signal.SIGTERM)
                try:
                    self.proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        pgid = os.getpgid(self.proc.pid)
                        os.killpg(pgid, signal.SIGKILL)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        self.proc.wait(timeout=2.0)
        finally:
            with contextlib.suppress(Exception):
                self._stdout_fh.close()
            with contextlib.suppress(Exception):
                self._stderr_fh.close()
            if self._owns_log_dir:
                shutil.rmtree(self._log_dir, ignore_errors=True)

    def __enter__(self) -> PreviewServerHandle:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Opaque-Box AST Import Auditor & Synthetic Media/Image Builders
# ---------------------------------------------------------------------------


def find_forbidden_genui_imports(file_path: Path | str) -> list[str]:
    """Return any AST violations importing internal ``genui`` modules."""
    p = Path(file_path)
    source = p.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(p))
    violations: list[str] = []

    # Pass 1: collect local aliases for importlib / import_module / __import__
    import_func_aliases: set[str] = {"import_module", "__import__"}
    importlib_aliases: set[str] = {"importlib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "importlib":
                    importlib_aliases.add(alias.asname or "importlib")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        import_func_aliases.add(alias.asname or "import_module")
            elif mod == "builtins":
                for alias in node.names:
                    if alias.name == "__import__":
                        import_func_aliases.add(alias.asname or "__import__")

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            rhs = node.value
            is_import_func = (
                (isinstance(rhs, ast.Name) and rhs.id in import_func_aliases)
                or (
                    isinstance(rhs, ast.Attribute)
                    and rhs.attr == "import_module"
                    and isinstance(rhs.value, ast.Name)
                    and rhs.value.id in importlib_aliases
                )
                or (isinstance(rhs, ast.Attribute) and rhs.attr == "__import__")
            )
            if is_import_func:
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        import_func_aliases.add(target.id)

    # Pass 2: detect static and dynamic genui imports (positional & keyword args)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "genui" or alias.name.startswith("genui."):
                    violations.append(f"{p.name}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "genui" or mod.startswith("genui."):
                violations.append(f"{p.name}:{node.lineno}: from {mod} import ...")
        elif isinstance(node, ast.Call):
            call_label: str | None = None
            if isinstance(node.func, ast.Name) and node.func.id in import_func_aliases:
                call_label = node.func.id
            elif isinstance(node.func, ast.Attribute) and node.func.attr in (
                "import_module",
                "__import__",
            ):
                call_label = node.func.attr
            if call_label is None:
                continue

            candidate_exprs: list[ast.expr] = []
            if node.args:
                candidate_exprs.append(node.args[0])
            for kw in node.keywords:
                if kw.arg == "name":
                    candidate_exprs.append(kw.value)

            for expr in candidate_exprs:
                if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                    target = expr.value
                    if target == "genui" or target.startswith("genui."):
                        violations.append(f"{p.name}:{node.lineno}: {call_label}({target!r})")
    return violations


def write_test_wav(
    path: Path | str,
    *,
    duration_s: float = 0.5,
    freq_hz: float = 440.0,
    sample_rate: int = 16000,
    amplitude: int = 8000,
) -> Path:
    """Write a valid 16 kHz mono 16-bit PCM WAV file (amplitude=0 -> silence)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, int(round(duration_s * sample_rate)))
    samples = bytearray()
    for i in range(n_frames):
        if amplitude == 0:
            val = 0
        else:
            val = int(round(amplitude * math.sin(2.0 * math.pi * freq_hz * i / sample_rate)))
            val = max(-32768, min(32767, val))
        samples.extend(struct.pack("<h", val))

    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(samples))
    return out


def make_synthetic_hw_png(
    path: Path | str,
    size: tuple[int, int] = (800, 480),
    *,
    palette_entries: Sequence[tuple[int, int, int]] = DESATURATED_PALETTE,
    stripe_indices: Sequence[int] = (1, 0, 3, 4),
) -> Path:
    """Create a synthetic Pillow 'P'-mode PNG with exact palette entries."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    width, height = size
    img = Image.new("P", (width, height), color=stripe_indices[0])
    flat_palette: list[int] = []
    for rgb in palette_entries:
        flat_palette.extend(rgb)
    img.putpalette(flat_palette)

    if len(stripe_indices) > 1:
        stripe_h = max(1, height // len(stripe_indices))
        buf = bytearray(width * height)
        for y in range(height):
            idx = stripe_indices[min(len(stripe_indices) - 1, y // stripe_h)]
            row_start = y * width
            buf[row_start : row_start + width] = bytes([idx]) * width
        img.frombytes(bytes(buf))

    img.save(out, format="PNG")
    return out


def make_synthetic_preview_png(
    path: Path | str,
    size: tuple[int, int] = (800, 480),
    *,
    stripe_colors: Sequence[tuple[int, int, int]] = (
        PREVIEW_PALETTE["white"],
        PREVIEW_PALETTE["black"],
        PREVIEW_PALETTE["blue"],
        PREVIEW_PALETTE["red"],
    ),
) -> Path:
    """Create a synthetic calibrated daylight RGB preview PNG."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    width, height = size
    stripe_h = max(1, height // max(1, len(stripe_colors)))
    buf = bytearray(width * height * 3)
    for y in range(height):
        rgb = stripe_colors[min(len(stripe_colors) - 1, y // stripe_h)]
        row_bytes = bytes(rgb) * width
        off = y * width * 3
        buf[off : off + width * 3] = row_bytes
    img = Image.frombytes("RGB", (width, height), bytes(buf))
    img.save(out, format="PNG")
    return out


def _build_synthetic_v1_qr_matrix() -> list[list[bool]]:
    """Pure-Python fallback 21x21 Version 1 QR matrix (finders + timing + data)."""
    n = 21
    mat = [[False] * n for _ in range(n)]

    def place_finder(r0: int, c0: int) -> None:
        for dr in range(7):
            for dc in range(7):
                on_outer = dr in (0, 6) or dc in (0, 6)
                in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                mat[r0 + dr][c0 + dc] = on_outer or in_center

    place_finder(0, 0)
    place_finder(0, n - 7)
    place_finder(n - 7, 0)

    # Timing patterns (row 6 and col 6, indices 8..12)
    for i in range(8, n - 8):
        bit = (i % 2) == 0
        mat[6][i] = bit
        mat[i][6] = bit

    # Dark module at (4*version + 9, 8) = (13, 8)
    mat[13][8] = True
    # Deterministic checkerboard in lower-right data area
    for r in range(9, n):
        for c in range(9, n):
            mat[r][c] = ((r + c) % 3) == 0
    return mat


def _encode_qr_matrix_with_libqrencode(data: str) -> list[list[bool]] | None:
    """Encode a real scannable QR bitmatrix via system ``libqrencode.so.4``."""
    try:
        libqr = ctypes.CDLL("libqrencode.so.4")
    except OSError:
        return None

    class _QRcode(ctypes.Structure):
        _fields_ = [
            ("version", ctypes.c_int),
            ("width", ctypes.c_int),
            ("data", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    libqr.QRcode_encodeString.argtypes = [
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    libqr.QRcode_encodeString.restype = ctypes.POINTER(_QRcode)
    libqr.QRcode_free.argtypes = [ctypes.POINTER(_QRcode)]
    libqr.QRcode_free.restype = None

    # level=1 (QR_ECLEVEL_M), hint=2 (QR_MODE_8), casesensitive=1
    qr_ptr = libqr.QRcode_encodeString(data.encode("utf-8"), 0, 1, 2, 1)
    if not qr_ptr:
        return None
    try:
        qr = qr_ptr.contents
        n = int(qr.width)
        mat: list[list[bool]] = []
        for r in range(n):
            row = [bool(qr.data[r * n + c] & 1) for c in range(n)]
            mat.append(row)
        return mat
    finally:
        libqr.QRcode_free(qr_ptr)


def make_synthetic_qr_image(
    data: str = "https://example.com/wall-e",
    *,
    module_px: int = 4,
    quiet_modules: int = 4,
    fg: tuple[int, int, int] = (0, 0, 0),
    bg: tuple[int, int, int] = (255, 255, 255),
) -> Image.Image:
    """Build a crisp integer-module RGB QR image (real scannable QR when libqrencode exists)."""
    mat = _encode_qr_matrix_with_libqrencode(data) or _build_synthetic_v1_qr_matrix()
    n = len(mat)
    total_modules = n + 2 * quiet_modules
    img_px = total_modules * module_px

    bg_bytes = bytes(bg)
    fg_bytes = bytes(fg)
    buf = bytearray(bg_bytes * (img_px * img_px))

    for r in range(n):
        for c in range(n):
            if not mat[r][c]:
                continue
            y0 = (quiet_modules + r) * module_px
            x0 = (quiet_modules + c) * module_px
            run = fg_bytes * module_px
            for dy in range(module_px):
                off = ((y0 + dy) * img_px + x0) * 3
                buf[off : off + module_px * 3] = run

    return Image.frombytes("RGB", (img_px, img_px), bytes(buf))
