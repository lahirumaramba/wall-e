"""Tier 3 E2E cross-feature combination tests: Runtime, Server & Coexistence Integrations.

Opaque-box verification of Preview Server HTTP API button/render/debug cycles,
local RSS/Atom feeds + dynamic-UTC .ics schedule + --agentic-tools fault isolation,
offline vs closed-loopback-proxy fallback parity, WAV voice audio + prompt mode,
off-Pi hardware graceful skip on render and daemon --once, and Project 1 + Project 2
isolation, systemd coexistence, and immutable file integrity.

Zero internal ``genui.*`` imports.
"""

from __future__ import annotations

import configparser
import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    AMBIENT_MODES,
    DISPLAY_PROFILES,
    IMMUTABLE_PROJECT1_SHA256,
    THEME_STYLES,
    assert_valid_debug_png,
    assert_valid_hw_png,
    assert_valid_layout_trace,
    assert_valid_preview_png,
    assert_valid_render_artifacts,
    sha256_file,
)
from PIL import Image

pytestmark = pytest.mark.tier3

_ROOT_GITIGNORE_SHA256 = "3737bfc3f385edd4d9486eedf70978ead4550723c8404bc1d37db906dbdd631b"


# ---------------------------------------------------------------------------
# Local Helpers (Zero Internal Imports)
# ---------------------------------------------------------------------------


def _extract_state_mode(state: Mapping[str, Any]) -> str | None:
    """Defensively extract active mode from /api/state without assuming private keys."""
    for key in ("mode", "active_mode", "current_mode"):
        val = state.get(key)
        if isinstance(val, str) and val:
            return val
    doc = state.get("document")
    if isinstance(doc, Mapping) and isinstance(doc.get("mode"), str):
        return doc["mode"]
    return None


def _proxy_env(
    closed_loopback_proxy: str,
    *,
    extra: Mapping[str, str] | None = None,
    bypass_localhost: bool = False,
) -> dict[str, str]:
    """Build deterministic proxy env blocking external network in <5 ms."""
    env: dict[str, str] = {
        "HTTP_PROXY": closed_loopback_proxy,
        "HTTPS_PROXY": closed_loopback_proxy,
        "http_proxy": closed_loopback_proxy,
        "https_proxy": closed_loopback_proxy,
    }
    if bypass_localhost:
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["no_proxy"] = "127.0.0.1,localhost"
    if extra:
        env.update(extra)
    return env


