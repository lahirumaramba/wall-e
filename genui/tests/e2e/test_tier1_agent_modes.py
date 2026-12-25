"""Tier 1 opaque-box E2E tests for Agentic Synthesizer & 7 Modes (F09-F13).

Covers happy-path contracts for:
- F09: render --offline --json metadata, GENUI_MODEL_ID override, and Gemini-ready wire schema.
- F10: --agentic-tools with --mode auto and --mode prompt under offline deterministic synthesis.
- F11: Deterministic fallback source reporting, schema validation, and byte-identical repeatability.
- F12: Valid 16 kHz mono WAV audio prompting with --offline under auto and prompt modes.
- F13: All 7 canonical modes, 6 distinct explicit screens, auto adaptation, and prompt reflection.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ALL_COMPONENT_TYPES,
    ALL_MODES,
    GEMINI_FORBIDDEN_SCHEMA_KEYWORDS,
    CLIResult,
    assert_valid_render_artifacts,
    sha256_file,
)

pytestmark = pytest.mark.tier1

_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "mode",
        "title",
        "artifacts",
        "document",
        "trace",
        "push",
        "out_dir",
        "warnings",
        "latency_ms",
        "model_id",
        "source",
        "generation_source",
    }
)


def _extract_source(payload: dict[str, Any]) -> str | None:
    """Extract synthesis source from top-level or standard nested metadata dicts."""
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

    # 3-color DFS: 0=unvisited, 1=visiting (active stack), 2=done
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
                raise AssertionError(f"Recursive $ref cycle detected in wire schema: {cycle_path}")
            if color[nxt] == 0:
                dfs(nxt)
        stack.pop()
        color[node] = 2

    for name in sorted(graph):
        if color[name] == 0:
            dfs(name)


def _collect_represented_component_types(schema: Any) -> set[str]:
    """Collect component type literals represented in const/enum/default schema nodes."""
    found: set[str] = set()
    if isinstance(schema, dict):
        const_val = schema.get("const")
        if isinstance(const_val, str) and const_val in ALL_COMPONENT_TYPES:
            found.add(const_val)
        enum_val = schema.get("enum")
        if isinstance(enum_val, list):
            for item in enum_val:
                if isinstance(item, str) and item in ALL_COMPONENT_TYPES:
                    found.add(item)
        props = schema.get("properties")
        if isinstance(props, dict) and isinstance(props.get("type"), dict):
            default_val = props["type"].get("default")
            if isinstance(default_val, str) and default_val in ALL_COMPONENT_TYPES:
                found.add(default_val)
        for v in schema.values():
            found.update(_collect_represented_component_types(v))
    elif isinstance(schema, list):
        for item in schema:
            found.update(_collect_represented_component_types(item))
    return found


# ---------------------------------------------------------------------------
# F09: Gemini Structured-Output UI Synthesizer
# ---------------------------------------------------------------------------


def test_f09_render_offline_json_emits_structured_metadata_and_artifacts(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "f09_json"
    res = cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_sunny",
            "--offline",
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    res.assert_ok("render --offline --json")
    _assert_no_traceback(res)

    payload = res.json_stdout()
    assert isinstance(payload, dict) and payload, "Expected non-empty JSON dict on --json stdout"
    assert _extract_source(payload) == "fallback_deterministic", (
        f"Expected source='fallback_deterministic' in --json payload, got keys={list(payload)}"
    )
    assert set(payload.keys()) & _METADATA_KEYS, (
        f"Expected at least one documented metadata field in payload, got {list(payload)}"
    )
    if isinstance(payload.get("mode"), str):
        assert payload["mode"] == "weather"

    artifacts = assert_valid_render_artifacts(out_dir)
    assert artifacts["document"]["mode"] == "weather"


def test_f09_genui_model_id_env_override_accepted(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    for idx, model_id in enumerate(("gemini-helium", "gemini-custom-test-id")):
        out_dir = tmp_path / f"model_id_{idx}"
        res = cli_runner(
            [
                "render",
                "--mode",
                "morning_brief",
                "--fixture",
                "morning_busy",
                "--offline",
                "--out",
                str(out_dir),
                "--json",
            ],
            env_overrides={"GENUI_MODEL_ID": model_id},
        )
        res.assert_ok(f"render with GENUI_MODEL_ID={model_id}")
        _assert_no_traceback(res)
        payload = res.json_stdout()
        assert isinstance(payload, dict)
        assert _extract_source(payload) == "fallback_deterministic"
        assert_valid_render_artifacts(out_dir)


def test_f09_catalog_wire_schema_is_gemini_ready_and_complete(
    cli_runner: Callable[..., CLIResult],
) -> None:
    res = cli_runner(["catalog", "--format", "json-schema"])
    res.assert_ok("catalog --format json-schema")
    _assert_no_traceback(res)

    schema = res.json_stdout()
    assert isinstance(schema, dict) and schema, "Expected non-empty JSON Schema object"

    forbidden_hits = _find_forbidden_schema_keywords(schema)
    assert not forbidden_hits, (
        f"Gemini-disallowed schema keywords found in json-schema: {forbidden_hits[:10]}"
    )

    _assert_non_recursive_schema(schema)

    found_types = _collect_represented_component_types(schema)
    missing_types = ALL_COMPONENT_TYPES - found_types
    assert not missing_types, f"Wire JSON schema missing component types: {sorted(missing_types)}"


# ---------------------------------------------------------------------------
# F10: Agentic Tool-Use Context Gathering
# ---------------------------------------------------------------------------


def test_f10_agentic_tools_with_auto_mode_offline(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "agentic_auto"
    res = cli_runner(
        [
            "render",
            "--mode",
            "auto",
            "--agentic-tools",
            "--offline",
            "--fixture",
            "morning_busy",
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    res.assert_ok("render --mode auto --agentic-tools --offline")
    _assert_no_traceback(res)
    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert _extract_source(payload) == "fallback_deterministic"

    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert doc["mode"] in ALL_MODES


def test_f10_agentic_tools_with_prompt_mode_offline(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "agentic_prompt"
    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--prompt",
            "Weather and focus plan",
            "--agentic-tools",
            "--offline",
            "--fixture",
            "focus_deep_work",
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    res.assert_ok("render --mode prompt --agentic-tools --offline")
    _assert_no_traceback(res)
    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert _extract_source(payload) == "fallback_deterministic"

    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert doc["mode"] == "prompt"


# ---------------------------------------------------------------------------
# F11: Schema + Layout Dry-Run Repair Loop & Deterministic Fallback
# ---------------------------------------------------------------------------


def test_f11_fallback_reports_source_and_produces_valid_surface_document(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "fallback_valid"
    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--fixture",
            "morning_busy",
            "--offline",
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    res.assert_ok("fallback render morning_brief")
    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert _extract_source(payload) == "fallback_deterministic"

    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert 1 <= len(doc["components"]) <= 60
    assert 1 <= int(doc["refresh_hint_minutes"]) <= 1440

    val_res = cli_runner(["validate", str(out_dir / "ui_document.json"), "--json"])
    val_res.assert_ok("validate fallback ui_document.json")
    report = val_res.json_stdout()
    assert report["valid"] is True
    assert report["errors"] == []


def test_f11_fallback_is_deterministic_across_repeated_runs(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out1 = tmp_path / "det_1"
    out2 = tmp_path / "det_2"
    base = ["render", "--mode", "commute_glance", "--fixture", "commute_rainy", "--offline"]

    cli_runner([*base, "--out", str(out1)]).assert_ok("determinism run 1")
    cli_runner([*base, "--out", str(out2)]).assert_ok("determinism run 2")

    art1 = assert_valid_render_artifacts(out1)
    art2 = assert_valid_render_artifacts(out2)

    assert sha256_file(out1 / "frame_hw.png") == sha256_file(out2 / "frame_hw.png")
    assert sha256_file(out1 / "frame_preview.png") == sha256_file(out2 / "frame_preview.png")
    assert art1["document"] == art2["document"]


# ---------------------------------------------------------------------------
# F12: Voice-to-UI Multimodal Audio Prompting
# ---------------------------------------------------------------------------


def test_f12_audio_valid_16khz_wav_with_offline_renders_valid_frame(
    cli_runner: Callable[..., CLIResult],
    wav_factory: Any,
    tmp_path: Path,
) -> None:
    wav_path = wav_factory.tone(duration_s=0.5, sample_rate=16000)
    out_dir = tmp_path / "audio_auto_offline"
    res = cli_runner(
        [
            "render",
            "--mode",
            "auto",
            "--audio",
            str(wav_path),
            "--offline",
            "--fixture",
            "weather_sunny",
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    res.assert_ok("render --mode auto --audio <valid.wav> --offline")
    _assert_no_traceback(res)
    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert_valid_render_artifacts(out_dir)


def test_f12_audio_valid_wav_with_prompt_mode_offline(
    cli_runner: Callable[..., CLIResult],
    wav_factory: Any,
    tmp_path: Path,
) -> None:
    wav_path = wav_factory.tone(name="voice_prompt.wav", duration_s=0.4, sample_rate=16000)
    out_dir = tmp_path / "audio_prompt_offline"
    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--audio",
            str(wav_path),
            "--offline",
            "--fixture",
            "focus_deep_work",
            "--out",
            str(out_dir),
            "--json",
        ]
    )
    res.assert_ok("render --mode prompt --audio <valid.wav> --offline")
    _assert_no_traceback(res)
    payload = res.json_stdout()
    assert isinstance(payload, dict)
    assert_valid_render_artifacts(out_dir)


# ---------------------------------------------------------------------------
# F13: 7 E-Ink-Native Agentic Modes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ALL_MODES)
def test_f13_all_seven_canonical_modes_render_valid_screens(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    mode: str,
) -> None:
    out_dir = tmp_path / f"mode_{mode}"
    args = ["render", "--mode", mode, "--offline", "--out", str(out_dir)]
    if mode == "prompt":
        args.extend(["--prompt", "Daily sourdough hydration checklist"])
    res = cli_runner(args)
    res.assert_ok(f"render canonical mode {mode}")
    _assert_no_traceback(res)

    doc = assert_valid_render_artifacts(out_dir)["document"]
    if mode == "auto":
        assert doc["mode"] in ALL_MODES
    else:
        assert doc["mode"] == mode


def test_f13_explicit_modes_produce_six_distinct_screens(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    scenarios: list[tuple[str, str, str | None]] = [
        ("weather", "weather_sunny", None),
        ("morning_brief", "morning_busy", None),
        ("focus_hud", "focus_deep_work", None),
        ("paperzine", "paperzine_space", None),
        ("commute_glance", "commute_rainy", None),
        ("prompt", "morning_busy", "Coffee pour-over recipe card"),
    ]
    hashes: dict[str, str] = {}
    for mode, fixture, prompt_text in scenarios:
        out_dir = tmp_path / f"distinct_{mode}"
        args = [
            "render",
            "--mode",
            mode,
            "--fixture",
            fixture,
            "--offline",
            "--out",
            str(out_dir),
        ]
        if prompt_text is not None:
            args.extend(["--prompt", prompt_text])
        cli_runner(args).assert_ok(f"distinct screen render for mode {mode}")
        assert_valid_render_artifacts(out_dir)
        hashes[mode] = sha256_file(out_dir / "frame_hw.png")

    assert len(set(hashes.values())) == 6, (
        f"Expected 6 pairwise-distinct frame_hw.png hashes across explicit modes, got: {hashes}"
    )


def test_f13_auto_mode_adapts_across_storm_morning_and_focus_fixtures(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    fixtures = ("weather_storm", "morning_busy", "focus_deep_work")
    hw_hashes: list[str] = []
    docs_serialized: list[str] = []

    for fx in fixtures:
        out_dir = tmp_path / f"auto_{fx}"
        cli_runner(
            [
                "render",
                "--mode",
                "auto",
                "--fixture",
                fx,
                "--offline",
                "--out",
                str(out_dir),
            ]
        ).assert_ok(f"auto mode with fixture {fx}")
        art = assert_valid_render_artifacts(out_dir)
        assert art["document"]["mode"] in ALL_MODES
        hw_hashes.append(sha256_file(out_dir / "frame_hw.png"))
        docs_serialized.append(json.dumps(art["document"], sort_keys=True))

    assert len(set(hw_hashes)) == 3, (
        f"Expected --mode auto to produce 3 distinct frames across {fixtures}, got {hw_hashes}"
    )
    assert len(set(docs_serialized)) == 3, (
        f"Expected --mode auto to produce 3 distinct documents across {fixtures}"
    )


def test_f13_prompt_mode_reflects_user_prompt_in_document(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "prompt_reflection"
    res = cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--prompt",
            "Sourdough Baking Hydration Guide",
            "--offline",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok("render --mode prompt with custom prompt")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert doc["mode"] == "prompt"

    serialized = json.dumps(doc).lower()
    assert any(kw in serialized for kw in ("sourdough", "baking", "hydration")), (
        "Expected user prompt keywords ('sourdough', 'baking', or 'hydration') in generated AST"
    )


def test_f13_prompt_mode_differentiates_distinct_prompts(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_a = tmp_path / "prompt_a"
    out_b = tmp_path / "prompt_b"

    cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--prompt",
            "Sourdough Baking Hydration Guide",
            "--offline",
            "--out",
            str(out_a),
        ]
    ).assert_ok("prompt A")
    cli_runner(
        [
            "render",
            "--mode",
            "prompt",
            "--prompt",
            "Kyoto Rail Departure Checklist",
            "--offline",
            "--out",
            str(out_b),
        ]
    ).assert_ok("prompt B")

    doc_a = assert_valid_render_artifacts(out_a)["document"]
    doc_b = assert_valid_render_artifacts(out_b)["document"]

    assert doc_a != doc_b, "Distinct prompts must produce distinct SurfaceDocument payloads"
    assert sha256_file(out_a / "frame_hw.png") != sha256_file(out_b / "frame_hw.png"), (
        "Distinct prompts must produce visually distinct frame_hw.png artifacts"
    )


def test_f13_weather_mode_adapts_between_sunny_and_storm_fixtures(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_sunny = tmp_path / "wx_sunny"
    out_storm = tmp_path / "wx_storm"

    cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_sunny",
            "--offline",
            "--out",
            str(out_sunny),
        ]
    ).assert_ok("weather sunny")
    cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_storm",
            "--offline",
            "--out",
            str(out_storm),
        ]
    ).assert_ok("weather storm")

    doc_sunny = assert_valid_render_artifacts(out_sunny)["document"]
    doc_storm = assert_valid_render_artifacts(out_storm)["document"]

    assert doc_sunny != doc_storm
    assert sha256_file(out_sunny / "frame_hw.png") != sha256_file(out_storm / "frame_hw.png")
