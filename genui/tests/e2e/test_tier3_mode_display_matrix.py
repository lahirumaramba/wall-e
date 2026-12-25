"""Tier 3 E2E cross-feature combination tests: Mode × Display Profile Matrix.

Opaque-box verification of pairwise mode × display profile combinations,
deterministic render -> validate --strict -> compile roundtrips, Gemini-safe
catalog schema -> 19-component kitchen-sink pipelines, custom RFC 5545 .ics /
schedule.json ingestion across modes, all 6 golden fixtures in auto mode, and
180-degree rotation combined with debug wireframes across display profiles.

Zero internal ``genui.*`` imports.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ALL_COMPONENT_TYPES,
    ALL_FIXTURES,
    ALL_MODES,
    DISPLAY_PROFILES,
    GEMINI_FORBIDDEN_SCHEMA_KEYWORDS,
    assert_images_180_rotated,
    assert_valid_render_artifacts,
)
from PIL import Image
from sample_docs import kitchen_sink_all_19_components_doc, write_doc_json

pytestmark = pytest.mark.tier3


# ---------------------------------------------------------------------------
# Local Pure-Data Helpers (Zero Internal Imports)
# ---------------------------------------------------------------------------


def _scan_forbidden_schema_keywords(
    node: Any,
    path: str = "$",
    found: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Recursively collect any Gemini-disallowed JSON Schema keywords."""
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


def _collect_refs(node: Any, refs: set[str] | None = None) -> set[str]:
    """Collect all ``$ref`` string targets inside a JSON Schema subtree."""
    if refs is None:
        refs = set()
    if isinstance(node, Mapping):
        ref_val = node.get("$ref")
        if isinstance(ref_val, str):
            refs.add(ref_val)
        for value in node.values():
            _collect_refs(value, refs)
    elif isinstance(node, list):
        for item in node:
            _collect_refs(item, refs)
    return refs


def _assert_schema_acyclic(schema: Mapping[str, Any]) -> None:
    """Assert the JSON Schema has no root self-reference and no $defs/$ref cycles."""
    all_refs = _collect_refs(schema)
    assert "#" not in all_refs, "JSON Schema contains a direct root self-reference '$ref': '#'"

    defs = schema.get("$defs") or schema.get("definitions") or {}
    if not isinstance(defs, Mapping) or not defs:
        return

    adjacency: dict[str, set[str]] = {}
    for def_name, def_body in defs.items():
        targets: set[str] = set()
        for ref in _collect_refs(def_body):
            for prefix in ("#/$defs/", "#/definitions/"):
                if ref.startswith(prefix):
                    target = ref[len(prefix) :].split("/", 1)[0]
                    if target in defs:
                        targets.add(target)
        adjacency[def_name] = targets

    # 3-color DFS: 0=unvisited, 1=visiting, 2=visited
    state: dict[str, int] = dict.fromkeys(defs, 0)

    def _dfs(node_name: str, trail: list[str]) -> None:
        state[node_name] = 1
        for nxt in adjacency.get(node_name, ()):
            if state[nxt] == 1:
                cycle = " -> ".join([*trail, nxt])
                raise AssertionError(f"Cyclic $ref detected in JSON Schema: {cycle}")
            if state[nxt] == 0:
                _dfs(nxt, [*trail, nxt])
        state[node_name] = 2

    for name in defs:
        if state[name] == 0:
            _dfs(name, [name])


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


