"""Tier 2 opaque-box E2E boundary & corner-case tests for Agentic Synthesizer & 7 Modes (F09-F13).

Covers degradation, schema safety, strict validation, tight displays, audio errors & prompt limits:
- F09: Missing/invalid API key fallback without secret leakage; compact wire schema safety.
- F10: Bounded --agentic-tools execution under unreachable network & broken/500 feed errors.
- F11: All 7 fallback modes pass validate --strict; dense modes pass on tight 600x400 inky-4.0.
- F12: Missing, 0-byte, corrupt, and pure-silence WAV handling without tracebacks or stale frames.
- F13: Unknown mode exit code 2 listing valid modes; empty and overlong prompt handling.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ALL_MODES,
    GEMINI_FORBIDDEN_SCHEMA_KEYWORDS,
    CLIResult,
    assert_valid_render_artifacts,
)

pytestmark = pytest.mark.tier2

_DENSE_MODE_FIXTURES: tuple[tuple[str, str], ...] = (
    ("morning_brief", "morning_busy"),
    ("weather", "weather_storm"),
    ("focus_hud", "focus_deep_work"),
    ("paperzine", "paperzine_space"),
    ("commute_glance", "commute_rainy"),
)


def _extract_source(payload: dict[str, Any]) -> str | None:
    for key in ("source", "generation_source"):
        val = payload.get(key)
        if isinstance(val, str):
            return val
    for container_key in ("synthesis", "result", "meta", "metadata"):
        nested = payload.get(container_key)
        if isinstance(nested, dict):
            for key in ("source", "generation_source"):
                val = nested.get(key)
                if isinstance(val, str):
                    return val
    return None


def _blocked_proxy_env(
    closed_loopback_proxy: str,
    *,
    allow_loopback: bool = False,
    extra: dict[str, str | None] | None = None,
) -> dict[str, str | None]:
    no_proxy_val = "127.0.0.1,localhost" if allow_loopback else ""
    env: dict[str, str | None] = {
        "HTTP_PROXY": closed_loopback_proxy,
        "HTTPS_PROXY": closed_loopback_proxy,
        "http_proxy": closed_loopback_proxy,
        "https_proxy": closed_loopback_proxy,
        "ALL_PROXY": closed_loopback_proxy,
        "all_proxy": closed_loopback_proxy,
        "NO_PROXY": no_proxy_val,
        "no_proxy": no_proxy_val,
    }
    if extra:
        env.update(extra)
    return env


def _assert_no_traceback(res: CLIResult) -> None:
    combined = (res.stdout + "\n" + res.stderr).lower()
    assert "traceback (most recent call last)" not in combined, (
        f"Unexpected Python traceback in CLI output:\n{res.stderr}"
    )


def _find_forbidden_schema_keywords(obj: Any, path: str = "$") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in GEMINI_FORBIDDEN_SCHEMA_KEYWORDS:
                hits.append(f"{path}.{k}")
            hits.extend(_find_forbidden_schema_keywords(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_find_forbidden_schema_keywords(item, f"{path}[{idx}]"))
    return hits


def _collect_refs(obj: Any) -> list[str]:
    refs: list[str] = []
    if isinstance(obj, dict):
        ref = obj.get("$ref")
        if isinstance(ref, str):
            refs.append(ref)
        for v in obj.values():
            refs.extend(_collect_refs(v))
    elif isinstance(obj, list):
        for item in obj:
            refs.extend(_collect_refs(item))
    return refs


def _assert_non_recursive_schema(schema: dict[str, Any]) -> None:
    """Verify $ref graph across $defs/definitions is acyclic using 3-color DFS."""
    all_refs = _collect_refs(schema)
    assert "#" not in all_refs, "Schema contains direct self-root recursive $ref '#'"

    defs: dict[str, Any] = {}
    for container in ("$defs", "definitions"):
        mapping = schema.get(container)
        if isinstance(mapping, dict):
            defs.update(mapping)

    graph: dict[str, set[str]] = {}
    for def_name, subschema in defs.items():
        targets: set[str] = set()
        for ref in _collect_refs(subschema):
            if ref.startswith("#/$defs/"):
                targets.add(ref[len("#/$defs/") :].split("/", 1)[0])
            elif ref.startswith("#/definitions/"):
                targets.add(ref[len("#/definitions/") :].split("/", 1)[0])
        graph[def_name] = targets

    color: dict[str, int] = {name: 0 for name in graph}
    stack: list[str] = []

    def dfs(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for nxt in sorted(graph.get(node, ())):
            if nxt not in color:
                continue
            if color[nxt] == 1:
                cycle_start = stack.index(nxt)
                cycle_path = " -> ".join([*stack[cycle_start:], nxt])
                raise AssertionError(
                    f"Recursive $ref cycle detected in compact wire schema: {cycle_path}"
                )
            if color[nxt] == 0:
                dfs(nxt)
        stack.pop()
        color[node] = 2

    for name in sorted(graph):
        if color[name] == 0:
            dfs(name)


# ---------------------------------------------------------------------------
# F09: Missing / Invalid API Key Fallback & Compact Wire Schema
# ---------------------------------------------------------------------------


def test_f09_missing_api_key_without_offline_degrades_to_fallback(
    cli_runner: Callable[..., CLIResult],
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "missing_api_key"
    res = cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_dir),
            "--json",
        ],
        env_overrides=_blocked_proxy_env(closed_loopback_proxy, allow_loopback=False),
        timeout=25.0,
    )
    res.assert_ok("render without API key and without --offline")
    _assert_no_traceback(res)
    assert res.duration_s < 20.0, f"Degradation took too long: {res.duration_s:.2f}s"

    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert _extract_source(payload) == "fallback_deterministic"
    assert_valid_render_artifacts(out_dir)


def test_f09_invalid_api_key_and_closed_proxy_degrades_cleanly(
    cli_runner: Callable[..., CLIResult],
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    dummy_secret = "invalid-e2e-secret-9999"
    out_dir = tmp_path / "invalid_api_key"
    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--fixture",
            "morning_busy",
            "--out",
            str(out_dir),
            "--json",
        ],
        env_overrides=_blocked_proxy_env(
            closed_loopback_proxy,
            allow_loopback=False,
            extra={"GEMINI_API_KEY": dummy_secret},
        ),
        timeout=25.0,
    )
    res.assert_ok("render with invalid GEMINI_API_KEY + closed proxy")
    _assert_no_traceback(res)
    assert res.duration_s < 20.0, f"Fallback degradation too slow: {res.duration_s:.2f}s"

    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert _extract_source(payload) == "fallback_deterministic"
    assert_valid_render_artifacts(out_dir)

    assert dummy_secret not in (out_dir / "ui_document.json").read_text(encoding="utf-8")
    assert dummy_secret not in (out_dir / "layout_trace.json").read_text(encoding="utf-8")
    assert dummy_secret not in res.stdout


def test_f09_compact_wire_schema_is_gemini_safe_and_non_recursive(
    cli_runner: Callable[..., CLIResult],
) -> None:
    res = cli_runner(["catalog", "--format", "compact-schema"])
    res.assert_ok("catalog --format compact-schema")
    _assert_no_traceback(res)

    schema = res.json_stdout()
    assert isinstance(schema, dict) and schema, "Expected non-empty compact JSON Schema object"
    forbidden_hits = _find_forbidden_schema_keywords(schema)
    assert not forbidden_hits, (
        f"Gemini-disallowed schema keywords found in compact-schema: {forbidden_hits[:10]}"
    )
    _assert_non_recursive_schema(schema)


# ---------------------------------------------------------------------------
# F10: Agentic Tool-Use Bounded & Fault-Tolerant Execution
# ---------------------------------------------------------------------------


def test_f10_agentic_tools_bounded_when_network_unreachable(
    cli_runner: Callable[..., CLIResult],
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "agentic_unreachable"
    res = cli_runner(
        [
            "render",
            "--mode",
            "auto",
            "--agentic-tools",
            "--fixture",
            "morning_busy",
            "--out",
            str(out_dir),
            "--json",
        ],
        env_overrides=_blocked_proxy_env(
            closed_loopback_proxy,
            allow_loopback=False,
            extra={"GEMINI_API_KEY": "invalid-e2e-key"},
        ),
        timeout=25.0,
    )
    res.assert_ok("render --mode auto --agentic-tools under unreachable network")
    _assert_no_traceback(res)
    assert res.duration_s < 20.0, f"--agentic-tools stalled: {res.duration_s:.2f}s"

    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert _extract_source(payload) == "fallback_deterministic"
    assert_valid_render_artifacts(out_dir)


def test_f10_agentic_tools_resilient_to_broken_feeds_and_closed_proxy(
    cli_runner: Callable[..., CLIResult],
    local_feed_server: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "agentic_broken_feeds"
    feeds_csv = f"{local_feed_server.url('/broken.xml')},{local_feed_server.url('/error.xml')}"
    res = cli_runner(
        [
            "render",
            "--mode",
            "auto",
            "--agentic-tools",
            "--out",
            str(out_dir),
            "--json",
        ],
        env_overrides=_blocked_proxy_env(
            closed_loopback_proxy,
            allow_loopback=True,
            extra={"GENUI_FEEDS": feeds_csv},
        ),
        timeout=25.0,
    )
    res.assert_ok("render --mode auto --agentic-tools with broken/500 feeds")
    _assert_no_traceback(res)
    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert_valid_render_artifacts(out_dir)


# ---------------------------------------------------------------------------
# F11: Strict Validation & Tight Display Layout Guarantees for Fallbacks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ALL_MODES)
def test_f11_all_seven_fallback_outputs_pass_strict_validation(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    mode: str,
) -> None:
    out_dir = tmp_path / f"strict_{mode}"
    args = ["render", "--mode", mode, "--offline", "--out", str(out_dir)]
    if mode == "prompt":
        args.extend(["--prompt", "Morning espresso dial-in log"])
    cli_runner(args).assert_ok(f"fallback render for strict validation ({mode})")
    assert_valid_render_artifacts(out_dir)

    val_res = cli_runner(["validate", str(out_dir / "ui_document.json"), "--strict", "--json"])
    val_res.assert_ok(f"validate --strict on fallback mode {mode}")
    report = val_res.json_stdout()
    assert report["valid"] is True, f"Strict validation failed for {mode}: {report}"
    assert report["errors"] == []


@pytest.mark.parametrize(("mode", "fixture_name"), _DENSE_MODE_FIXTURES)
def test_f11_fallback_renders_cleanly_on_tight_inky_4_0(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    mode: str,
    fixture_name: str,
) -> None:
    out_dir = tmp_path / f"tight_4_0_{mode}"
    res = cli_runner(
        [
            "render",
            "--mode",
            mode,
            "--fixture",
            fixture_name,
            "--display",
            "inky-4.0",
            "--offline",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok(f"tight inky-4.0 render for {mode}")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-4.0",
        expected_size=(600, 400),
    )

    val_res = cli_runner(["validate", str(out_dir / "ui_document.json"), "--strict", "--json"])
    val_res.assert_ok(f"validate --strict for {mode} on inky-4.0")
    report = val_res.json_stdout()
    assert report["valid"] is True
    assert report["errors"] == []


# ---------------------------------------------------------------------------
# F12: Audio Prompting Error & Silence Edge Cases
# ---------------------------------------------------------------------------


def test_f12_audio_missing_path_fails_cleanly_without_traceback(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    missing_wav = tmp_path / "missing_voice.wav"
    out_dir = tmp_path / "audio_missing"
    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--audio",
            str(missing_wav),
            "--offline",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_exit((1, 2), "missing --audio path")
    _assert_no_traceback(res)
    assert (res.stderr + res.stdout).strip(), "Expected diagnostic message for missing WAV"
    assert not (out_dir / "frame_hw.png").exists(), (
        "Missing WAV must not write/refresh frame_hw.png"
    )


def test_f12_audio_zero_byte_wav_fails_cleanly_without_traceback(
    cli_runner: Callable[..., CLIResult],
    wav_factory: Any,
    tmp_path: Path,
) -> None:
    empty_wav = wav_factory.empty()
    out_dir = tmp_path / "audio_empty"
    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--audio",
            str(empty_wav),
            "--offline",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_exit((1, 2), "0-byte WAV --audio input")
    _assert_no_traceback(res)
    assert (res.stderr + res.stdout).strip(), "Expected diagnostic message for 0-byte WAV"
    assert not (out_dir / "frame_hw.png").exists(), "0-byte WAV must not write/refresh frame_hw.png"


def test_f12_audio_corrupt_wav_fails_cleanly_without_traceback(
    cli_runner: Callable[..., CLIResult],
    wav_factory: Any,
    tmp_path: Path,
) -> None:
    corrupt_wav = wav_factory.corrupt()
    out_dir = tmp_path / "audio_corrupt"
    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--audio",
            str(corrupt_wav),
            "--offline",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_exit((1, 2), "corrupt non-RIFF WAV --audio input")
    _assert_no_traceback(res)
    assert (res.stderr + res.stdout).strip(), "Expected diagnostic message for corrupt WAV"
    assert not (out_dir / "frame_hw.png").exists(), (
        "Corrupt WAV must not write/refresh frame_hw.png"
    )


def test_f12_audio_pure_silence_wav_handled_cleanly(
    cli_runner: Callable[..., CLIResult],
    wav_factory: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    silent_wav = wav_factory.silent(duration_s=0.5)
    out_dir = tmp_path / "audio_silent"
    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--audio",
            str(silent_wav),
            "--out",
            str(out_dir),
        ],
        env_overrides=_blocked_proxy_env(closed_loopback_proxy, allow_loopback=False),
    )
    _assert_no_traceback(res)
    res.assert_exit((0, 1), "pure-silence WAV handling")
    if res.returncode == 1:
        assert (res.stderr + res.stdout).strip(), "Expected diagnostic message on rejected silence"
        assert not (out_dir / "frame_hw.png").exists(), (
            "Rejected silent WAV must not write/refresh frame_hw.png"
        )
    else:
        assert_valid_render_artifacts(out_dir)


# ---------------------------------------------------------------------------
# F13: Unknown Mode, Empty Prompt & Overlong Prompt Boundaries
# ---------------------------------------------------------------------------


def test_f13_unknown_mode_exits_2_and_lists_valid_modes(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "bogus_mode"
    res = cli_runner(["render", "--mode", "bogus_mode", "--offline", "--out", str(out_dir)])
    res.assert_exit(2, "unknown --mode bogus_mode")
    _assert_no_traceback(res)
    assert not (out_dir / "frame_hw.png").exists()

    combined = (res.stderr + "\n" + res.stdout).lower()
    matched_modes = [m for m in ALL_MODES if m in combined]
    assert len(matched_modes) >= 4, (
        f"Expected error output to list canonical modes; matched {matched_modes} in:\n"
        f"{res.stderr}\n{res.stdout}"
    )


def test_f13_empty_prompt_handled_gracefully(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "empty_prompt"
    res = cli_runner(
        ["render", "--mode", "prompt", "--prompt", "", "--offline", "--out", str(out_dir)]
    )
    _assert_no_traceback(res)
    res.assert_exit((0, 1, 2), "empty --prompt ''")
    if res.returncode == 0:
        assert_valid_render_artifacts(out_dir)
        val_res = cli_runner(["validate", str(out_dir / "ui_document.json"), "--strict", "--json"])
        val_res.assert_ok("strict validation after empty prompt")
        assert val_res.json_stdout()["valid"] is True
    else:
        assert (res.stderr + res.stdout).strip(), (
            "Expected diagnostic output on rejected empty prompt"
        )
        assert not (out_dir / "frame_hw.png").exists()


def test_f13_overlong_prompt_clamped_to_valid_document(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    long_prompt = (
        "Plan an espresso brew calibration schedule with ratios, temperature targets, "
        "and grind notes for single-origin washed Ethiopian beans. "
    ) * 15
    assert len(long_prompt) > 1500

    out_dir = tmp_path / "overlong_prompt"
    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--prompt",
            long_prompt,
            "--offline",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok("overlong --prompt must clamp safely and succeed")
    _assert_no_traceback(res)

    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert 1 <= len(doc["title"]) <= 80, f"Title exceeds 80 chars: {len(doc['title'])}"
    assert len(doc.get("rationale", "")) <= 240, (
        f"Rationale exceeds 240 chars: {len(doc.get('rationale', ''))}"
    )

    val_res = cli_runner(["validate", str(out_dir / "ui_document.json"), "--strict", "--json"])
    val_res.assert_ok("strict validation on overlong prompt output")
    report = val_res.json_stdout()
    assert report["valid"] is True
    assert report["errors"] == []
