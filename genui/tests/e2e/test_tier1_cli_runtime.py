"""Tier 1 opaque-box E2E tests for CLI, Hardware Backends, Preview Server & Daemon (F17-F20).

Covers happy-path behavior for:
- F17: FileSimulatorBackend full artifacts, --push-inky graceful off-Pi skip, --dry-run safety.
- F18: --help on root & all 6 subcommands, render --json, compile & validate exit 0.
- F19: Live preview server HTML, /api/state, /api/frame/{preview,hw,debug}, /api/document,
       /api/trace, POST /api/render, POST /api/button/{a|b|c|d}.
- F20: daemon --once offline artifacts, wall_e_ui.service valid INI + Conflicts=wall-e.service,
       standalone genui/pyproject.toml, .python-version, and README.md checks.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
"""

from __future__ import annotations

import configparser
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    AMBIENT_MODES,
    THEME_STYLES,
    CLIResult,
    PreviewServerHandle,
    assert_valid_debug_png,
    assert_valid_hw_png,
    assert_valid_layout_trace,
    assert_valid_preview_png,
    assert_valid_render_artifacts,
)
from sample_docs import minimal_valid_doc, write_doc_json

pytestmark = pytest.mark.tier1


def _assert_no_traceback(res: CLIResult) -> None:
    combined = (res.stdout + "\n" + res.stderr).lower()
    assert "traceback (most recent call last)" not in combined, (
        f"Unexpected Python traceback in CLI output:\n{res.stderr}"
    )


# ---------------------------------------------------------------------------
# F17: Hardware Display Backends & Refresh Safety
# ---------------------------------------------------------------------------


def test_f17_file_simulator_emits_full_artifact_set(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "sim_artifacts"
    res = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok("FileSimulatorBackend render")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


def test_f17_push_inky_skips_gracefully_off_pi(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "push_inky_off_pi"
    res = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_dir),
            "--push-inky",
        ]
    )
    res.assert_ok("--push-inky must skip gracefully off-Pi without --require-inky")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