def _dynamic_upcoming_ics_events(summaries: tuple[str, str]) -> list[dict[str, str]]:
    """Build two upcoming UTC RFC 5545 VEVENT dicts relative to current time."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    fmt = "%Y%m%dT%H%M%SZ"
    return [
        {
            "uid": "tier3-evt-1@wall-e.local",
            "summary": summaries[0],
            "dtstart": (now + timedelta(hours=1)).strftime(fmt),
            "dtend": (now + timedelta(hours=2)).strftime(fmt),
            "location": "Bench A",
            "description": "Spectra 6 panel calibration and contrast check",
        },
        {
            "uid": "tier3-evt-2@wall-e.local",
            "summary": summaries[1],
            "dtstart": (now + timedelta(hours=3)).strftime(fmt),
            "dtend": (now + timedelta(hours=4)).strftime(fmt),
            "location": "Studio B",
            "description": "Review Pi Zero 2W thermal and refresh cadence",
        },
    ]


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
# Group A — Pairwise mode × display_profile Matrix (8 parametrized tests)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "fixture", "profile", "prompt"),
    [
        pytest.param("weather", "weather_sunny", "inky-7.3", None, id="weather-inky-7.3"),
        pytest.param(
            "morning_brief", "morning_busy", "inky-5.7", None, id="morning_brief-inky-5.7"
        ),
        pytest.param("focus_hud", "focus_deep_work", "inky-4.0", None, id="focus_hud-inky-4.0"),
        pytest.param("paperzine", "paperzine_space", "inky-13.3", None, id="paperzine-inky-13.3"),
        pytest.param(
            "commute_glance", "commute_rainy", "inky-7.3", None, id="commute_glance-inky-7.3"
        ),
        pytest.param("auto", "weather_storm", "inky-5.7", None, id="auto-inky-5.7"),
        pytest.param(
            "prompt",
            "morning_busy",
            "inky-4.0",
            "Compact desk overview with top alerts",
            id="prompt-inky-4.0",
        ),
        pytest.param("weather", "weather_storm", "inky-13.3", None, id="weather_storm-inky-13.3"),
    ],
)
def test_mode_display_profile_pairwise_matrix(
    cli_runner: Any,
    tmp_path: Path,
    mode: str,
    fixture: str,
    profile: str,
    prompt: str | None,
) -> None:
    """Every mode × display profile pairwise combination produces valid Spectra 6 artifacts."""
    out_dir = tmp_path / f"{mode}_{profile}"
    args: list[str] = [
        "render",
        "--mode",
        mode,
        "--fixture",
        fixture,
        "--offline",
        "--display",
        profile,
        "--out",
        str(out_dir),
    ]
    if prompt is not None:
        args.extend(["--prompt", prompt])

    cli_runner(args).assert_ok(f"render {mode} ({fixture}) on {profile}")

    res = assert_valid_render_artifacts(
        out_dir,
        expected_profile=profile,
        expected_size=DISPLAY_PROFILES[profile],
        expect_debug=False,
    )
    if mode == "auto":
        assert res["document"]["mode"] in ALL_MODES
    else:
        assert res["document"]["mode"] == mode
    assert 1 <= len(res["document"]["components"]) <= 60
    assert res["trace"]["utilization_pct"] > 0.0


# ---------------------------------------------------------------------------
# Group B — render -> validate --strict -> compile Deterministic Roundtrip (3 tests)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "fixture", "profile"),
    [
        pytest.param("weather", "weather_storm", "inky-7.3", id="weather-inky-7.3"),
        pytest.param("morning_brief", "morning_busy", "inky-5.7", id="morning_brief-inky-5.7"),
        pytest.param("commute_glance", "commute_rainy", "inky-4.0", id="commute_glance-inky-4.0"),
    ],
)
def test_render_validate_strict_compile_deterministic_roundtrip(
    cli_runner: Any,
    tmp_path: Path,
    mode: str,
    fixture: str,
    profile: str,
) -> None:
    """Rendered AST validates strictly and recompiles to pixel-identical frames and rects."""
    size = DISPLAY_PROFILES[profile]
    render_dir = tmp_path / "render_out"
    compile_dir = tmp_path / "compile_out"

    cli_runner(
        [
            "render",
            "--mode",
            mode,
            "--fixture",
            fixture,
            "--offline",
            "--display",
            profile,
            "--out",
            str(render_dir),
        ]
    ).assert_ok(f"render {mode} on {profile}")

    render_res = assert_valid_render_artifacts(
        render_dir,
        expected_profile=profile,
        expected_size=size,
        expect_debug=False,
    )

    doc_path = render_dir / "ui_document.json"
    val_res = cli_runner(["validate", str(doc_path), "--strict", "--json"]).assert_ok(
        f"validate --strict {mode} on {profile}"
    )
    report = val_res.json_stdout()
    assert report["valid"] is True, f"Strict validation failed: {report}"
    assert report.get("errors", []) == [], f"Unexpected strict validation errors: {report}"

    cli_runner(
        [
            "compile",
            str(doc_path),
            "--display",
            profile,
            "--strict",
            "--out",
            str(compile_dir),
        ]
    ).assert_ok(f"compile {mode} on {profile}")

    compile_res = assert_valid_render_artifacts(
        compile_dir,
        expected_profile=profile,
        expected_size=size,
        expect_debug=False,
    )

    _assert_pixels_identical(
        render_dir / "frame_hw.png",
        compile_dir / "frame_hw.png",
        check_palette=True,
    )
    _assert_pixels_identical(
        render_dir / "frame_preview.png",
        compile_dir / "frame_preview.png",
        check_palette=False,
    )
    render_rects = {n["id"]: n["rect"] for n in render_res["trace"]["nodes"]}
    compile_rects = {n["id"]: n["rect"] for n in compile_res["trace"]["nodes"]}
    assert render_rects == compile_rects, "Recompiled layout_trace.json node rects diverged"


# ---------------------------------------------------------------------------
# Group C — catalog json-schema & Kitchen-Sink 19-Component Pipeline (3 tests)
# ---------------------------------------------------------------------------


def test_catalog_json_schema_gemini_safe_acyclic_and_covers_all_19_types(
    cli_runner: Any,
    tmp_path: Path,
) -> None:
    """Exported wire JSON schema is Gemini-safe, acyclic, and covers all 19 primitives."""
    stdout_res = cli_runner(["catalog", "--format", "json-schema"]).assert_ok(
        "catalog --format json-schema"
    )
    schema = stdout_res.json_stdout()
    assert isinstance(schema, dict) and schema, "Expected non-empty JSON Schema object"

    schema_file = tmp_path / "wire_schema.json"
    cli_runner(["catalog", "--format", "json-schema", "--out", str(schema_file)]).assert_ok(
        "catalog --format json-schema --out"
    )
    file_schema = json.loads(schema_file.read_text(encoding="utf-8"))
    assert file_schema == schema, "Catalog --out file differs from stdout JSON Schema"

    forbidden = _scan_forbidden_schema_keywords(schema)
    assert forbidden == [], f"Found Gemini-disallowed schema keywords: {forbidden}"

    _assert_schema_acyclic(schema)

    found_types = _collect_schema_type_literals(schema)
    missing_types = ALL_COMPONENT_TYPES - found_types
    assert not missing_types, f"Catalog wire JSON Schema missing component types: {missing_types}"


@pytest.mark.parametrize(
    "profile",
    [
        pytest.param("inky-7.3", id="inky-7.3"),
        pytest.param("inky-4.0", id="inky-4.0"),
    ],
)
def test_kitchen_sink_all_19_components_validate_and_compile(
    cli_runner: Any,
    tmp_path: Path,
    profile: str,
) -> None:
    """All 19 component primitives pass strict validation and compile with debug wireframes."""
    doc = kitchen_sink_all_19_components_doc()
    doc_path = write_doc_json(tmp_path, doc, f"kitchen_sink_{profile}.json")

    val_res = cli_runner(["validate", str(doc_path), "--strict", "--json"]).assert_ok(
        f"validate kitchen_sink ({profile})"
    )
    report = val_res.json_stdout()
    assert report["valid"] is True, f"Kitchen-sink failed strict validation: {report}"
    assert report.get("errors", []) == []

    out_dir = tmp_path / f"ks_{profile}"
    cli_runner(
        [
            "compile",
            str(doc_path),
            "--display",
            profile,
            "--strict",
            "--debug-boxes",
            "--out",
            str(out_dir),
        ]
    ).assert_ok(f"compile kitchen_sink ({profile})")

    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile=profile,
        expected_size=DISPLAY_PROFILES[profile],
        expect_debug=True,
    )
    rendered_types = {n["type"] for n in artifacts["trace"]["nodes"]}
    assert rendered_types == ALL_COMPONENT_TYPES, (
        f"Expected all 19 types in layout trace, missing: {ALL_COMPONENT_TYPES - rendered_types}"
    )
    assert artifacts["trace"]["node_count"] == len(doc["components"])


# ---------------------------------------------------------------------------
# Group D — Custom .ics & schedule.json × morning_brief / focus_hud / auto (3 tests)
# ---------------------------------------------------------------------------


def test_custom_ics_with_morning_brief_ingests_schedule(
    cli_runner: Any,
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    """Dynamic-UTC RFC 5545 .ics calendar is ingested into morning_brief without --fixture."""
    summaries = ("Spectra Calibration Sync", "Thermal Profile Review")
    ics_path = context_file_factory.valid_ics(
        "desk_morning.ics",
        events=_dynamic_upcoming_ics_events(summaries),
    )
    out_dir = tmp_path / "morning_ics"

    cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--offline",
            "--context-file",
            str(ics_path),
            "--display",
            "inky-7.3",
            "--out",
            str(out_dir),
        ]
    ).assert_ok("render morning_brief with custom .ics")

    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-7.3",
        expected_size=DISPLAY_PROFILES["inky-7.3"],
        expect_debug=False,
    )
    assert artifacts["document"]["mode"] == "morning_brief"

    val_res = cli_runner(
        ["validate", str(out_dir / "ui_document.json"), "--strict", "--json"]
    ).assert_ok("validate morning_brief .ics output")
    assert val_res.json_stdout()["valid"] is True

    doc_text = json.dumps(artifacts["document"])
    assert any(summary in doc_text for summary in summaries), (
        f"Expected at least one .ics event summary {summaries!r} in ui_document.json, "
        f"got: {doc_text[:600]}"
    )


def test_custom_schedule_json_with_focus_hud(
    cli_runner: Any,
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    """Custom dynamic-UTC schedule.json renders cleanly in focus_hud on inky-5.7."""
    now = datetime.now(UTC)
    payload = {
        "date": now.strftime("%Y-%m-%d"),
        "events": [
            {
                "time": (now + timedelta(hours=1)).strftime("%H:%M"),
                "title": "Deep Layout Profiling",
                "location": "Desk",
                "status": "upcoming",
            },
            {
                "time": (now + timedelta(hours=3)).strftime("%H:%M"),
                "title": "Spectra 6 Ink Check",
                "location": "Lab",
                "status": "upcoming",
            },
        ],
        "focus": {
            "goal": "Ship deterministic layout solver",
            "minutes_remaining": 45,
            "completed_sessions": 2,
        },
        "notes": ["Keep refresh interval above 60s"],
    }
    sched_path = context_file_factory.valid_schedule_json("focus_schedule.json", payload=payload)
    out_dir = tmp_path / "focus_sched"

    cli_runner(
        [
            "render",
            "--mode",
            "focus_hud",
            "--offline",
            "--context-file",
            str(sched_path),
            "--display",
            "inky-5.7",
            "--out",
            str(out_dir),
        ]
    ).assert_ok("render focus_hud with schedule.json")

    artifacts = assert_valid_render_artifacts(
        out_dir,
        expected_profile="inky-5.7",
        expected_size=DISPLAY_PROFILES["inky-5.7"],
        expect_debug=False,
    )
    assert artifacts["document"]["mode"] == "focus_hud"

    val_res = cli_runner(
        ["validate", str(out_dir / "ui_document.json"), "--strict", "--json"]
    ).assert_ok("validate focus_hud schedule.json output")
    assert val_res.json_stdout()["valid"] is True


def test_custom_context_files_with_auto_mode(
    cli_runner: Any,
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    """Both dynamic-UTC .ics and schedule.json work cleanly under --mode auto without --fixture."""
    ics_path = context_file_factory.valid_ics(
        "auto_calendar.ics",
        events=_dynamic_upcoming_ics_events(("Auto Mode Standup", "Evening Digest Prep")),
    )
    now = datetime.now(UTC)
    sched_path = context_file_factory.valid_schedule_json(
        "auto_schedule.json",
        payload={
            "date": now.strftime("%Y-%m-%d"),
            "events": [
                {
                    "time": (now + timedelta(hours=1)).strftime("%H:%M"),
                    "title": "Compact Auto Brief",
                    "location": "Workshop",
                    "status": "upcoming",
                }
            ],
            "focus": {
                "goal": "Zero-overlap 4-inch render",
                "minutes_remaining": 30,
                "completed_sessions": 1,
            },
            "notes": ["Verify auto mode context handling"],
        },
    )

    cases = [
        ("ics_auto", ics_path, "inky-7.3"),
        ("json_auto", sched_path, "inky-4.0"),
    ]
    for label, ctx_path, profile in cases:
        out_dir = tmp_path / label
        cli_runner(
            [
                "render",
                "--mode",
                "auto",
                "--offline",
                "--context-file",
                str(ctx_path),
                "--display",
                profile,
                "--out",
                str(out_dir),
            ]
        ).assert_ok(f"render auto with {label}")

        artifacts = assert_valid_render_artifacts(
            out_dir,
            expected_profile=profile,
            expected_size=DISPLAY_PROFILES[profile],
            expect_debug=False,
        )
        assert artifacts["document"]["mode"] in ALL_MODES

        val_res = cli_runner(
            ["validate", str(out_dir / "ui_document.json"), "--strict", "--json"]
        ).assert_ok(f"validate auto with {label}")
        assert val_res.json_stdout()["valid"] is True


# ---------------------------------------------------------------------------
# Group E — All 6 Golden Fixtures × auto & --rotation 180 + --debug-boxes (4 tests)
# ---------------------------------------------------------------------------


def test_all_six_golden_fixtures_in_auto_mode(
    cli_runner: Any,
    tmp_path: Path,
) -> None:
    """Auto mode renders strictly valid, context-distinct frames across all 6 golden fixtures."""
    distinct_pixel_digests: set[str] = set()
    observed_titles: list[str] = []

    for fixture in ALL_FIXTURES:
        out_dir = tmp_path / f"auto_{fixture}"
        cli_runner(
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
                str(out_dir),
            ]
        ).assert_ok(f"render auto/{fixture}")

        artifacts = assert_valid_render_artifacts(
            out_dir,
            expected_profile="inky-7.3",
            expected_size=DISPLAY_PROFILES["inky-7.3"],
            expect_debug=False,
        )
        assert artifacts["document"]["mode"] in ALL_MODES
        observed_titles.append(artifacts["document"]["title"])

        val_res = cli_runner(
            ["validate", str(out_dir / "ui_document.json"), "--strict", "--json"]
        ).assert_ok(f"validate auto/{fixture}")
        assert val_res.json_stdout()["valid"] is True

        distinct_pixel_digests.add(_pixel_buffer_digest(out_dir / "frame_hw.png"))

    assert len(distinct_pixel_digests) >= 2, (
        f"Expected auto mode to adapt frames across fixtures, got only "
        f"{len(distinct_pixel_digests)} distinct frame(s); titles={observed_titles!r}"
    )


@pytest.mark.parametrize(
    ("profile", "mode", "fixture"),
    [
        pytest.param("inky-7.3", "weather", "weather_sunny", id="inky-7.3"),
        pytest.param("inky-4.0", "focus_hud", "focus_deep_work", id="inky-4.0"),
        pytest.param("inky-13.3", "paperzine", "paperzine_space", id="inky-13.3"),
    ],
)
def test_rotation_180_and_debug_boxes_across_profiles(
    cli_runner: Any,
    tmp_path: Path,
    profile: str,
    mode: str,
    fixture: str,
) -> None:
    """--rotation 180 rotates HW & preview frames exactly while preserving debug overlay & AST."""
    size = DISPLAY_PROFILES[profile]
    dir_0 = tmp_path / f"{profile}_rot0"
    dir_180 = tmp_path / f"{profile}_rot180"

    for rotation, target_dir in (("0", dir_0), ("180", dir_180)):
        cli_runner(
            [
                "render",
                "--mode",
                mode,
                "--fixture",
                fixture,
                "--offline",
                "--display",
                profile,
                "--rotation",
                rotation,
                "--debug-boxes",
                "--out",
                str(target_dir),
            ]
        ).assert_ok(f"render {mode} on {profile} rotation={rotation}")

    res_0 = assert_valid_render_artifacts(
        dir_0,
        expected_profile=profile,
        expected_size=size,
        expect_debug=True,
    )
    res_180 = assert_valid_render_artifacts(
        dir_180,
        expected_profile=profile,
        expected_size=size,
        expect_debug=True,
    )

    assert_images_180_rotated(dir_0 / "frame_hw.png", dir_180 / "frame_hw.png")
    assert_images_180_rotated(dir_0 / "frame_preview.png", dir_180 / "frame_preview.png")

    assert res_0["document"]["root_id"] == res_180["document"]["root_id"]
    assert res_0["document"]["mode"] == res_180["document"]["mode"]
    assert len(res_0["document"]["components"]) == len(res_180["document"]["components"])
    assert res_0["trace"]["node_count"] == res_180["trace"]["node_count"]
