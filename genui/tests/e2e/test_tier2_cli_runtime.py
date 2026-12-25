"""Tier 2 opaque-box E2E boundary & corner-case tests for CLI, Hardware, Preview & Daemon (F17-F20).

Covers failure handling, safety floors, error recovery, signals, and Project 1 immutability:
- F17: --push-inky --require-inky off-Pi exit 1; GENUI_MIN_REFRESH_SECONDS validation & floor.
- F18: Unknown subcommand/flag/mode/fixture exit 2; compile missing/bad JSON exit 1;
       validate --strict rejecting orphan & illegible contrast; CLI flag overrides of GENUI_* env.
- F19: POST /api/render invalid mode/fixture/malformed JSON 4xx + healthy server;
       POST /api/button/z 4xx; 8x rapid sequential button A presses without crash.
- F20: daemon --once --buttons --sounds off-Pi degradation; continuous daemon SIGTERM shutdown
       with zero orphans; --interval / GENUI_MIN_REFRESH_SECONDS >=60s floor; immutable Project 1.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from helpers import (
    IMMUTABLE_PROJECT1_FILES,
    IMMUTABLE_PROJECT1_SHA256,
    CLIResult,
    PreviewServerHandle,
    assert_valid_hw_png,
    assert_valid_layout_trace,
    assert_valid_render_artifacts,
    build_isolated_env,
    resolve_python_bin,
    sha256_file,
)
from sample_docs import (
    illegible_contrast_doc,
    orphan_node_doc,
    unknown_type_doc,
    write_doc_json,
)

pytestmark = pytest.mark.tier2


def _assert_no_traceback(res: CLIResult) -> None:
    combined = (res.stdout + "\n" + res.stderr).lower()
    assert "traceback (most recent call last)" not in combined, (
        f"Unexpected Python traceback in CLI output:\n{res.stderr}"
    )


def _wait_for_artifacts(
    out_dir: Path,
    proc: subprocess.Popen[bytes],
    *,
    timeout: float = 15.0,
) -> bool:
    """Poll until the 4 core render artifacts exist and are non-empty, or proc exits."""
    required = ("ui_document.json", "layout_trace.json", "frame_hw.png", "frame_preview.png")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if all(
            (out_dir / name).is_file() and (out_dir / name).stat().st_size > 0 for name in required
        ):
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------------------
# F17: Hardware Requirement & Refresh Cooldown Safety Boundaries
# ---------------------------------------------------------------------------


def test_f17_require_inky_exits_one_cleanly_off_pi(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "require_inky_out"
    res = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_dir),
            "--push-inky",
            "--require-inky",
        ]
    )
    res.assert_exit(1, "--push-inky --require-inky off-Pi must exit 1")
    _assert_no_traceback(res)
    assert (res.stderr + res.stdout).strip(), (
        "Expected clear diagnostic message when --require-inky fails off-Pi"
    )


def test_f17_min_refresh_seconds_env_accepted_and_enforced(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_ok = tmp_path / "min_refresh_120"
    res_ok = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_ok),
        ],
        env_overrides={"GENUI_MIN_REFRESH_SECONDS": "120"},
    )
    res_ok.assert_ok("GENUI_MIN_REFRESH_SECONDS=120")
    _assert_no_traceback(res_ok)
    assert_valid_render_artifacts(out_ok)

    out_bad = tmp_path / "min_refresh_bad"
    res_bad = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_bad),
        ],
        env_overrides={"GENUI_MIN_REFRESH_SECONDS": "not_an_int"},
    )
    res_bad.assert_exit((1, 2), "non-integer GENUI_MIN_REFRESH_SECONDS")
    _assert_no_traceback(res_bad)

    out_low = tmp_path / "min_refresh_10"
    res_low = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_low),
        ],
        env_overrides={"GENUI_MIN_REFRESH_SECONDS": "10"},
    )
    res_low.assert_exit((0, 1, 2), "sub-floor GENUI_MIN_REFRESH_SECONDS=10")
    _assert_no_traceback(res_low)
    if res_low.returncode == 0:
        assert_valid_render_artifacts(out_low)
    else:
        assert (res_low.stderr + res_low.stdout).strip()


# ---------------------------------------------------------------------------
# F18: CLI Exit Codes, Strict Validation & Env Override Precedence
# ---------------------------------------------------------------------------


def test_f18_unknown_subcommand_and_unknown_flag_exit_two(
    cli_runner: Callable[..., CLIResult],
) -> None:
    cases: list[tuple[list[str], str]] = [
        (["nonexistent_subcommand"], "unknown subcommand"),
        (["render", "--no-such-flag-xyz"], "unknown flag"),
        (["render", "--offline", "--mode", "bogus_mode"], "unknown mode"),
        (["render", "--offline", "--fixture", "bogus_fixture"], "unknown fixture"),
    ]
    for args, label in cases:
        res = cli_runner(args)
        res.assert_exit(2, label)
        _assert_no_traceback(res)
        assert (res.stderr + res.stdout).strip(), f"Expected diagnostic for {label}"


def test_f18_compile_missing_file_and_invalid_json_exit_one(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    missing_json = tmp_path / "missing_doc.json"
    res_missing = cli_runner(["compile", str(missing_json), "--out", str(tmp_path / "out_missing")])
    res_missing.assert_exit(1, "compile missing file")
    _assert_no_traceback(res_missing)

    malformed_json = tmp_path / "malformed.json"
    malformed_json.write_text('{"schema_version": "1.0", broken', encoding="utf-8")
    res_malformed = cli_runner(
        ["compile", str(malformed_json), "--out", str(tmp_path / "out_malformed")]
    )
    res_malformed.assert_exit(1, "compile malformed JSON")
    _assert_no_traceback(res_malformed)

    invalid_doc = write_doc_json(tmp_path, unknown_type_doc(), "unknown_type.json")
    res_invalid = cli_runner(["compile", str(invalid_doc), "--out", str(tmp_path / "out_invalid")])
    res_invalid.assert_exit(1, "compile schema-invalid document")
    _assert_no_traceback(res_invalid)


def test_f18_validate_strict_rejects_orphan_and_illegible_contrast(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    invalid_cases = [
        ("orphan.json", orphan_node_doc()),
        ("same_ink.json", illegible_contrast_doc("same_ink")),
        ("yellow_body.json", illegible_contrast_doc("yellow_on_white_body")),
    ]
    for filename, doc in invalid_cases:
        doc_path = write_doc_json(tmp_path, doc, filename)
        res = cli_runner(["validate", str(doc_path), "--strict", "--json"])
        res.assert_exit(1, f"validate --strict must reject {filename}")
        _assert_no_traceback(res)
        report = res.json_stdout()
        assert report["valid"] is False, f"Expected valid=False for {filename}: {report}"
        assert len(report["errors"]) >= 1, f"Expected non-empty errors for {filename}: {report}"


def test_f18_cli_flags_override_genui_env_vars(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    env_out = tmp_path / "env_only_out"
    res_env = cli_runner(
        ["render", "--offline", "--fixture", "weather_sunny"],
        env_overrides={
            "GENUI_DISPLAY_PROFILE": "inky-5.7",
            "GENUI_OUT_DIR": str(env_out),
        },
    )
    res_env.assert_ok("env-driven display profile and out_dir")
    assert_valid_render_artifacts(
        env_out,
        expected_profile="inky-5.7",
        expected_size=(600, 448),
    )

    env_out_unused = tmp_path / "env_out_should_not_be_used"
    cli_out = tmp_path / "cli_override_out"
    res_override = cli_runner(
        [
            "render",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--display",
            "inky-4.0",
            "--out",
            str(cli_out),
        ],
        env_overrides={
            "GENUI_DISPLAY_PROFILE": "inky-5.7",
            "GENUI_OUT_DIR": str(env_out_unused),
        },
    )
    res_override.assert_ok("CLI flags overriding GENUI_DISPLAY_PROFILE & GENUI_OUT_DIR")
    assert_valid_render_artifacts(
        cli_out,
        expected_profile="inky-4.0",
        expected_size=(600, 400),
    )
    assert not (env_out_unused / "frame_hw.png").exists(), (
        "CLI --out must override GENUI_OUT_DIR without writing to env out_dir"
    )


# ---------------------------------------------------------------------------
# F19: Preview Server Error Resilience & Rapid Input Safety
# ---------------------------------------------------------------------------


def test_f19_preview_post_render_invalid_mode_returns_4xx_and_stays_healthy(
    preview_server_factory: Callable[..., PreviewServerHandle],
    tmp_path: Path,
) -> None:
    server = preview_server_factory()
    res = server.post(
        "/api/render",
        json_body={"mode": "invalid_mode_xyz", "offline": True},
    )
    assert res.status in (400, 422), (
        f"Expected 400/422 for invalid mode, got {res.status}: {res.text()}"
    )

    state_res = server.get("/api/state")
    assert state_res.status == 200
    hw_res = server.get("/api/frame/hw")
    assert hw_res.status == 200
    hw_path = tmp_path / "healthy_hw_after_bad_mode.png"
    hw_path.write_bytes(hw_res.body)
    assert_valid_hw_png(hw_path, (800, 480))


def test_f19_preview_post_render_invalid_fixture_returns_4xx_and_stays_healthy(
    preview_server_factory: Callable[..., PreviewServerHandle],
) -> None:
    server = preview_server_factory()
    res = server.post(
        "/api/render",
        json_body={"fixture": "invalid_fixture_xyz", "offline": True},
    )
    assert res.status in (400, 422), (
        f"Expected 400/422 for invalid fixture, got {res.status}: {res.text()}"
    )
    assert server.get("/api/state").status == 200


def test_f19_preview_post_render_malformed_json_returns_4xx_and_stays_healthy(
    preview_server_factory: Callable[..., PreviewServerHandle],
) -> None:
    server = preview_server_factory()
    res = server.post(
        "/api/render",
        raw_body=b'{"mode": "weather", broken',
        headers={"Content-Type": "application/json"},
    )
    assert res.status in (400, 422), (
        f"Expected 400/422 for malformed JSON, got {res.status}: {res.text()}"
    )
    assert server.get("/api/state").status == 200


def test_f19_preview_post_invalid_button_returns_4xx_and_stays_healthy(
    preview_server_factory: Callable[..., PreviewServerHandle],
) -> None:
    server = preview_server_factory()
    res = server.post("/api/button/z")
    assert res.status in (400, 404, 422), (
        f"Expected 400/404/422 for unknown button z, got {res.status}: {res.text()}"
    )
    assert server.get("/api/state").status == 200
    assert server.get("/api/document").status == 200


def test_f19_preview_rapid_sequential_button_a_presses_never_crash(
    preview_server_factory: Callable[..., PreviewServerHandle],
    tmp_path: Path,
) -> None:
    server = preview_server_factory()
    for i in range(8):
        res = server.post("/api/button/a")
        assert res.status == 200, (
            f"Rapid button A press #{i + 1} failed ({res.status}): {res.text()}"
        )
        assert isinstance(res.json(), dict)

    assert server.get("/api/state").status == 200
    doc = server.get("/api/document").json()
    trace = server.get("/api/trace").json()
    assert_valid_layout_trace(trace, "inky-7.3", (800, 480), doc_dict=doc)

    hw_res = server.get("/api/frame/hw")
    assert hw_res.status == 200
    hw_path = tmp_path / "rapid_btn_a_hw.png"
    hw_path.write_bytes(hw_res.body)
    assert_valid_hw_png(hw_path, (800, 480))


# ---------------------------------------------------------------------------
# F20: Daemon Off-Pi Degradation, SIGTERM Lifecycle, Safety Floor & Project 1 Lock
# ---------------------------------------------------------------------------


def test_f20_daemon_once_buttons_and_sounds_degrade_gracefully_off_pi(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "daemon_buttons_sounds"
    res = cli_runner(
        [
            "daemon",
            "--once",
            "--buttons",
            "--sounds",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok("daemon --once --buttons --sounds off-Pi")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


def test_f20_daemon_sigterm_shuts_down_cleanly_without_orphan(
    repo_root: Path,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "daemon_sigterm_out"
    cache_dir = tmp_path / "daemon_sigterm_cache"
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = tmp_path / "daemon_stdout.log"
    stderr_path = tmp_path / "daemon_stderr.log"

    env = build_isolated_env(
        env_overrides={
            "GENUI_OUT_DIR": str(out_dir),
            "GENUI_CACHE_DIR": str(cache_dir),
        }
    )
    cmd = [
        resolve_python_bin(),
        "-m",
        "genui",
        "daemon",
        "--offline",
        "--fixture",
        "weather_sunny",
        "--interval",
        "120",
        "--out",
        str(out_dir),
    ]

    stdout_fh = stdout_path.open("wb")
    stderr_fh = stderr_path.open("wb")
    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(repo_root),
            env=env,
            stdout=stdout_fh,
            stderr=stderr_fh,
            start_new_session=True,
        )
        ready = _wait_for_artifacts(out_dir, proc, timeout=15.0)
        assert ready, (
            f"Continuous daemon did not produce initial artifacts before exiting/timing out "
            f"(rc={proc.poll()}).\nstderr:\n"
            f"{stderr_path.read_text(encoding='utf-8', errors='replace')}"
        )
        time.sleep(0.1)

        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        rc = proc.wait(timeout=8.0)
        allowed_rcs = (0, -signal.SIGTERM, 128 + signal.SIGTERM)
        assert rc in allowed_rcs, (
            f"Unexpected daemon exit code after SIGTERM: {rc} (allowed {allowed_rcs})"
        )
    finally:
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3.0)
        stdout_fh.close()
        stderr_fh.close()

    stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace")
    assert "traceback (most recent call last)" not in stderr_text.lower(), (
        f"Daemon emitted Python traceback on SIGTERM:\n{stderr_text}"
    )
    assert_valid_render_artifacts(out_dir)


def test_f20_daemon_interval_and_min_refresh_respect_60s_safety_floor(
    cli_runner: Callable[..., CLIResult],
    repo_root: Path,
    tmp_path: Path,
) -> None:
    # (a) Zero interval is invalid under both seconds and minutes semantics
    res_zero = cli_runner(
        [
            "daemon",
            "--once",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--interval",
            "0",
            "--out",
            str(tmp_path / "daemon_interval_0"),
        ]
    )
    res_zero.assert_exit((1, 2), "daemon --interval 0 must be rejected")
    _assert_no_traceback(res_zero)

    # (b) Safe interval 120 + GENUI_MIN_REFRESH_SECONDS=60 succeeds cleanly
    out_safe = tmp_path / "daemon_interval_120"
    res_safe = cli_runner(
        [
            "daemon",
            "--once",
            "--offline",
            "--fixture",
            "weather_sunny",
            "--interval",
            "120",
            "--out",
            str(out_safe),
        ],
        env_overrides={"GENUI_MIN_REFRESH_SECONDS": "60"},
    )
    res_safe.assert_ok("daemon --once --interval 120 with GENUI_MIN_REFRESH_SECONDS=60")
    _assert_no_traceback(res_safe)
    assert_valid_render_artifacts(out_safe)

    # (c) Live daemon with --interval 1 must either reject (<60s) or clamp to >=60s floor
    out_live = tmp_path / "daemon_interval_1_live"
    cache_live = tmp_path / "daemon_interval_1_cache"
    out_live.mkdir(parents=True, exist_ok=True)
    cache_live.mkdir(parents=True, exist_ok=True)
    stdout_path = tmp_path / "interval1_stdout.log"
    stderr_path = tmp_path / "interval1_stderr.log"

    env = build_isolated_env(
        env_overrides={
            "GENUI_OUT_DIR": str(out_live),
            "GENUI_CACHE_DIR": str(cache_live),
            "GENUI_MIN_REFRESH_SECONDS": "60",
        }
    )
    cmd = [
        resolve_python_bin(),
        "-m",
        "genui",
        "daemon",
        "--offline",
        "--fixture",
        "weather_sunny",
        "--interval",
        "1",
        "--out",
        str(out_live),
    ]

    stdout_fh = stdout_path.open("wb")
    stderr_fh = stderr_path.open("wb")
    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(repo_root),
            env=env,
            stdout=stdout_fh,
            stderr=stderr_fh,
            start_new_session=True,
        )
        ready = _wait_for_artifacts(out_live, proc, timeout=15.0)
        if not ready:
            rc = proc.wait(timeout=5.0)
            assert rc in (1, 2), f"Expected daemon --interval 1 rejection to exit 1 or 2, got {rc}"
        else:
            # Daemon accepted & clamped --interval 1 to >=60s (or treats 1 as 1 minute):
            # verify frame_hw.png is NOT rewritten continuously over a 1.5s window.
            hw_path = out_live / "frame_hw.png"
            time.sleep(0.15)
            mtime_initial = hw_path.stat().st_mtime_ns
            time.sleep(1.5)
            mtime_later = hw_path.stat().st_mtime_ns
            assert mtime_later == mtime_initial, (
                "Daemon re-rendered within 1.5s, violating >=60s e-ink refresh safety floor"
            )
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            rc = proc.wait(timeout=8.0)
            assert rc in (0, -signal.SIGTERM, 128 + signal.SIGTERM)
    finally:
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3.0)
        stdout_fh.close()
        stderr_fh.close()

    stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace")
    assert "traceback (most recent call last)" not in stderr_text.lower(), (
        f"Daemon emitted Python traceback for --interval 1:\n{stderr_text}"
    )


def test_f20_immutable_project1_files_untouched(repo_root: Path) -> None:
    for rel_path in IMMUTABLE_PROJECT1_FILES:
        abs_path = repo_root / rel_path
        assert abs_path.is_file(), f"Immutable Project 1 file missing: {rel_path}"
        actual_sha = sha256_file(abs_path)
        expected_sha = IMMUTABLE_PROJECT1_SHA256[rel_path]
        assert actual_sha == expected_sha, (
            f"Immutable Project 1 file modified: {rel_path} "
            f"(expected {expected_sha}, got {actual_sha})"
        )