def _dynamic_ics_events(summaries: tuple[str, str]) -> list[dict[str, str]]:
    """Build upcoming UTC RFC 5545 VEVENT dicts relative to current time."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    fmt = "%Y%m%dT%H%M%SZ"
    return [
        {
            "uid": "runtime-evt-1@wall-e.local",
            "summary": summaries[0],
            "dtstart": (now + timedelta(hours=1)).strftime(fmt),
            "dtend": (now + timedelta(hours=2)).strftime(fmt),
            "location": "Workshop A",
        },
        {
            "uid": "runtime-evt-2@wall-e.local",
            "summary": summaries[1],
            "dtstart": (now + timedelta(hours=3)).strftime(fmt),
            "dtend": (now + timedelta(hours=4)).strftime(fmt),
            "location": "Studio B",
        },
    ]


def _save_png_from_server(srv: Any, endpoint: str, dest: Path) -> bytes:
    """Fetch a PNG frame endpoint from PreviewServerHandle, assert 200 PNG, and write to disk."""
    resp = srv.get(endpoint)
    assert resp.status == 200, (
        f"GET {endpoint} failed with HTTP {resp.status}: {resp.text()[:300]}\n{srv.logs()}"
    )
    assert "image/png" in resp.header("content-type").lower(), (
        f"GET {endpoint} returned unexpected Content-Type: {resp.header('content-type')!r}"
    )
    dest.write_bytes(resp.body)
    return resp.body


def _assert_pixels_identical(path_a: Path, path_b: Path, *, check_palette: bool) -> None:
    """Verify two PNG files decode to identical mode, dimensions, palette, and pixel bytes."""
    with Image.open(path_a) as img_a, Image.open(path_b) as img_b:
        assert img_a.mode == img_b.mode, f"Mode mismatch: {img_a.mode} != {img_b.mode}"
        assert img_a.size == img_b.size, f"Size mismatch: {img_a.size} != {img_b.size}"
        if check_palette:
            assert img_a.getpalette() == img_b.getpalette(), "Hardware PNG palettes differ"
        assert img_a.tobytes() == img_b.tobytes(), (
            f"Decoded pixel data differs between {path_a} and {path_b}"
        )


def _pixel_buffer_digest(path: Path) -> str:
    """Compute a SHA-256 digest over decoded Pillow pixel bytes + mode + size + palette."""
    with Image.open(path) as img:
        hasher = hashlib.sha256()
        hasher.update(f"{img.mode}:{img.size[0]}x{img.size[1]}:".encode("ascii"))
        palette = img.getpalette()
        if palette is not None:
            hasher.update(bytes(palette))
        hasher.update(img.tobytes())
        return hasher.hexdigest()


# ---------------------------------------------------------------------------
# Preview Server HTTP API Combinations (Tests 1–5)
# ---------------------------------------------------------------------------


def test_preview_button_a_full_ambient_mode_cycle(
    preview_server_factory: Any,
    tmp_path: Path,
) -> None:
    """Button A cycles all 6 ambient modes and wraps cleanly back to auto."""
    srv = preview_server_factory(
        extra_args=("--offline", "--mode", "auto", "--fixture", "morning_busy")
    )
    init_state_resp = srv.get("/api/state")
    assert init_state_resp.status == 200, f"Initial /api/state failed\n{srv.logs()}"
    init_state = init_state_resp.json()
    assert isinstance(init_state, dict)

    init_doc_resp = srv.get("/api/document")
    assert init_doc_resp.status == 200
    init_doc = init_doc_resp.json()

    expected_cycle = (
        "weather",
        "morning_brief",
        "focus_hud",
        "paperzine",
        "commute_glance",
        "auto",
    )
    observed_state_modes: list[str] = []
    observed_doc_modes: list[str] = []
    hw_pixel_digests: set[str] = set()
    has_explicit_state_mode = True

    for step in range(len(AMBIENT_MODES)):
        btn_resp = srv.post("/api/button/a")
        assert btn_resp.status == 200, (
            f"Button A press {step + 1} failed with {btn_resp.status}\n{srv.logs()}"
        )
        assert isinstance(btn_resp.json(), dict)

        state_resp = srv.get("/api/state")
        assert state_resp.status == 200
        state = state_resp.json()
        assert isinstance(state, dict)

        doc_resp = srv.get("/api/document")
        assert doc_resp.status == 200
        doc = doc_resp.json()

        trace_resp = srv.get("/api/trace")
        assert trace_resp.status == 200
        trace = trace_resp.json()

        assert_valid_layout_trace(trace, "inky-7.3", (800, 480), doc_dict=doc)

        hw_path = tmp_path / f"btn_a_step_{step}.png"
        _save_png_from_server(srv, "/api/frame/hw", hw_path)
        assert_valid_hw_png(hw_path, (800, 480))
        hw_pixel_digests.add(_pixel_buffer_digest(hw_path))

        top_mode = next(
            (
                state[k]
                for k in ("mode", "active_mode", "current_mode")
                if isinstance(state.get(k), str) and state[k]
            ),
            None,
        )
        if top_mode is None:
            has_explicit_state_mode = False
            observed_state_modes.append(_extract_state_mode(state) or doc["mode"])
        else:
            observed_state_modes.append(top_mode)
        observed_doc_modes.append(doc["mode"])

    # Presses 1..5 must walk the 5 concrete ambient modes in canonical order
    assert tuple(observed_doc_modes[:5]) == expected_cycle[:5], (
        f"Expected concrete ambient modes {expected_cycle[:5]!r}, got {observed_doc_modes!r}"
    )
    if has_explicit_state_mode and observed_state_modes[-1] == "auto":
        assert tuple(observed_state_modes) == expected_cycle, (
            f"Expected Button A cycle {expected_cycle!r}, got {tuple(observed_state_modes)!r}"
        )
    else:
        assert observed_doc_modes[5] in AMBIENT_MODES
        assert observed_doc_modes[5] == init_doc["mode"]

    assert len(hw_pixel_digests) >= 3, (
        f"Expected at least 3 distinct hardware frames across 6-mode cycle, "
        f"got {len(hw_pixel_digests)}"
    )


def test_preview_button_c_theme_style_cycle(
    preview_server_factory: Any,
    tmp_path: Path,
) -> None:
    """Button C cycles theme.style across editorial, swiss_grid, poster and wraps cleanly."""
    srv = preview_server_factory(
        extra_args=("--offline", "--mode", "morning_brief", "--fixture", "morning_busy")
    )
    doc0 = srv.get("/api/document").json()
    style0 = doc0["theme"]["style"]
    assert style0 in THEME_STYLES

    styles_seen: list[str] = []
    prev_style = style0

    for step in range(3):
        btn_resp = srv.post("/api/button/c")
        assert btn_resp.status == 200, (
            f"Button C press {step + 1} failed with {btn_resp.status}\n{srv.logs()}"
        )
        doc = srv.get("/api/document").json()
        style = doc["theme"]["style"]
        assert style in THEME_STYLES
        assert style != prev_style, (
            f"Button C press {step + 1} did not change theme.style (stayed {style!r})"
        )
        styles_seen.append(style)
        prev_style = style

        hw_path = tmp_path / f"btn_c_hw_{step}.png"
        prev_path = tmp_path / f"btn_c_prev_{step}.png"
        _save_png_from_server(srv, "/api/frame/hw", hw_path)
        _save_png_from_server(srv, "/api/frame/preview", prev_path)
        assert_valid_hw_png(hw_path, (800, 480))
        assert_valid_preview_png(prev_path, (800, 480))

    assert set(styles_seen) == set(THEME_STYLES), (
        f"Expected Button C to visit all 3 theme styles {THEME_STYLES!r}, got {styles_seen!r}"
    )
    assert styles_seen[-1] == style0, (
        f"Expected 3rd Button C press to wrap back to {style0!r}, got {styles_seen[-1]!r}"
    )


def test_preview_button_b_refresh_and_button_d_offline_resilience(
    preview_server_factory: Any,
    tmp_path: Path,
) -> None:
    """Button B refreshes without switching mode; Button D degrades cleanly offline without 5xx."""
    srv = preview_server_factory(
        extra_args=("--offline", "--mode", "focus_hud", "--fixture", "focus_deep_work")
    )
    doc_before = srv.get("/api/document").json()
    assert doc_before["mode"] == "focus_hud"

    b_resp = srv.post("/api/button/b")
    assert b_resp.status == 200, f"Button B failed: {b_resp.status}\n{srv.logs()}"
    assert isinstance(b_resp.json(), dict)

    doc_after_b = srv.get("/api/document").json()
    trace_after_b = srv.get("/api/trace").json()
    assert doc_after_b["mode"] == doc_before["mode"]
    assert_valid_layout_trace(trace_after_b, "inky-7.3", (800, 480), doc_dict=doc_after_b)

    hw_path = tmp_path / "btn_b_hw.png"
    _save_png_from_server(srv, "/api/frame/hw", hw_path)
    assert_valid_hw_png(hw_path, (800, 480))

    d_resp = srv.post("/api/button/d")
    assert d_resp.status < 500, (
        f"Button D returned server error HTTP {d_resp.status}: {d_resp.text()[:300]}\n{srv.logs()}"
    )
    assert isinstance(d_resp.json(), dict)

    # Server remains completely healthy after Button D
    state_after_d = srv.get("/api/state")
    assert state_after_d.status == 200
    assert isinstance(state_after_d.json(), dict)

    prev_path = tmp_path / "btn_d_preview.png"
    _save_png_from_server(srv, "/api/frame/preview", prev_path)
    assert_valid_preview_png(prev_path, (800, 480))


def test_preview_post_render_switches_display_profile_dimensions(
    preview_server_factory: Any,
    tmp_path: Path,
) -> None:
    """POST /api/render updates active display profile dimensions across trace & frame endpoints."""
    srv = preview_server_factory(
        extra_args=("--offline", "--mode", "weather", "--fixture", "weather_sunny")
    )
    init_trace = srv.get("/api/trace").json()
    assert (init_trace["canvas_width"], init_trace["canvas_height"]) == (800, 480)

    switches = [
        ("inky-4.0", "focus_hud", "focus_deep_work"),
        ("inky-5.7", "morning_brief", "morning_busy"),
    ]
    for profile, mode, fixture in switches:
        expected_size = DISPLAY_PROFILES[profile]
        render_resp = srv.post(
            "/api/render",
            json_body={
                "display": profile,
                "mode": mode,
                "fixture": fixture,
                "offline": True,
            },
        )
        assert render_resp.status == 200, (
            f"POST /api/render ({profile}) failed with {render_resp.status}: "
            f"{render_resp.text()[:300]}\n{srv.logs()}"
        )

        doc = srv.get("/api/document").json()
        trace = srv.get("/api/trace").json()
        assert trace["profile"] == profile
        assert (trace["canvas_width"], trace["canvas_height"]) == expected_size
        assert_valid_layout_trace(trace, profile, expected_size, doc_dict=doc)

        prev_path = tmp_path / f"switch_{profile}_preview.png"
        hw_path = tmp_path / f"switch_{profile}_hw.png"
        _save_png_from_server(srv, "/api/frame/preview", prev_path)
        _save_png_from_server(srv, "/api/frame/hw", hw_path)
        assert_valid_preview_png(prev_path, expected_size)
        assert_valid_hw_png(hw_path, expected_size)


def test_preview_debug_frame_vs_preview_diff_and_trace_alignment(
    preview_server_factory: Any,
    tmp_path: Path,
) -> None:
    """Preview server /api/frame/debug differs visibly from preview and aligns with /api/trace."""
    srv = preview_server_factory(
        extra_args=(
            "--offline",
            "--mode",
            "morning_brief",
            "--fixture",
            "morning_busy",
            "--display",
            "inky-7.3",
        )
    )
    doc = srv.get("/api/document").json()
    trace = srv.get("/api/trace").json()
    assert_valid_layout_trace(trace, "inky-7.3", (800, 480), doc_dict=doc)

    hw_path = tmp_path / "srv_hw.png"
    prev_path = tmp_path / "srv_preview.png"
    dbg_path = tmp_path / "srv_debug.png"

    _save_png_from_server(srv, "/api/frame/hw", hw_path)
    _save_png_from_server(srv, "/api/frame/preview", prev_path)
    _save_png_from_server(srv, "/api/frame/debug", dbg_path)

    assert_valid_hw_png(hw_path, (800, 480))
    assert_valid_preview_png(prev_path, (800, 480))
    assert_valid_debug_png(dbg_path, (800, 480), preview_path=prev_path, min_diff_pixels=20)


# ---------------------------------------------------------------------------
# Local Feeds + .ics + --agentic-tools + Network Outage Parity (Tests 6–8)
# ---------------------------------------------------------------------------


def test_local_rss_atom_feeds_ics_schedule_and_agentic_tools_morning_brief(
    cli_runner: Any,
    local_feed_server: Any,
    context_file_factory: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    """Local RSS/Atom feeds + dynamic .ics + --agentic-tools compose valid morning_brief."""
    ics_path = context_file_factory.valid_ics(
        "agentic_morning.ics",
        events=_dynamic_ics_events(("Spectra E-Ink Standup", "Generative UI Design Review")),
    )
    out_dir = tmp_path / "feeds_ics_agentic"
    feeds_csv = f"{local_feed_server.url('/rss.xml')},{local_feed_server.url('/atom.xml')}"

    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--context-file",
            str(ics_path),
            "--agentic-tools",
            "--display",
            "inky-7.3",
            "--out",
            str(out_dir),
            "--json",
        ],
        env_overrides=_proxy_env(
            closed_loopback_proxy,
            extra={"GENUI_FEEDS": feeds_csv},
            bypass_localhost=True,
        ),
    ).assert_ok("render morning_brief with local RSS/Atom + .ics + --agentic-tools")
    assert isinstance(res.json_stdout(), dict)

    assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=False,
    )
    val = cli_runner(
        ["validate", str(out_dir / "ui_document.json"), "--strict", "--json"]
    ).assert_ok("validate local feeds + .ics output")
    assert val.json_stdout()["valid"] is True


def test_local_feeds_fault_isolation_with_ics_and_agentic_tools_auto_mode(
    cli_runner: Any,
    local_feed_server: Any,
    context_file_factory: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    """Mixed healthy/dirty/broken/500 feeds isolate faults and strip raw HTML/script tags."""
    ics_path = context_file_factory.valid_ics(
        "fault_iso.ics",
        events=_dynamic_ics_events(("Feed Fault Isolation Sync", "Auto Layout Audit")),
    )
    out_dir = tmp_path / "feeds_fault_iso"
    feeds_csv = ",".join(
        [
            local_feed_server.url("/dirty.xml"),
            local_feed_server.url("/rss.xml"),
            local_feed_server.url("/broken.xml"),
            local_feed_server.url("/error.xml"),
        ]
    )

    cli_runner(
        [
            "render",
            "--mode",
            "auto",
            "--context-file",
            str(ics_path),
            "--agentic-tools",
            "--display",
            "inky-7.3",
            "--out",
            str(out_dir),
        ],
        env_overrides=_proxy_env(
            closed_loopback_proxy,
            extra={"GENUI_FEEDS": feeds_csv},
            bypass_localhost=True,
        ),
    ).assert_ok("render auto with mixed healthy/dirty/broken/500 feeds")

    assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=False,
    )
    doc_raw_lower = (out_dir / "ui_document.json").read_text(encoding="utf-8").lower()
    for forbidden_tag in ("<script", "</script>", "<b>", "</b>"):
        assert forbidden_tag not in doc_raw_lower, (
            f"Unsanitized HTML/script tag {forbidden_tag!r} leaked into ui_document.json"
        )


def test_offline_vs_closed_loopback_proxy_fallback_parity(
    cli_runner: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    """Closed-loopback network outage degrades rapidly and matches --offline pixel-for-pixel."""
    out_offline = tmp_path / "out_offline"
    out_proxy = tmp_path / "out_proxy"
    out_nonfix = tmp_path / "out_nonfix_proxy"

    res_offline = cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_sunny",
            "--offline",
            "--out",
            str(out_offline),
            "--json",
        ]
    ).assert_ok("offline weather_sunny")
    res_proxy = cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_proxy),
            "--json",
        ],
        env_overrides=_proxy_env(closed_loopback_proxy),
    ).assert_ok("proxy-blocked weather_sunny")
    res_nonfix = cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--out",
            str(out_nonfix),
            "--json",
        ],
        env_overrides=_proxy_env(closed_loopback_proxy),
    ).assert_ok("proxy-blocked live-context weather fallback")

    for label, res, out_dir in (
        ("offline", res_offline, out_offline),
        ("proxy_fixture", res_proxy, out_proxy),
        ("proxy_no_fixture", res_nonfix, out_nonfix),
    ):
        assert res.duration_s < 15.0, f"{label} took too long ({res.duration_s:.2f}s)"
        assert isinstance(res.json_stdout(), dict)
        assert_valid_render_artifacts(
            out_dir, expected_profile="inky-7.3", expected_size=(800, 480)
        )
        val = cli_runner(
            ["validate", str(out_dir / "ui_document.json"), "--strict", "--json"]
        ).assert_ok(f"validate {label}")
        assert val.json_stdout()["valid"] is True

    _assert_pixels_identical(
        out_offline / "frame_hw.png",
        out_proxy / "frame_hw.png",
        check_palette=True,
    )
    _assert_pixels_identical(
        out_offline / "frame_preview.png",
        out_proxy / "frame_preview.png",
        check_palette=False,
    )


# ---------------------------------------------------------------------------
# Voice WAV + Hardware Off-Pi Graceful Skip (Tests 9–11)
# ---------------------------------------------------------------------------


def test_wav_audio_with_prompt_mode_on_inky_5_7(
    cli_runner: Any,
    wav_factory: Any,
    tmp_path: Path,
) -> None:
    """16 kHz mono WAV --audio combines cleanly with --mode prompt on inky-5.7 (600x448)."""
    wav_path = wav_factory.tone("desk_voice.wav", duration_s=0.5)
    out_dir = tmp_path / "wav_prompt_57"

    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--audio",
            str(wav_path),
            "--prompt",
            "Compact lab status",
            "--display",
            "inky-5.7",
            "--offline",
            "--out",
            str(out_dir),
            "--json",
        ]
    ).assert_ok("render prompt with WAV audio on inky-5.7")
    assert isinstance(res.json_stdout(), dict)

    assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-5.7",
        expected_size=DISPLAY_PROFILES["inky-5.7"],
        expect_debug=False,
    )
    val = cli_runner(
        ["validate", str(out_dir / "ui_document.json"), "--strict", "--json"]
    ).assert_ok("validate wav prompt output")
    assert val.json_stdout()["valid"] is True


def test_render_context_file_debug_boxes_and_push_inky_off_pi_graceful_skip(
    cli_runner: Any,
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    """render with --context-file + --debug-boxes + --push-inky skips Inky cleanly off-Pi."""
    ics_path = context_file_factory.valid_ics(
        "push_skip.ics",
        events=_dynamic_ics_events(("Off-Pi Render Sync", "Inky Hardware Guard Check")),
    )
    out_dir = tmp_path / "render_push_skip"

    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--offline",
            "--context-file",
            str(ics_path),
            "--debug-boxes",
            "--push-inky",
            "--display",
            "inky-7.3",
            "--out",
            str(out_dir),
            "--json",
        ]
    ).assert_ok("render --context-file --debug-boxes --push-inky off-Pi")
    assert isinstance(res.json_stdout(), dict)
    assert "Traceback" not in res.stderr

    assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=True,
    )
    val = cli_runner(
        ["validate", str(out_dir / "ui_document.json"), "--strict", "--json"]
    ).assert_ok("validate render off-Pi push skip")
    assert val.json_stdout()["valid"] is True


def test_daemon_once_context_file_env_buttons_sounds_and_push_inky_off_pi(
    cli_runner: Any,
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    """daemon --once with GENUI_CONTEXT_FILE + --buttons + --sounds + --push-inky exits 0 off-Pi."""
    ics_path = context_file_factory.valid_ics(
        "daemon_ctx.ics",
        events=_dynamic_ics_events(("Daemon Single Tick Check", "GPIO Off-Pi Safety Check")),
    )
    out_dir = tmp_path / "daemon_once_out"

    res = cli_runner(
        [
            "daemon",
            "--once",
            "--offline",
            "--fixture",
            "morning_busy",
            "--display",
            "inky-7.3",
            "--buttons",
            "--sounds",
            "--push-inky",
            "--out",
            str(out_dir),
        ],
        env_overrides={"GENUI_CONTEXT_FILE": str(ics_path)},
        timeout=30.0,
    ).assert_ok("daemon --once off-Pi with --buttons --sounds --push-inky")
    assert "Traceback" not in res.stderr

    assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=False,
    )


# ---------------------------------------------------------------------------
# Project 1 + Project 2 Coexistence & Integrity (Tests 12–14)
# ---------------------------------------------------------------------------


def test_env_isolation_project1_model_id_vs_genui_model_id(
    project1_shim_factory: Any,
    cli_runner: Any,
    tmp_path: Path,
) -> None:
    """Project 1 MODEL_ID and Project 2 GENUI_MODEL_ID remain cleanly isolated."""
    shim = project1_shim_factory(env_file_content="GEMINI_API_KEY=dummy-test-key\n")

    # Setting GENUI_MODEL_ID must NOT alter Project 1's GA default MODEL_ID
    p1_default = shim.run_python(
        "import brain; print(brain.MODEL_ID)",
        env_overrides={"GENUI_MODEL_ID": "genui-custom-model"},
    ).assert_ok("Project 1 brain.MODEL_ID with GENUI_MODEL_ID set")
    assert p1_default.stdout.strip() == "gemini-3.1-flash-image"

    # Explicit MODEL_ID override affects Project 1 only
    p1_override = shim.run_python(
        "import brain; print(brain.MODEL_ID)",
        env_overrides={
            "MODEL_ID": "p1-override-model",
            "GENUI_MODEL_ID": "genui-custom-model",
        },
    ).assert_ok("Project 1 brain.MODEL_ID with explicit MODEL_ID")
    assert p1_override.stdout.strip() == "p1-override-model"

    # Project 2 CLI succeeds cleanly even when legacy Project 1 MODEL_ID is present
    out_dir = tmp_path / "genui_env_iso"
    res = cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_dir),
            "--json",
        ],
        env_overrides={
            "MODEL_ID": "legacy-p1-only",
            "GENUI_MODEL_ID": "genui-custom-model",
        },
    ).assert_ok("genui render with both MODEL_ID and GENUI_MODEL_ID")
    assert isinstance(res.json_stdout(), dict)
    assert_valid_render_artifacts(out_dir, expected_profile="inky-7.3", expected_size=(800, 480))


def test_systemd_units_coexistence_wall_e_and_wall_e_ui_service(
    repo_root: Path,
    genui_root: Path,
) -> None:
    """wall_e.service stays immutable; wall_e_ui.service declares Conflicts=wall-e.service."""
    p1_unit_path = repo_root / "wall_e.service"
    p2_unit_path = genui_root / "wall_e_ui.service"

    assert p1_unit_path.is_file(), f"Missing Project 1 unit: {p1_unit_path}"
    assert sha256_file(p1_unit_path) == IMMUTABLE_PROJECT1_SHA256["wall_e.service"], (
        "Project 1 wall_e.service hash was modified!"
    )

    p1_cfg = configparser.ConfigParser(interpolation=None, strict=False)
    p1_cfg.read_string(p1_unit_path.read_text(encoding="utf-8"))
    assert "brain.py" in p1_cfg.get("Service", "ExecStart")

    assert p2_unit_path.is_file(), f"Missing Project 2 unit: {p2_unit_path}"
    p2_cfg = configparser.ConfigParser(interpolation=None, strict=False)
    p2_cfg.read_string(p2_unit_path.read_text(encoding="utf-8"))

    for section in ("Unit", "Service", "Install"):
        assert p2_cfg.has_section(section), f"wall_e_ui.service missing [{section}]"

    conflicts = p2_cfg.get("Unit", "Conflicts", fallback="")
    assert "wall-e.service" in conflicts, (
        f"wall_e_ui.service must declare Conflicts=wall-e.service, got {conflicts!r}"
    )
    exec_start = p2_cfg.get("Service", "ExecStart", fallback="")
    assert "daemon" in exec_start, (
        f"wall_e_ui.service ExecStart should launch genui daemon, got {exec_start!r}"
    )
    assert p2_cfg.get("Service", "Restart", fallback="").strip() in {"on-failure", "always"}
    assert p2_cfg.get("Service", "StandardOutput", fallback="").strip() in {"", "journal"}
    assert p2_cfg.get("Service", "StandardError", fallback="").strip() in {"", "journal"}
    assert p2_cfg.get("Install", "WantedBy", fallback="").strip() == "multi-user.target"


def test_immutable_project1_files_sha256_intact_after_genui_operations(
    cli_runner: Any,
    repo_root: Path,
    tmp_path: Path,
) -> None:
    """All 9 immutable Project 1 files + root .gitignore stay byte-identical after genui runs."""
    expected_digests = {
        **IMMUTABLE_PROJECT1_SHA256,
        ".gitignore": _ROOT_GITIGNORE_SHA256,
    }
    had_images_before = (repo_root / "images").exists()
    had_genui_out_before = (repo_root / "genui_out").exists()

    for rel_path, expected_sha in expected_digests.items():
        actual = sha256_file(repo_root / rel_path)
        assert actual == expected_sha, (
            f"Pre-flight mismatch on {rel_path}: {actual} != {expected_sha}"
        )

    cli_runner(["catalog", "--format", "json-schema"]).assert_ok("catalog during integrity check")
    cli_runner(
        [
            "render",
            "--mode",
            "paperzine",
            "--offline",
            "--fixture",
            "paperzine_space",
            "--out",
            str(tmp_path / "render_intact"),
        ]
    ).assert_ok("render during integrity check")
    cli_runner(
        [
            "daemon",
            "--once",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(tmp_path / "daemon_intact"),
        ]
    ).assert_ok("daemon --once during integrity check")

    for rel_path, expected_sha in expected_digests.items():
        actual = sha256_file(repo_root / rel_path)
        assert actual == expected_sha, (
            f"Post-flight mismatch on {rel_path}: {actual} != {expected_sha}"
        )

    if not had_images_before:
        assert not (repo_root / "images").exists(), (
            "Unexpected images/ directory created in repo_root"
        )
    if not had_genui_out_before:
        assert not (repo_root / "genui_out").exists(), (
            "Unexpected genui_out/ directory created in repo_root"
        )