def test_f17_dry_run_succeeds_cleanly_without_hardware_or_network(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "dry_run_out"
    res = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--dry-run",
            "--push-inky",
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    res.assert_ok("render --dry-run --push-inky")
    _assert_no_traceback(res)

    payload = res.json_stdout()
    assert isinstance(payload, dict) and payload
    if "pushed" in payload:
        assert payload["pushed"] is False
    if isinstance(payload.get("push"), dict) and "pushed" in payload["push"]:
        assert payload["push"]["pushed"] is False

    if (out_dir / "frame_hw.png").exists():
        assert_valid_render_artifacts(out_dir)


# ---------------------------------------------------------------------------
# F18: Unified CLI
# ---------------------------------------------------------------------------


def test_f18_root_and_all_six_subcommand_help_flags(
    cli_runner: Callable[..., CLIResult],
) -> None:
    root_res = cli_runner(["--help"])
    root_res.assert_ok("root --help")
    _assert_no_traceback(root_res)
    root_help = (root_res.stdout + "\n" + root_res.stderr).lower()
    subcommands = ("render", "compile", "validate", "catalog", "preview", "daemon")
    for sub in subcommands:
        assert sub in root_help, f"Expected subcommand {sub!r} documented in root --help"

    for sub in subcommands:
        sub_res = cli_runner([sub, "--help"])
        sub_res.assert_ok(f"{sub} --help")
        _assert_no_traceback(sub_res)
        sub_help = (sub_res.stdout + "\n" + sub_res.stderr).lower()
        assert "usage" in sub_help or sub in sub_help, (
            f"Expected usage information in `{sub} --help` output"
        )


def test_f18_render_json_emits_valid_json_stdout(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "render_json"
    res = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "morning_busy",
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    res.assert_ok("render --json")
    _assert_no_traceback(res)
    payload = res.json_stdout()
    assert isinstance(payload, dict) and payload, "render --json must emit a non-empty JSON object"
    assert_valid_render_artifacts(out_dir)


def test_f18_compile_and_validate_valid_document_exit_zero(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    doc_path = write_doc_json(tmp_path, minimal_valid_doc(), "minimal.json")

    val_res = cli_runner(["validate", str(doc_path), "--json"])
    val_res.assert_ok("validate minimal_valid_doc")
    _assert_no_traceback(val_res)
    report = val_res.json_stdout()
    assert report["valid"] is True
    assert report["errors"] == []

    out_dir = tmp_path / "compiled_out"
    comp_res = cli_runner(["compile", str(doc_path), "--out", str(out_dir), "--debug-boxes"])
    comp_res.assert_ok("compile minimal_valid_doc --debug-boxes")
    _assert_no_traceback(comp_res)
    assert_valid_render_artifacts(out_dir, expect_debug=True)


# ---------------------------------------------------------------------------
# F19: Interactive Local Web Preview Server
# ---------------------------------------------------------------------------


def test_f19_preview_root_serves_interactive_html(
    preview_server_factory: Callable[..., PreviewServerHandle],
) -> None:
    server = preview_server_factory()
    res = server.get("/")
    assert res.status == 200, f"GET / failed with {res.status}\n{server.logs()}"
    assert "text/html" in res.header("content-type").lower()

    html = res.text()
    html_lower = html.lower()
    assert "<html" in html_lower or "<!doctype html" in html_lower
    assert "<button" in html_lower or "/api/button" in html_lower, (
        "Expected interactive button controls in preview HTML"
    )
    assert any(
        token in html_lower for token in ("/api/frame", "/api/render", "preview", "fixture", "mode")
    ), "Expected preview frame/mode/fixture controls in root HTML"


def test_f19_preview_api_state_returns_valid_json(
    preview_server_factory: Callable[..., PreviewServerHandle],
) -> None:
    server = preview_server_factory()
    res = server.get("/api/state")
    assert res.status == 200
    assert "application/json" in res.header("content-type").lower()
    state = res.json()
    assert isinstance(state, dict) and state


def test_f19_preview_api_frame_preview_returns_calibrated_rgb_png(
    preview_server_factory: Callable[..., PreviewServerHandle],
    tmp_path: Path,
) -> None:
    server = preview_server_factory()
    res = server.get("/api/frame/preview")
    assert res.status == 200
    assert "image/png" in res.header("content-type").lower()

    preview_path = tmp_path / "api_preview.png"
    preview_path.write_bytes(res.body)
    assert_valid_preview_png(preview_path, (800, 480))


def test_f19_preview_api_frame_hw_returns_6color_p_mode_png(
    preview_server_factory: Callable[..., PreviewServerHandle],
    tmp_path: Path,
) -> None:
    server = preview_server_factory()
    res = server.get("/api/frame/hw")
    assert res.status == 200
    assert "image/png" in res.header("content-type").lower()

    hw_path = tmp_path / "api_hw.png"
    hw_path.write_bytes(res.body)
    assert_valid_hw_png(hw_path, (800, 480))


def test_f19_preview_api_frame_debug_returns_wireframe_png(
    preview_server_factory: Callable[..., PreviewServerHandle],
    tmp_path: Path,
) -> None:
    server = preview_server_factory()
    prev_res = server.get("/api/frame/preview")
    assert prev_res.status == 200
    dbg_res = server.get("/api/frame/debug")
    assert dbg_res.status == 200
    assert "image/png" in dbg_res.header("content-type").lower()

    prev_path = tmp_path / "api_prev_for_dbg.png"
    dbg_path = tmp_path / "api_debug.png"
    prev_path.write_bytes(prev_res.body)
    dbg_path.write_bytes(dbg_res.body)
    assert_valid_debug_png(dbg_path, (800, 480), preview_path=prev_path)


def test_f19_preview_api_document_and_trace_are_valid_and_consistent(
    preview_server_factory: Callable[..., PreviewServerHandle],
) -> None:
    server = preview_server_factory()
    doc_res = server.get("/api/document")
    assert doc_res.status == 200
    doc = doc_res.json()
    assert isinstance(doc, dict)
    assert doc.get("schema_version") == "1.0"
    assert isinstance(doc.get("root_id"), str) and doc["root_id"]
    assert isinstance(doc.get("components"), list) and len(doc["components"]) >= 1

    trace_res = server.get("/api/trace")
    assert trace_res.status == 200
    trace = trace_res.json()
    assert isinstance(trace, dict)
    assert_valid_layout_trace(trace, "inky-7.3", (800, 480), doc_dict=doc)


def test_f19_preview_post_render_updates_state_document_and_frame(
    preview_server_factory: Callable[..., PreviewServerHandle],
    tmp_path: Path,
) -> None:
    server = preview_server_factory(
        extra_args=("--offline", "--fixture", "morning_busy", "--mode", "morning_brief")
    )
    initial_hw = server.get("/api/frame/hw")
    assert initial_hw.status == 200

    post_res = server.post(
        "/api/render",
        json_body={"mode": "weather", "fixture": "weather_storm", "offline": True},
    )
    assert post_res.status == 200, (
        f"POST /api/render failed ({post_res.status}): {post_res.text()}\n{server.logs()}"
    )
    assert isinstance(post_res.json(), dict)

    doc_after = server.get("/api/document").json()
    assert doc_after["mode"] == "weather"

    hw_after = server.get("/api/frame/hw")
    assert hw_after.status == 200
    assert hw_after.body != initial_hw.body, (
        "POST /api/render switching to weather_storm must update /api/frame/hw image bytes"
    )
    hw_path = tmp_path / "updated_hw.png"
    hw_path.write_bytes(hw_after.body)
    assert_valid_hw_png(hw_path, (800, 480))

    trace_after = server.get("/api/trace").json()
    assert_valid_layout_trace(trace_after, "inky-7.3", (800, 480), doc_dict=doc_after)


def test_f19_preview_post_buttons_a_b_c_d_handle_all_four_controls(
    preview_server_factory: Callable[..., PreviewServerHandle],
    tmp_path: Path,
) -> None:
    server = preview_server_factory(
        extra_args=("--offline", "--fixture", "morning_busy", "--mode", "morning_brief")
    )
    doc_initial = server.get("/api/document").json()
    initial_mode = doc_initial["mode"]

    # Button A: cycle mode across AMBIENT_MODES
    res_a = server.post("/api/button/a")
    assert res_a.status == 200, f"Button A failed: {res_a.status} {res_a.text()}"
    assert isinstance(res_a.json(), dict)
    doc_after_a = server.get("/api/document").json()
    assert doc_after_a["mode"] in AMBIENT_MODES
    assert doc_after_a["mode"] != initial_mode, "Button A must cycle to a different ambient mode"

    # Button B: force re-render cleanly
    res_b = server.post("/api/button/b")
    assert res_b.status == 200, f"Button B failed: {res_b.status} {res_b.text()}"
    assert isinstance(res_b.json(), dict)
    hw_after_b = server.get("/api/frame/hw")
    assert hw_after_b.status == 200
    hw_b_path = tmp_path / "btn_b_hw.png"
    hw_b_path.write_bytes(hw_after_b.body)
    assert_valid_hw_png(hw_b_path, (800, 480))

    # Button C: cycle theme.style across editorial / swiss_grid / poster
    style_before_c = server.get("/api/document").json()["theme"]["style"]
    res_c = server.post("/api/button/c")
    assert res_c.status == 200, f"Button C failed: {res_c.status} {res_c.text()}"
    assert isinstance(res_c.json(), dict)
    doc_after_c = server.get("/api/document").json()
    assert doc_after_c["theme"]["style"] in THEME_STYLES
    assert doc_after_c["theme"]["style"] != style_before_c, (
        "Button C must cycle theme.style across editorial/swiss_grid/poster"
    )

    # Button D: Voice-to-UI (must respond cleanly without HTTP 500 off-Pi)
    res_d = server.post("/api/button/d")
    assert res_d.status in (200, 400, 409, 501), (
        f"Button D returned unexpected status {res_d.status}: {res_d.text()}"
    )
    assert isinstance(res_d.json(), dict)

    # Server stays healthy after all 4 button presses
    state_res = server.get("/api/state")
    assert state_res.status == 200
    assert isinstance(state_res.json(), dict)


# ---------------------------------------------------------------------------
# F20: Pi Daemon, Standalone Systemd Unit & Project 2 Packaging/Docs
# ---------------------------------------------------------------------------


def test_f20_daemon_once_offline_writes_complete_artifacts_and_exits_zero(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "daemon_once_out"
    res = cli_runner(
        [
            "daemon",
            "--once",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok("daemon --once --offline")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


def test_f20_wall_e_ui_service_valid_ini_with_wall_e_conflict(
    genui_root: Path,
) -> None:
    service_path = genui_root / "wall_e_ui.service"
    assert service_path.is_file(), f"Missing standalone systemd unit: {service_path}"

    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.read(service_path, encoding="utf-8")

    for section in ("Unit", "Service", "Install"):
        assert parser.has_section(section), f"wall_e_ui.service missing [{section}] section"

    conflicts = parser.get("Unit", "conflicts", fallback="")
    assert "wall-e.service" in conflicts, (
        f"Expected [Unit] Conflicts=wall-e.service, got {conflicts!r}"
    )

    exec_start = parser.get("Service", "execstart", fallback="")
    assert "genui" in exec_start and "daemon" in exec_start, (
        f"Expected [Service] ExecStart to invoke genui daemon, got {exec_start!r}"
    )

    restart = parser.get("Service", "restart", fallback="").strip()
    assert restart, "Expected [Service] Restart directive to be configured"

    wanted_by = parser.get("Install", "wantedby", fallback="")
    assert "multi-user.target" in wanted_by, (
        f"Expected [Install] WantedBy=multi-user.target, got {wanted_by!r}"
    )


def test_f20_standalone_pyproject_and_readme_packaging_checks(
    genui_root: Path,
) -> None:
    pyproject_path = genui_root / "pyproject.toml"
    assert pyproject_path.is_file(), f"Missing standalone {pyproject_path}"
    data: dict[str, Any] = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

    project = data.get("project", {})
    assert isinstance(project, dict)
    req_py = str(project.get("requires-python", ""))
    assert ">=3.12" in req_py, f"Expected requires-python >=3.12, got {req_py!r}"

    core_deps = [str(d).lower() for d in project.get("dependencies", [])]
    assert any(d.startswith("pillow") for d in core_deps), (
        f"Expected pillow in core dependencies: {core_deps}"
    )
    assert any(d.startswith("pydantic") for d in core_deps), (
        f"Expected pydantic in core dependencies: {core_deps}"
    )
    assert not any(d.startswith("inky") for d in core_deps), (
        f"Hardware-only 'inky' must be optional, not in core dependencies: {core_deps}"
    )

    scripts = project.get("scripts", {})
    assert isinstance(scripts, dict) and "genui" in scripts, (
        f"Expected [project.scripts] entry 'genui', got {scripts}"
    )

    py_ver_path = genui_root / ".python-version"
    assert py_ver_path.is_file(), f"Missing {py_ver_path}"
    py_ver = py_ver_path.read_text(encoding="utf-8").strip()
    assert py_ver.startswith("3.12"), f"Expected genui/.python-version 3.12.x, got {py_ver!r}"

    readme_path = genui_root / "README.md"
    assert readme_path.is_file(), f"Missing standalone Project 2 README: {readme_path}"
    readme_text = readme_path.read_text(encoding="utf-8").strip()
    assert len(readme_text) >= 200, "Expected substantive genui/README.md documentation"
    assert "genui" in readme_text.lower()
