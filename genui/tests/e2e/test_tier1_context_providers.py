"""Tier 1 opaque-box E2E tests for Context Providers (F05, F06, F07, F08).

Covers happy-path behavior for:
- F05: Weather provider fixtures, imperial/metric units, and GENUI_LOCATION reflection.
- F06: Local schedule.json, RFC 5545 .ics ingestion, GENUI_CONTEXT_FILE env var, and focus HUD.
- F07: Local RSS 2.0, Atom 1.0, and multi-feed comma-separated GENUI_FEEDS ingestion.
- F08: All 6 golden offline fixtures, repeat byte-determinism, and offline zero-network isolation.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ALL_FIXTURES,
    CLIResult,
    assert_valid_render_artifacts,
    sha256_file,
)

pytestmark = pytest.mark.tier1

_FIXTURE_NATURAL_MODE: dict[str, str] = {
    "weather_sunny": "weather",
    "weather_storm": "weather",
    "morning_busy": "morning_brief",
    "focus_deep_work": "focus_hud",
    "paperzine_space": "paperzine",
    "commute_rainy": "commute_glance",
}

_RSS_KEYWORDS: tuple[str, ...] = (
    "spectra 6 e-ink",
    "raspberry pi zero 2w",
    "open-meteo releases",
    "solar powered desk",
)

_ATOM_KEYWORDS: tuple[str, ...] = (
    "europa clipper",
    "deep-space optical",
    "autonomous rover",
)


def _collect_strings(obj: Any) -> list[str]:
    """Recursively collect every string leaf from a JSON-like structure."""
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for val in obj.values():
            out.extend(_collect_strings(val))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_collect_strings(item))
    return out


def _doc_text(doc: dict[str, Any]) -> str:
    return "\n".join(_collect_strings(doc))


def _local_feed_env(feeds_csv: str, closed_loopback_proxy: str) -> dict[str, str]:
    """Allow loopback feed server while blocking all external hosts immediately."""
    return {
        "GENUI_FEEDS": feeds_csv,
        "HTTP_PROXY": closed_loopback_proxy,
        "HTTPS_PROXY": closed_loopback_proxy,
        "http_proxy": closed_loopback_proxy,
        "https_proxy": closed_loopback_proxy,
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }


def _blocked_all_proxy_env(
    closed_loopback_proxy: str,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = {
        "HTTP_PROXY": closed_loopback_proxy,
        "HTTPS_PROXY": closed_loopback_proxy,
        "http_proxy": closed_loopback_proxy,
        "https_proxy": closed_loopback_proxy,
        "ALL_PROXY": closed_loopback_proxy,
        "all_proxy": closed_loopback_proxy,
        "NO_PROXY": "",
        "no_proxy": "",
    }
    if extra:
        env.update(extra)
    return env


def _dynamic_ics_events(
    *,
    first_summary: str = "Spectra E-Ink Standup",
    second_summary: str = "Generative UI Design Review",
) -> list[dict[str, str]]:
    """Build today/upcoming RFC 5545 VEVENT dicts immune to calendar date rollover."""
    now_local = datetime.now().astimezone()
    if now_local.hour < 20:
        start_a = now_local + timedelta(minutes=30)
        end_a = start_a + timedelta(minutes=30)
        start_b = now_local + timedelta(hours=2)
        end_b = start_b + timedelta(hours=1)
    else:
        start_a = now_local.replace(hour=9, minute=30, second=0, microsecond=0)
        end_a = now_local.replace(hour=10, minute=0, second=0, microsecond=0)
        start_b = now_local.replace(hour=23, minute=30, second=0, microsecond=0)
        end_b = now_local.replace(hour=23, minute=55, second=0, microsecond=0)
    fmt = "%Y%m%dT%H%M%SZ"
    return [
        {
            "uid": "evt-standup@wall-e.local",
            "summary": first_summary,
            "dtstart": start_a.astimezone(UTC).strftime(fmt),
            "dtend": end_a.astimezone(UTC).strftime(fmt),
            "location": "Workshop A",
            "description": "Review layout solver metrics.",
        },
        {
            "uid": "evt-design@wall-e.local",
            "summary": second_summary,
            "dtstart": start_b.astimezone(UTC).strftime(fmt),
            "dtend": end_b.astimezone(UTC).strftime(fmt),
            "location": "Studio B",
            "description": "Inspect 6-ink typography hierarchy.",
        },
    ]


def _dynamic_schedule_payload() -> dict[str, Any]:
    """Build a today-dated schedule.json payload so date filtering never drops items."""
    now_local = datetime.now().astimezone()
    t1 = (now_local + timedelta(minutes=30)).strftime("%H:%M") if now_local.hour < 21 else "09:30"
    t2 = (now_local + timedelta(hours=2)).strftime("%H:%M") if now_local.hour < 21 else "23:45"
    return {
        "date": now_local.strftime("%Y-%m-%d"),
        "events": [
            {
                "time": t1,
                "title": "Architecture Sync",
                "location": "Lab 1",
                "status": "next",
            },
            {
                "time": t2,
                "title": "Deep Work Sprint",
                "location": "Desk",
                "status": "future",
            },
        ],
        "focus": {
            "goal": "Ship Spectra 6 E2E Suite",
            "minutes_remaining": 45,
            "completed_sessions": 2,
        },
        "notes": ["Verify zero-dither 6-color palette."],
    }


# ---------------------------------------------------------------------------
# F05: Weather Context Provider
# ---------------------------------------------------------------------------


def test_f05_weather_sunny_fixture_renders_valid_surface(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "weather_sunny"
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
        ]
    )
    res.assert_ok("weather_sunny fixture render")
    artifacts = assert_valid_render_artifacts(out_dir)
    doc = artifacts["document"]
    assert doc["mode"] == "weather"
    comp_types = {c["type"] for c in doc["components"]}
    assert comp_types & {"weather_hero", "kpi_metric", "sparkline", "bar_chart"}, (
        f"Expected weather data components in weather mode, got types: {sorted(comp_types)}"
    )


def test_f05_weather_storm_fixture_adapts_layout_vs_sunny(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_sunny = tmp_path / "sunny"
    out_storm = tmp_path / "storm"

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
    ).assert_ok("weather_sunny render")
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
    ).assert_ok("weather_storm render")

    art_sunny = assert_valid_render_artifacts(out_sunny)
    art_storm = assert_valid_render_artifacts(out_storm)
    doc_sunny = art_sunny["document"]
    doc_storm = art_storm["document"]

    assert doc_storm != doc_sunny, "Storm weather fixture must adapt document vs sunny fixture"
    assert sha256_file(out_storm / "frame_hw.png") != sha256_file(out_sunny / "frame_hw.png"), (
        "Storm weather frame_hw.png must differ visually from sunny fixture"
    )

    has_alert_banner = any(
        c.get("type") == "banner" and c.get("severity") in ("alert", "warn")
        for c in doc_storm["components"]
    )
    storm_text = _doc_text(doc_storm).lower()
    has_storm_signal = any(
        kw in storm_text
        for kw in ("storm", "thunder", "rain", "gale", "advisory", "warning", "alert", "wind")
    )
    assert has_alert_banner or has_storm_signal, (
        "Expected weather_storm document to surface alert/warn banner or storm/rain signal"
    )


def test_f05_units_imperial_vs_metric_reflected(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_metric = tmp_path / "metric"
    out_imperial = tmp_path / "imperial"

    cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_sunny",
            "--offline",
            "--out",
            str(out_metric),
        ],
        env_overrides={"GENUI_UNITS": "metric"},
    ).assert_ok("metric weather render")
    cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_sunny",
            "--offline",
            "--out",
            str(out_imperial),
        ],
        env_overrides={"GENUI_UNITS": "imperial"},
    ).assert_ok("imperial weather render")

    doc_metric = assert_valid_render_artifacts(out_metric)["document"]
    doc_imperial = assert_valid_render_artifacts(out_imperial)["document"]

    assert doc_metric != doc_imperial, (
        "GENUI_UNITS=imperial vs metric must produce distinct rendered weather documents"
    )
    metric_text = _doc_text(doc_metric)
    imperial_text = _doc_text(doc_imperial)

    assert re.search(r"(?:°\s*C|\bC\b|km/h)", metric_text), (
        f"Expected metric units (°C/C/km/h) in metric weather doc; got: {metric_text[:300]!r}"
    )
    assert re.search(r"(?:°\s*F|\bF\b|mph)", imperial_text), (
        f"Expected imperial units (°F/F/mph) in imperial weather doc; got: {imperial_text[:300]!r}"
    )


def test_f05_location_env_reflected_in_rendered_ui(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "location_reykjavik"
    res = cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--offline",
            "--out",
            str(out_dir),
        ],
        env_overrides={"GENUI_LOCATION": "Reykjavik"},
    )
    res.assert_ok("weather render with GENUI_LOCATION=Reykjavik")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert "reykjavik" in _doc_text(doc).lower(), (
        "Expected GENUI_LOCATION='Reykjavik' to be reflected in weather SurfaceDocument"
    )


# ---------------------------------------------------------------------------
# F06: Local Schedule, Focus & System Provider
# ---------------------------------------------------------------------------


def test_f06_schedule_json_ingested_into_morning_brief(
    cli_runner: Callable[..., CLIResult],
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    schedule_path = context_file_factory.valid_schedule_json(payload=_dynamic_schedule_payload())
    out_dir = tmp_path / "schedule_json_brief"
    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--offline",
            "--context-file",
            str(schedule_path),
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok("morning_brief with schedule.json")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert doc["mode"] == "morning_brief"
    text_lower = _doc_text(doc).lower()
    expected_tokens = ("architecture sync", "deep work sprint", "spectra 6", "lab 1")
    assert any(tok in text_lower for tok in expected_tokens), (
        f"Expected schedule.json content ({expected_tokens}) in morning_brief doc"
    )


def test_f06_rfc5545_ics_calendar_ingested_into_morning_brief(
    cli_runner: Callable[..., CLIResult],
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    ics_path = context_file_factory.valid_ics(events=_dynamic_ics_events())
    out_dir = tmp_path / "ics_brief"
    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--offline",
            "--context-file",
            str(ics_path),
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok("morning_brief with RFC 5545 .ics")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert doc["mode"] == "morning_brief"
    text_lower = _doc_text(doc).lower()
    assert any(
        tok in text_lower for tok in ("spectra e-ink standup", "generative ui design review")
    ), "Expected RFC 5545 .ics VEVENT summary in morning_brief SurfaceDocument"


def test_f06_genui_context_file_env_var_ingested(
    cli_runner: Callable[..., CLIResult],
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    ics_path = context_file_factory.valid_ics(
        name="env_calendar.ics",
        events=_dynamic_ics_events(
            first_summary="Env Var Calendar Check",
            second_summary="Secondary Env Meeting",
        ),
    )
    out_dir = tmp_path / "env_context_file"
    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--offline",
            "--out",
            str(out_dir),
        ],
        env_overrides={"GENUI_CONTEXT_FILE": str(ics_path)},
    )
    res.assert_ok("morning_brief with GENUI_CONTEXT_FILE env var")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert "env var calendar check" in _doc_text(doc).lower(), (
        "Expected event summary from GENUI_CONTEXT_FILE in rendered morning_brief document"
    )


def test_f06_focus_hud_with_local_schedule_json_renders_cleanly(
    cli_runner: Callable[..., CLIResult],
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    schedule_path = context_file_factory.valid_schedule_json(payload=_dynamic_schedule_payload())
    out_dir = tmp_path / "focus_with_schedule"
    res = cli_runner(
        [
            "render",
            "--mode",
            "focus_hud",
            "--offline",
            "--context-file",
            str(schedule_path),
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok("focus_hud with local schedule.json")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert doc["mode"] == "focus_hud"
    assert len(doc["components"]) >= 2


# ---------------------------------------------------------------------------
# F07: Lightweight RSS / Atom Headline Provider
# ---------------------------------------------------------------------------


def test_f07_rss_20_local_feed_ingested(
    cli_runner: Callable[..., CLIResult],
    local_feed_server: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "rss_feed"
    res = cli_runner(
        ["render", "--mode", "paperzine", "--out", str(out_dir)],
        env_overrides=_local_feed_env(local_feed_server.url("/rss.xml"), closed_loopback_proxy),
    )
    res.assert_ok("paperzine with local RSS 2.0 feed")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    text_lower = _doc_text(doc).lower()
    assert any(kw in text_lower for kw in _RSS_KEYWORDS), (
        f"Expected at least one RSS 2.0 headline keyword {_RSS_KEYWORDS} in paperzine doc"
    )


def test_f07_atom_10_local_feed_ingested(
    cli_runner: Callable[..., CLIResult],
    local_feed_server: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "atom_feed"
    res = cli_runner(
        ["render", "--mode", "paperzine", "--out", str(out_dir)],
        env_overrides=_local_feed_env(local_feed_server.url("/atom.xml"), closed_loopback_proxy),
    )
    res.assert_ok("paperzine with local Atom 1.0 feed")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    text_lower = _doc_text(doc).lower()
    assert any(kw in text_lower for kw in _ATOM_KEYWORDS), (
        f"Expected at least one Atom 1.0 entry keyword {_ATOM_KEYWORDS} in paperzine doc"
    )


def test_f07_multi_feed_comma_separated_ingests_both_rss_and_atom(
    cli_runner: Callable[..., CLIResult],
    local_feed_server: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "multi_feed"
    # Atom has 3 items and RSS has 4 items: listing Atom first guarantees both feeds
    # appear in the top 4 headlines regardless of concat, timestamp, or round-robin merge.
    feeds_csv = f"{local_feed_server.url('/atom.xml')},{local_feed_server.url('/rss.xml')}"
    res = cli_runner(
        ["render", "--mode", "paperzine", "--out", str(out_dir)],
        env_overrides=_local_feed_env(feeds_csv, closed_loopback_proxy),
    )
    res.assert_ok("paperzine with comma-separated Atom + RSS GENUI_FEEDS")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    text_lower = _doc_text(doc).lower()
    assert any(kw in text_lower for kw in _ATOM_KEYWORDS), (
        "Expected at least one Atom 1.0 entry in merged multi-feed paperzine doc"
    )
    assert any(kw in text_lower for kw in _RSS_KEYWORDS), (
        "Expected at least one RSS 2.0 item in merged multi-feed paperzine doc"
    )


# ---------------------------------------------------------------------------
# F08: Deterministic Offline Golden Fixtures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fixture_name", ALL_FIXTURES)
def test_f08_all_six_golden_fixtures_render_cleanly_offline(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
    fixture_name: str,
) -> None:
    natural_mode = _FIXTURE_NATURAL_MODE[fixture_name]
    out_dir = tmp_path / f"fixture_{fixture_name}"
    res = cli_runner(
        [
            "render",
            "--mode",
            natural_mode,
            "--fixture",
            fixture_name,
            "--offline",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_ok(f"offline golden fixture {fixture_name}")
    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert doc["mode"] == natural_mode


def test_f08_offline_fixture_byte_identical_repeat_determinism(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_a = tmp_path / "repeat_a"
    out_b = tmp_path / "repeat_b"
    args_base = ["render", "--mode", "morning_brief", "--fixture", "morning_busy", "--offline"]

    cli_runner([*args_base, "--out", str(out_a)]).assert_ok("determinism run A")
    cli_runner([*args_base, "--out", str(out_b)]).assert_ok("determinism run B")

    art_a = assert_valid_render_artifacts(out_a)
    art_b = assert_valid_render_artifacts(out_b)

    assert sha256_file(out_a / "frame_hw.png") == sha256_file(out_b / "frame_hw.png")
    assert sha256_file(out_a / "frame_preview.png") == sha256_file(out_b / "frame_preview.png")
    assert art_a["document"] == art_b["document"]
    assert art_a["trace"] == art_b["trace"]


def test_f08_offline_zero_network_guarantee_with_closed_proxy(
    cli_runner: Callable[..., CLIResult],
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "offline_closed_proxy"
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
        ],
        env_overrides=_blocked_all_proxy_env(
            closed_loopback_proxy,
            extra={"GENUI_FEEDS": f"{closed_loopback_proxy}/unused.xml"},
        ),
    )
    res.assert_ok("offline render with closed loopback proxy")
    assert "traceback (most recent call last)" not in res.stderr.lower()
    assert res.duration_s < 10.0, f"Offline render unexpectedly slow: {res.duration_s:.2f}s"
    assert_valid_render_artifacts(out_dir)
