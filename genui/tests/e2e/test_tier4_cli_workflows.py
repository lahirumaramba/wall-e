"""Tier 4 E2E real-world application workflows (CLI, Rendering, QR, Voice & Pi Deployment).

End-to-end user-journey scenarios WF1–WF6 covering all 23 features (F00a–F00c, F01–F20)
strictly through public CLI, filesystem artifacts, local loopback feeds, isolated
Project 1 shims, and ISO 18004 + live libzbar.so.0 QR verification.

Zero internal ``genui.*`` imports.
"""

from __future__ import annotations

import configparser
import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ALL_COMPONENT_TYPES,
    ALL_MODES,
    DISPLAY_PROFILES,
    GEMINI_FORBIDDEN_SCHEMA_KEYWORDS,
    IMMUTABLE_PROJECT1_SHA256,
    assert_images_180_rotated,
    assert_valid_render_artifacts,
    sha256_file,
    verify_qr_in_image,
)
from PIL import Image
from sample_docs import (
    extra_field_doc,
    kitchen_sink_all_19_components_doc,
    qr_showcase_doc,
    unsafe_qr_doc,
    write_doc_json,
)

pytestmark = pytest.mark.tier4

_ROOT_GITIGNORE_SHA256 = "3737bfc3f385edd4d9486eedf70978ead4550723c8404bc1d37db906dbdd631b"


# ---------------------------------------------------------------------------
# Local Pure-Data Helpers (Zero Internal Imports)
# ---------------------------------------------------------------------------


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


def _dynamic_ics_events(summaries: tuple[str, ...]) -> list[dict[str, str]]:
    """Build upcoming UTC RFC 5545 VEVENT entries relative to current UTC hour."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    fmt = "%Y%m%dT%H%M%SZ"
    events: list[dict[str, str]] = []
    for idx, summary in enumerate(summaries):
        start_h = 1 + idx * 2
        events.append(
            {
                "uid": f"wf-evt-{idx + 1}@wall-e.local",
                "summary": summary,
                "dtstart": (now + timedelta(hours=start_h)).strftime(fmt),
                "dtend": (now + timedelta(hours=start_h + 1)).strftime(fmt),
                "location": f"Room {idx + 1}",
            }
        )
    return events


def _scan_forbidden_schema_keywords(
    node: Any,
    path: str = "$",
    found: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Recursively collect Gemini-disallowed JSON Schema keywords."""
    if found is None:
        found = []
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key in GEMINI_FORBIDDEN_SCHEMA_KEYWORDS:
                found.append((f"{path}.{key}", key))
            _scan_forbidden_schema_keywords(value, f"{path}.{key}", found)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _scan_forbidden_schema_keywords(item, f"{path}[{idx}]", found)
    return found


def _collect_schema_type_literals(node: Any, literals: set[str] | None = None) -> set[str]:
    """Collect string literals under const, enum, and discriminator.mapping."""
    if literals is None:
        literals = set()
    if isinstance(node, Mapping):
        const_val = node.get("const")
        if isinstance(const_val, str):
            literals.add(const_val)
        enum_val = node.get("enum")
        if isinstance(enum_val, list):
            for item in enum_val:
                if isinstance(item, str):
                    literals.add(item)
        disc = node.get("discriminator")
        if isinstance(disc, Mapping):
            mapping = disc.get("mapping")
            if isinstance(mapping, Mapping):
                for key in mapping:
                    if isinstance(key, str):
                        literals.add(key)
        for value in node.values():
            _collect_schema_type_literals(value, literals)
    elif isinstance(node, list):
        for item in node:
            _collect_schema_type_literals(item, literals)
    return literals


def _assert_strict_valid(cli_runner: Any, doc_path: Path, context: str) -> dict[str, Any]:
    """Run ``validate <doc_path> --strict --json`` and assert valid=True with zero errors."""
    val = cli_runner(["validate", str(doc_path), "--strict", "--json"]).assert_ok(context)
    report = val.json_stdout()
    assert report["valid"] is True, f"{context}: strict validation failed: {report}"
    assert report.get("errors", []) == [], f"{context}: unexpected strict errors: {report}"
    return report


def _assert_pixels_identical(path_a: Path, path_b: Path, *, check_palette: bool) -> None:
    """Assert two PNG files have identical decoded pixel data (and palette if P-mode)."""
    with Image.open(path_a) as img_a, Image.open(path_b) as img_b:
        assert img_a.mode == img_b.mode
        assert img_a.size == img_b.size
        if check_palette:
            assert img_a.getpalette() == img_b.getpalette()
        assert img_a.tobytes() == img_b.tobytes()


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
# WF1 — Full Morning Broadsheet Desk Workflow
# ---------------------------------------------------------------------------


def test_wf1_morning_broadsheet_desk_workflow(
    cli_runner: Any,
    local_feed_server: Any,
    context_file_factory: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    """WF1: Author .ics + local RSS/Atom feeds -> morning_brief -> validate -> compile -> rotate."""
    event_summaries = (
        "Morning Broadsheet Standup",
        "Spectra 6 Layout Review",
        "Hardware Enclosure Sync",
    )
    feed_titles = (
        "Spectra 6 E-Ink Hits 600ms Partial Prototype",
        "Raspberry Pi Zero 2W Runs Pure-Python Layout Engine",
        "Open-Meteo Releases High-Resolution Coastal Forecast",
        "Solar Powered Desk Displays Cut Idle Wattage",
        "Europa Clipper Completes Trajectory Check",
        "Deep-Space Optical Link Sets Throughput Record",
        "Autonomous Rover Maps Lunar Lava Tube",
    )
    ics_path = context_file_factory.valid_ics(
        "morning_desk.ics",
        events=_dynamic_ics_events(event_summaries),
    )
    out_dir = tmp_path / "wf1_render"
    recompiled_dir = tmp_path / "wf1_recompile"
    rotated_dir = tmp_path / "wf1_rot180"

    feeds_csv = f"{local_feed_server.url('/rss.xml')},{local_feed_server.url('/atom.xml')}"
    render_res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--context-file",
            str(ics_path),
            "--display",
            "inky-7.3",
            "--debug-boxes",
            "--out",
            str(out_dir),
            "--json",
        ],
        env_overrides=_proxy_env(
            closed_loopback_proxy,
            extra={"GENUI_FEEDS": feeds_csv},
            bypass_localhost=True,
        ),
    ).assert_ok("WF1 render morning_brief with .ics and local feeds")
    assert isinstance(render_res.json_stdout(), dict)

    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=True,
    )
    assert artifacts["document"]["mode"] == "morning_brief"
    _assert_strict_valid(cli_runner, out_dir / "ui_document.json", "WF1 strict validate")

    # Verify live local context ingestion: schedule event summary or feed headline appears in AST
    doc_text = json.dumps(artifacts["document"])
    assert any(marker in doc_text for marker in (*event_summaries, *feed_titles)), (
        "WF1 expected at least one .ics event summary or RSS/Atom feed headline in ui_document.json"
    )

    # Deterministic recompile roundtrip
    cli_runner(
        [
            "compile",
            str(out_dir / "ui_document.json"),
            "--display",
            "inky-7.3",
            "--strict",
            "--out",
            str(recompiled_dir),
        ]
    ).assert_ok("WF1 deterministic recompile")
    recompiled = assert_valid_render_artifacts(
        recompiled_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=False,
    )
    _assert_pixels_identical(
        out_dir / "frame_hw.png",
        recompiled_dir / "frame_hw.png",
        check_palette=True,
    )
    _assert_pixels_identical(
        out_dir / "frame_preview.png",
        recompiled_dir / "frame_preview.png",
        check_palette=False,
    )
    assert {n["id"]: n["rect"] for n in artifacts["trace"]["nodes"]} == {
        n["id"]: n["rect"] for n in recompiled["trace"]["nodes"]
    }

    # 180-degree display rotation parity
    cli_runner(
        [
            "compile",
            str(out_dir / "ui_document.json"),
            "--display",
            "inky-7.3",
            "--rotation",
            "180",
            "--out",
            str(rotated_dir),
        ]
    ).assert_ok("WF1 compile --rotation 180")
    assert_valid_render_artifacts(
        rotated_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    assert_images_180_rotated(out_dir / "frame_hw.png", rotated_dir / "frame_hw.png")
    assert_images_180_rotated(out_dir / "frame_preview.png", rotated_dir / "frame_preview.png")


# ---------------------------------------------------------------------------
# WF2 — Severe Storm Alert Takeover on 800×480 Spectra 6
# ---------------------------------------------------------------------------


def test_wf2_severe_storm_alert_takeover_spectra6(
    cli_runner: Any,
    tmp_path: Path,
) -> None:
    """WF2: Severe storm takeover in auto & weather modes vs sunny baseline + multi-profile."""
    sunny_dir = tmp_path / "wf2_sunny_auto"
    storm_auto_dir = tmp_path / "wf2_storm_auto"
    storm_weather_dir = tmp_path / "wf2_storm_weather"

    cli_runner(
        [
            "render",
            "--mode",
            "auto",
            "--fixture",
            "weather_sunny",
            "--offline",
            "--display",
            "inky-7.3",
            "--out",
            str(sunny_dir),
            "--json",
        ]
    ).assert_ok("WF2 sunny baseline")
    cli_runner(
        [
            "render",
            "--mode",
            "auto",
            "--fixture",
            "weather_storm",
            "--offline",
            "--display",
            "inky-7.3",
            "--out",
            str(storm_auto_dir),
            "--json",
        ]
    ).assert_ok("WF2 storm auto takeover")
    cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_storm",
            "--offline",
            "--display",
            "inky-7.3",
            "--out",
            str(storm_weather_dir),
            "--json",
        ]
    ).assert_ok("WF2 storm weather mode")

    sunny_info = assert_valid_render_artifacts(
        sunny_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    assert sunny_info["document"]["mode"] in ALL_MODES
    _assert_strict_valid(cli_runner, sunny_dir / "ui_document.json", "WF2 validate sunny")

    storm_cues = ("storm", "thunder", "alert", "warn", "rain", "wind", "weather")
    signal_inks = {2, 3, 4}  # YELLOW, RED, BLUE in DESATURATED_PALETTE

    for label, target_dir in (
        ("storm_auto", storm_auto_dir),
        ("storm_weather", storm_weather_dir),
    ):
        info = assert_valid_render_artifacts(
            target_dir,
            expected_profile="inky-7.3",
            expected_size=(800, 480),
            expect_debug=False,
        )
        assert info["document"]["mode"] in ALL_MODES
        _assert_strict_valid(cli_runner, target_dir / "ui_document.json", f"WF2 validate {label}")

        used_indices = set(info["hw"]["used_indices"])
        assert len(used_indices) >= 3, (
            f"WF2 {label} expected >=3 physical inks for alert presentation, got {used_indices}"
        )
        assert used_indices & signal_inks, (
            f"WF2 {label} expected vivid alert/signal ink in {signal_inks}, got {used_indices}"
        )

        comp_types = {c["type"] for c in info["document"]["components"]}
        assert comp_types & {"banner", "weather_hero", "badge"}, (
            f"WF2 {label} expected alert/weather component in AST, got {comp_types}"
        )
        doc_lower = json.dumps(info["document"]).lower()
        assert any(cue in doc_lower for cue in storm_cues), (
            f"WF2 {label} AST missing storm/weather semantic cues"
        )

    assert _pixel_buffer_digest(storm_auto_dir / "frame_hw.png") != _pixel_buffer_digest(
        sunny_dir / "frame_hw.png"
    ), "WF2 storm takeover frame must visually differ from sunny baseline"

    # Responsive storm rendering on compact 4.0" and large 13.3" Spectra 6 displays
    for profile in ("inky-4.0", "inky-13.3"):
        resp_dir = tmp_path / f"wf2_storm_{profile}"
        cli_runner(
            [
                "render",
                "--mode",
                "weather",
                "--fixture",
                "weather_storm",
                "--offline",
                "--display",
                profile,
                "--out",
                str(resp_dir),
            ]
        ).assert_ok(f"WF2 storm on {profile}")
        assert_valid_render_artifacts(
            resp_dir,
            expected_profile=profile,
            expected_size=DISPLAY_PROFILES[profile],
            expect_debug=False,
        )
        _assert_strict_valid(cli_runner, resp_dir / "ui_document.json", f"WF2 validate {profile}")


# ---------------------------------------------------------------------------
# WF3 — Deep Work Pomodoro Cockpit + Custom AST Authoring Workflow
# ---------------------------------------------------------------------------


def test_wf3_deep_work_pomodoro_cockpit_and_custom_ast_authoring(
    cli_runner: Any,
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    """WF3: Catalog export -> focus_hud -> negative validation -> 19-type AST compile."""
    # Step 1: Export wire JSON schema and Markdown catalog reference
    schema_path = tmp_path / "catalog_schema.json"
    md_path = tmp_path / "catalog_ref.md"
    cli_runner(["catalog", "--format", "json-schema", "--out", str(schema_path)]).assert_ok(
        "WF3 catalog json-schema"
    )
    cli_runner(["catalog", "--format", "markdown", "--out", str(md_path)]).assert_ok(
        "WF3 catalog markdown"
    )

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert _scan_forbidden_schema_keywords(schema) == []
    assert ALL_COMPONENT_TYPES.issubset(_collect_schema_type_literals(schema))

    md_text = md_path.read_text(encoding="utf-8")
    missing_md_types = {t for t in ALL_COMPONENT_TYPES if t not in md_text}
    assert not missing_md_types, f"WF3 Markdown catalog missing component types: {missing_md_types}"

    # Step 2: Built-in focus_hud with fixture, dynamic-UTC .ics, and dynamic-UTC schedule.json
    focus_fixture_dir = tmp_path / "wf3_focus_fixture"
    cli_runner(
        [
            "render",
            "--mode",
            "focus_hud",
            "--fixture",
            "focus_deep_work",
            "--offline",
            "--display",
            "inky-7.3",
            "--out",
            str(focus_fixture_dir),
            "--json",
        ]
    ).assert_ok("WF3 focus_hud fixture")
    assert_valid_render_artifacts(
        focus_fixture_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    _assert_strict_valid(cli_runner, focus_fixture_dir / "ui_document.json", "WF3 focus fixture")

    ics_path = context_file_factory.valid_ics(
        "wf3_focus.ics",
        events=_dynamic_ics_events(("Pomodoro Deep Work Sprint", "Architecture Review")),
    )
    focus_ics_dir = tmp_path / "wf3_focus_ics"
    cli_runner(
        [
            "render",
            "--mode",
            "focus_hud",
            "--offline",
            "--context-file",
            str(ics_path),
            "--display",
            "inky-7.3",
            "--out",
            str(focus_ics_dir),
        ]
    ).assert_ok("WF3 focus_hud .ics")
    assert_valid_render_artifacts(
        focus_ics_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    _assert_strict_valid(cli_runner, focus_ics_dir / "ui_document.json", "WF3 focus .ics")

    now = datetime.now(UTC)
    sched_path = context_file_factory.valid_schedule_json(
        "wf3_schedule.json",
        payload={
            "date": now.strftime("%Y-%m-%d"),
            "events": [
                {
                    "time": (now + timedelta(hours=1)).strftime("%H:%M"),
                    "title": "Deep Focus Session",
                    "location": "Desk",
                    "status": "upcoming",
                }
            ],
            "focus": {
                "goal": "Finish custom AST authoring",
                "minutes_remaining": 40,
                "completed_sessions": 3,
            },
            "notes": ["Mute notifications"],
        },
    )
    focus_json_dir = tmp_path / "wf3_focus_json"
    cli_runner(
        [
            "render",
            "--mode",
            "focus_hud",
            "--offline",
            "--context-file",
            str(sched_path),
            "--display",
            "inky-7.3",
            "--out",
            str(focus_json_dir),
        ]
    ).assert_ok("WF3 focus_hud schedule.json")
    assert_valid_render_artifacts(
        focus_json_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    _assert_strict_valid(cli_runner, focus_json_dir / "ui_document.json", "WF3 focus schedule.json")

    # Step 3: Negative authoring errors caught by validate --strict --json
    for bad_name, bad_doc in (
        ("unsafe_qr.json", unsafe_qr_doc("javascript:alert(1)")),
        ("extra_field.json", extra_field_doc("component")),
    ):
        bad_path = write_doc_json(tmp_path, bad_doc, bad_name)
        bad_res = cli_runner(["validate", str(bad_path), "--strict", "--json"]).assert_exit(
            1, f"WF3 negative validate {bad_name}"
        )
        bad_report = bad_res.json_stdout()
        assert bad_report["valid"] is False
        assert len(bad_report.get("errors", [])) >= 1

    # Step 4: Bespoke 19-component AST compiled on both inky-7.3 and inky-4.0 + 180-deg parity
    ks_doc = kitchen_sink_all_19_components_doc()
    ks_path = write_doc_json(tmp_path, ks_doc, "wf3_kitchen_sink.json")
    _assert_strict_valid(cli_runner, ks_path, "WF3 validate kitchen_sink")

    ks_73_dir = tmp_path / "wf3_ks_73"
    ks_40_dir = tmp_path / "wf3_ks_40"
    ks_73_rot_dir = tmp_path / "wf3_ks_73_rot180"

    for profile, out_dir in (("inky-7.3", ks_73_dir), ("inky-4.0", ks_40_dir)):
        cli_runner(
            [
                "compile",
                str(ks_path),
                "--display",
                profile,
                "--strict",
                "--debug-boxes",
                "--out",
                str(out_dir),
            ]
        ).assert_ok(f"WF3 compile kitchen_sink on {profile}")
        ks_info = assert_valid_render_artifacts(
            out_dir,
            expected_profile=profile,
            expected_size=DISPLAY_PROFILES[profile],
            expect_debug=True,
        )
        assert {n["type"] for n in ks_info["trace"]["nodes"]} == ALL_COMPONENT_TYPES

    cli_runner(
        [
            "compile",
            str(ks_path),
            "--display",
            "inky-7.3",
            "--strict",
            "--rotation",
            "180",
            "--out",
            str(ks_73_rot_dir),
        ]
    ).assert_ok("WF3 compile kitchen_sink --rotation 180")
    assert_valid_render_artifacts(
        ks_73_rot_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    assert_images_180_rotated(ks_73_dir / "frame_hw.png", ks_73_rot_dir / "frame_hw.png")
    assert_images_180_rotated(ks_73_dir / "frame_preview.png", ks_73_rot_dir / "frame_preview.png")


# ---------------------------------------------------------------------------
# WF4 — Coffee-Table Paperzine with Scannable QR Code Verification
# ---------------------------------------------------------------------------


def test_wf4_coffee_table_paperzine_with_scannable_qr_verification(
    cli_runner: Any,
    tmp_path: Path,
) -> None:
    """WF4: Paperzine edition & QR companion card pass ISO 18004 crispness + live libzbar decode."""
    zine_dir = tmp_path / "wf4_paperzine"
    cli_runner(
        [
            "render",
            "--mode",
            "paperzine",
            "--fixture",
            "paperzine_space",
            "--offline",
            "--display",
            "inky-7.3",
            "--out",
            str(zine_dir),
            "--json",
        ]
    ).assert_ok("WF4 render paperzine_space")

    zine_info = assert_valid_render_artifacts(
        zine_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=False,
    )
    _assert_strict_valid(cli_runner, zine_dir / "ui_document.json", "WF4 validate paperzine")

    # Verify every qr_code component emitted by paperzine_space on both HW and preview PNGs
    zine_qr_comps = [c for c in zine_info["document"]["components"] if c["type"] == "qr_code"]
    for qr_comp in zine_qr_comps:
        qr_rect = zine_info["trace_info"]["nodes_by_id"][qr_comp["id"]]["rect"]
        expected_payload = qr_comp["data"]
        for png_name in ("frame_hw.png", "frame_preview.png"):
            qr_check = verify_qr_in_image(
                zine_dir / png_name,
                rect=qr_rect,
                expected_data=expected_payload,
                min_module_px=2,
                quiet_modules=2,
            )
            assert qr_check["module_px"] >= 2
            assert qr_check["version"] >= 1
            assert qr_check["decoded_all"] is not None, (
                "Expected libzbar.so.0 live QR decoder to be available"
            )
            assert qr_check["decoded"] == expected_payload

    # Dedicated Paperzine QR showcase companion card with known URL
    target_url = "https://example.com/wall-e-paperzine"
    qr_doc = qr_showcase_doc(data=target_url, label="Read Paperzine Essay")
    qr_doc_path = write_doc_json(tmp_path, qr_doc, "wf4_qr_showcase.json")
    _assert_strict_valid(cli_runner, qr_doc_path, "WF4 validate qr_showcase")

    qr_dir = tmp_path / "wf4_qr_compiled"
    cli_runner(
        [
            "compile",
            str(qr_doc_path),
            "--display",
            "inky-7.3",
            "--strict",
            "--out",
            str(qr_dir),
        ]
    ).assert_ok("WF4 compile qr_showcase")

    qr_artifacts = assert_valid_render_artifacts(
        qr_dir,
        expected_profile="inky-7.3",
        expected_size=(800, 480),
        expect_debug=False,
    )
    qr_main_rect = qr_artifacts["trace_info"]["nodes_by_id"]["qr_main"]["rect"]

    for png_name in ("frame_hw.png", "frame_preview.png"):
        info = verify_qr_in_image(
            qr_dir / png_name,
            rect=qr_main_rect,
            expected_data=target_url,
            min_module_px=2,
            quiet_modules=2,
        )
        assert info["module_px"] >= 2
        assert info["modules"] >= 21 and (info["modules"] - 21) % 4 == 0
        assert info["version"] >= 1
        assert info["decoded_all"] is not None, (
            "Expected libzbar.so.0 live QR decoder to be available"
        )
        assert info["decoded"] == target_url

    # Full-frame scan (rect=None) on hardware frame
    full_scan = verify_qr_in_image(
        qr_dir / "frame_hw.png",
        rect=None,
        expected_data=target_url,
        min_module_px=2,
        quiet_modules=2,
    )
    assert full_scan["decoded_all"] is not None
    assert full_scan["decoded"] == target_url


# ---------------------------------------------------------------------------
# WF5 — 24-Hour Auto-Mode Day Progression, Rainy Commute & Voice-to-UI
# ---------------------------------------------------------------------------


def test_wf5_24h_auto_mode_day_progression_commute_and_voice_to_ui(
    cli_runner: Any,
    wav_factory: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    """WF5: 5-stage 24h auto day progression + blocked-network commute + offline/proxy WAV voice."""
    day_stages = (
        "morning_busy",
        "focus_deep_work",
        "commute_rainy",
        "weather_storm",
        "paperzine_space",
    )
    stage_pixel_digests: set[str] = set()

    for idx, fixture in enumerate(day_stages):
        stage_dir = tmp_path / f"wf5_stage_{idx}_{fixture}"
        res = cli_runner(
            [
                "render",
                "--mode",
                "auto",
                "--fixture",
                fixture,
                "--offline",
                "--display",
                "inky-7.3",
                "--out",
                str(stage_dir),
                "--json",
            ]
        ).assert_ok(f"WF5 auto stage {fixture}")
        assert isinstance(res.json_stdout(), dict)

        info = assert_valid_render_artifacts(
            stage_dir, expected_profile="inky-7.3", expected_size=(800, 480)
        )
        assert info["document"]["mode"] in ALL_MODES
        _assert_strict_valid(cli_runner, stage_dir / "ui_document.json", f"WF5 validate {fixture}")
        stage_pixel_digests.add(_pixel_buffer_digest(stage_dir / "frame_hw.png"))

    assert len(stage_pixel_digests) >= 3, (
        f"WF5 expected >=3 distinct rendered frames across 5 day stages, "
        f"got {len(stage_pixel_digests)}"
    )

    # Rainy commute + --agentic-tools under blocked network fallback (no --offline)
    commute_dir = tmp_path / "wf5_commute_blocked"
    commute_res = cli_runner(
        [
            "render",
            "--mode",
            "commute_glance",
            "--fixture",
            "commute_rainy",
            "--agentic-tools",
            "--display",
            "inky-7.3",
            "--out",
            str(commute_dir),
            "--json",
        ],
        env_overrides=_proxy_env(closed_loopback_proxy),
    ).assert_ok("WF5 rainy commute + --agentic-tools under blocked network")
    assert isinstance(commute_res.json_stdout(), dict)
    assert_valid_render_artifacts(
        commute_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    _assert_strict_valid(cli_runner, commute_dir / "ui_document.json", "WF5 validate commute")

    # Voice-to-UI multimodal WAV workflow under BOTH --offline and blocked-network fallback
    wav_path = wav_factory.tone("evening_voice.wav", duration_s=0.5)
    voice_offline_dir = tmp_path / "wf5_voice_offline"
    voice_proxy_dir = tmp_path / "wf5_voice_proxy"

    voice_offline = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--audio",
            str(wav_path),
            "--prompt",
            "Evening reading queue and tomorrow rain check",
            "--offline",
            "--display",
            "inky-7.3",
            "--out",
            str(voice_offline_dir),
            "--json",
        ]
    ).assert_ok("WF5 voice WAV prompt --offline")
    assert isinstance(voice_offline.json_stdout(), dict)
    assert_valid_render_artifacts(
        voice_offline_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    _assert_strict_valid(
        cli_runner, voice_offline_dir / "ui_document.json", "WF5 validate voice offline"
    )

    voice_proxy = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--audio",
            str(wav_path),
            "--prompt",
            "Evening reading queue and tomorrow rain check",
            "--display",
            "inky-7.3",
            "--out",
            str(voice_proxy_dir),
            "--json",
        ],
        env_overrides=_proxy_env(closed_loopback_proxy),
    ).assert_ok("WF5 voice WAV prompt under blocked network fallback")
    assert isinstance(voice_proxy.json_stdout(), dict)
    assert_valid_render_artifacts(
        voice_proxy_dir, expected_profile="inky-7.3", expected_size=(800, 480)
    )
    _assert_strict_valid(
        cli_runner, voice_proxy_dir / "ui_document.json", "WF5 validate voice proxy"
    )


# ---------------------------------------------------------------------------
# WF6 — Raspberry Pi Deployment & Project 1 + Project 2 Coexistence Workflow
# ---------------------------------------------------------------------------


def test_wf6_pi_deployment_and_project1_project2_coexistence(
    cli_runner: Any,
    project1_shim_factory: Any,
    repo_root: Path,
    genui_root: Path,
    tmp_path: Path,
) -> None:
    """WF6: Verify P1 must-fixes (F00a-F00c), P2 Pi deployment & off-Pi guards, and P1 integrity."""
    expected_digests = {
        **IMMUTABLE_PROJECT1_SHA256,
        ".gitignore": _ROOT_GITIGNORE_SHA256,
    }
    had_images_before = (repo_root / "images").exists()
    had_genui_out_before = (repo_root / "genui_out").exists()

    # Step 1: Pre-flight immutable Project 1 baseline check
    for rel_path, expected_sha in expected_digests.items():
        assert sha256_file(repo_root / rel_path) == expected_sha, (
            f"WF6 pre-flight integrity failure on {rel_path}"
        )

    # Step 2a: F00a GPIO bounce / busy-queue drain in Project 1 brain.py
    shim_gpio = project1_shim_factory(counter=0)
    gpio_res = shim_gpio.run_python(
        "import json, brain\n"
        "triggers, fallbacks = [], []\n"
        "brain.trigger_brain = lambda: triggers.append(1)\n"
        "brain.record_audio = lambda: (fallbacks.append(1), False)[1]\n"
        "eof = None\n"
        "try:\n"
        "    brain.main()\n"
        "except KeyboardInterrupt as exc:\n"
        "    eof = str(exc)\n"
        "print('RESULT=' + json.dumps({'triggers': len(triggers), "
        "'fallbacks': len(fallbacks), 'eof': eof}))\n",
        env_overrides={"WALL_E_GPIO_EVENTS": "[[5, 5, 5], [5], [5], null, [5]]"},
    ).assert_ok("WF6 Project 1 F00a GPIO drain")
    result_line = next(
        (line for line in gpio_res.stdout.splitlines() if line.startswith("RESULT=")),
        None,
    )
    assert result_line is not None, f"Missing RESULT line in stdout: {gpio_res.stdout!r}"
    gpio_payload = json.loads(result_line.removeprefix("RESULT="))
    assert gpio_payload == {"triggers": 2, "fallbacks": 0, "eof": "EOF_GPIO_EVENTS"}

    # Step 2b: F00b GA model default, override, and static check on .env.example & labs/brain_mac.py
    shim_model = project1_shim_factory(env_file_content="GEMINI_API_KEY=dummy\n", counter=1)
    default_model = shim_model.run_python(
        "import brain; print(brain.MODEL_ID)",
        env_overrides={"GENUI_MODEL_ID": "genui-only-model"},
    ).assert_ok("WF6 Project 1 F00b default model")
    assert default_model.stdout.strip() == "gemini-3.1-flash-image"

    override_model = shim_model.run_python(
        "import brain; print(brain.MODEL_ID)",
        env_overrides={"MODEL_ID": "custom-p1-ga-model"},
    ).assert_ok("WF6 Project 1 F00b override model")
    assert override_model.stdout.strip() == "custom-p1-ga-model"

    for p1_rel in (".env.example", "labs/brain_mac.py"):
        content = (repo_root / p1_rel).read_text(encoding="utf-8")
        assert "gemini-3.1-flash-image" in content, f"{p1_rel} missing GA model"
        assert "gemini-3.1-flash-image-preview" not in content, (
            f"{p1_rel} still references deprecated preview model"
        )

    # Step 2c: F00c play_sound loop exit-on-failure & shell-injection quoting
    shim_sound = project1_shim_factory(aplay_exit_code=1, aplay_sleep_s=0.0, counter=2)
    injected_hw = "plughw:CARD=USB Audio; echo INJECTED"
    sound_res = shim_sound.run_python(
        "import brain\n"
        "proc = brain.play_sound('processing.wav', loop=True)\n"
        "assert proc is not None\n"
        "rc = proc.wait(timeout=5)\n"
        "print(rc)\n",
        env_overrides={"SPEAKER_HW": injected_hw},
    ).assert_ok("WF6 Project 1 F00c play_sound loop safety")
    assert sound_res.duration_s < 3.0, f"play_sound loop hung ({sound_res.duration_s:.2f}s)"
    # Under POSIX sh (`while aplay -D "$1" "$2"; do :; done`), immediate condition failure
    # on iteration 1 skips the loop body and exits promptly with status 0 (matches M1 brain.py).
    assert int(sound_res.stdout.strip().splitlines()[-1]) == 0
    assert "INJECTED" not in sound_res.stdout

    argv_lines = [
        json.loads(line)
        for line in shim_sound.aplay_argv_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(argv_lines) == 1, f"Expected immediate exit after 1 failed aplay, got {argv_lines}"
    assert argv_lines[0] == ["-D", injected_hw, "sounds/processing.wav"]

    # Step 3: Project 2 Pi deployment artifacts & off-Pi hardware guards
    pyproject_text = (genui_root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.12"' in pyproject_text
    assert (genui_root / ".python-version").read_text(encoding="utf-8").strip().startswith("3.12")
    assert (genui_root / ".env.example").is_file()
    assert (genui_root / "README.md").is_file() and (genui_root / "README.md").stat().st_size > 100

    unit_path = genui_root / "wall_e_ui.service"
    assert unit_path.is_file()
    unit_cfg = configparser.ConfigParser(interpolation=None, strict=False)
    unit_cfg.read_string(unit_path.read_text(encoding="utf-8"))
    assert "wall-e.service" in unit_cfg.get("Unit", "Conflicts", fallback="")
    assert "daemon" in unit_cfg.get("Service", "ExecStart", fallback="")

    daemon_dir = tmp_path / "wf6_daemon_once"
    cli_runner(
        [
            "daemon",
            "--once",
            "--offline",
            "--fixture",
            "morning_busy",
            "--display",
            "inky-7.3",
            "--push-inky",
            "--out",
            str(daemon_dir),
        ]
    ).assert_ok("WF6 daemon --once --push-inky off-Pi graceful skip")
    assert_valid_render_artifacts(daemon_dir, expected_profile="inky-7.3", expected_size=(800, 480))

    req_dir = tmp_path / "wf6_require_inky"
    cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--push-inky",
            "--require-inky",
            "--out",
            str(req_dir),
        ]
    ).assert_exit(1, "WF6 render --push-inky --require-inky off-Pi must exit 1")

    # Step 4: Post-flight Project 1 integrity check
    for rel_path, expected_sha in expected_digests.items():
        assert sha256_file(repo_root / rel_path) == expected_sha, (
            f"WF6 post-flight integrity failure on {rel_path}"
        )
    if not had_images_before:
        assert not (repo_root / "images").exists(), "WF6 created stray images/ in repo_root"
    if not had_genui_out_before:
        assert not (repo_root / "genui_out").exists(), "WF6 created stray genui_out/ in repo_root"
