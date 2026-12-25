"""Hermetic unit tests for golden fixtures (F08) and gather_context() orchestration."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest

from genui.config import GenUIConfig, Mode
from genui.context import (
    FIXTURE_NAMES,
    ContextBundle,
    HeadlineItem,
    WeatherContext,
    default_fixture_for_mode,
    gather_context,
    get_fixture,
    list_fixtures,
)
from genui.context import (
    feeds as feeds_mod,
)
from genui.context import (
    fixtures as fixtures_mod,
)
from genui.context import (
    local_context as local_context_mod,
)
from genui.context import (
    open_meteo as open_meteo_mod,
)
from genui.schema import WEATHER_ICON_NAMES


def test_list_fixtures_returns_exact_six_isolated_copy() -> None:
    names = list_fixtures()
    assert names == [
        "weather_sunny",
        "weather_storm",
        "morning_busy",
        "focus_deep_work",
        "paperzine_space",
        "commute_rainy",
    ]
    names.append("mutated")
    assert list_fixtures() == list(FIXTURE_NAMES)
    assert fixtures_mod.gather_context is gather_context


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_every_golden_fixture_invariants_and_round_trip(name: str) -> None:
    first = get_fixture(name)
    second = get_fixture(name)

    assert first == second
    assert first.is_fixture is True
    assert first.fixture_name == name
    assert first.provider_warnings == []

    # JSON round-trip lossless
    reloaded = ContextBundle.model_validate_json(first.model_dump_json())
    assert reloaded == first

    # Weather populated with 24 hourly + 5 daily + valid WeatherIconNames & 8-point compass
    assert first.weather is not None
    assert first.weather.icon in WEATHER_ICON_NAMES
    assert first.weather.wind_direction in {"N", "NE", "E", "SE", "S", "SW", "W", "NW"}
    assert len(first.weather.hourly) == 24
    assert len(first.weather.daily) == 5
    for pt in first.weather.hourly:
        assert pt.icon in WEATHER_ICON_NAMES
    for day in first.weather.daily:
        assert day.icon in WEATHER_ICON_NAMES
        assert day.temp_max >= day.temp_min

    # All rich sections populated with safe https:// URLs
    assert first.schedule is not None and len(first.schedule.events) >= 2
    assert first.focus is not None and len(first.focus.tasks) >= 3
    assert first.commute is not None and len(first.commute.legs) >= 1
    assert first.system is not None and first.system.is_raspberry_pi is True
    assert len(first.headlines) >= 2
    for hl in first.headlines:
        assert hl.url is not None
        assert hl.url.startswith("https://")
        assert hl.qr_safe_url == hl.url
    assert len(first.notes) >= 2


def test_fixture_scenario_signatures() -> None:
    sunny = get_fixture("weather_sunny")
    assert sunny.weather is not None and sunny.weather.wind_direction == "NW"

    storm = get_fixture("weather_storm")
    assert storm.weather is not None and storm.weather.is_severe is True
    assert storm.weather.icon == "thunderstorm"
    assert storm.weather.alert is not None

    focus = get_fixture("focus_deep_work")
    assert focus.focus is not None
    assert focus.focus.active is True
    assert focus.focus.do_not_disturb is True

    zine = get_fixture("paperzine_space")
    assert len(zine.headlines) == 6

    commute = get_fixture("commute_rainy")
    assert commute.commute is not None
    assert len(commute.commute.legs) == 4
    assert commute.commute.status == "minor_delay"

    busy = get_fixture("morning_busy")
    assert busy.schedule is not None
    assert len(busy.schedule.events) == 6


def test_get_fixture_deep_copy_isolation_and_unknown_error() -> None:
    b1 = get_fixture("morning_busy")
    assert b1.weather is not None and b1.schedule is not None and b1.focus is not None
    assert b1.commute is not None
    b1.weather.hourly.clear()
    b1.schedule.events.clear()
    b1.focus.tasks.clear()
    b1.commute.legs.clear()
    b1.headlines.clear()
    b1.notes.append("polluted")
    b1.provider_warnings.append("polluted")

    b2 = get_fixture("morning_busy")
    assert b2.weather is not None and len(b2.weather.hourly) == 24
    assert b2.schedule is not None and len(b2.schedule.events) == 6
    assert b2.focus is not None and len(b2.focus.tasks) == 4
    assert b2.commute is not None and len(b2.commute.legs) == 3
    assert len(b2.headlines) == 4
    assert "polluted" not in b2.notes
    assert b2.provider_warnings == []

    for bad in ("", "   ", "does_not_exist"):
        with pytest.raises(ValueError, match="Unknown fixture"):
            get_fixture(bad)


def test_gather_context_fixture_and_offline_zero_sockets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Network must NEVER be touched for fixture/offline gather_context!")

    monkeypatch.setattr(socket, "socket", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)

    cfg_file = tmp_path / "ignored.json"
    cfg_file.write_text('{"notes": ["from config"]}', encoding="utf-8")
    cfg = GenUIConfig(
        cache_dir=tmp_path / "cache",
        feeds=["https://example.org/rss.xml"],
        context_file=cfg_file,
    )

    # 1. Explicit fixture ignores config.context_file to stay deterministic
    storm = gather_context(Mode.WEATHER, cfg, fixture="weather_storm")
    assert storm.is_fixture is True
    assert storm.fixture_name == "weather_storm"
    assert "from config" not in storm.notes

    # 2. Explicit fixture + explicit context_file overlays local file
    explicit_ics = tmp_path / "override.ics"
    explicit_ics.write_text(
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:20260514T110000Z\n"
        "SUMMARY:Overlaid Event\nEND:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    overlaid = gather_context(Mode.WEATHER, cfg, fixture="weather_sunny", context_file=explicit_ics)
    assert overlaid.schedule is not None
    assert overlaid.schedule.events[0].title == "Overlaid Event"

    # 3. Unknown fixture raises ValueError
    with pytest.raises(ValueError, match="Unknown fixture"):
        gather_context(Mode.WEATHER, cfg, fixture="unknown_fixture")

    # 4. offline=True across all 7 modes returns deterministic fixture + zero sockets
    cfg_plain = GenUIConfig(cache_dir=tmp_path / "cache", feeds=["https://example.org/rss.xml"])
    for mode in Mode:
        bundle = gather_context(mode, cfg_plain, offline=True)
        assert bundle.is_fixture is True
        assert bundle.fixture_name == default_fixture_for_mode(mode)
        assert bundle.weather is not None

    # 5. offline=True + broken context_file surfaces warning cleanly
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    off_broken = gather_context("morning-brief", cfg_plain, context_file=broken, offline=True)
    assert any("invalid json" in w.lower() for w in off_broken.provider_warnings)


def test_gather_context_online_mode_routing_bypass_cache_and_fault_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: dict[str, list[dict[str, Any]]] = {"weather": [], "feeds": [], "system": []}

    def _fake_weather(**kwargs: Any) -> tuple[WeatherContext | None, list[str]]:
        calls["weather"].append(kwargs)
        return (
            WeatherContext(
                location="Testville",
                temperature=20.0,
                feels_like=19.5,
                condition="Clear",
                sunrise_iso="2026-05-14T06:00",
                sunset_iso="2026-05-14T20:00",
            ),
            [],
        )

    def _fake_feeds(feed_urls: Any, **kwargs: Any) -> tuple[list[HeadlineItem], list[str]]:
        calls["feeds"].append({"feed_urls": list(feed_urls), **kwargs})
        return [HeadlineItem(title="Mock Story", source="Mock", url="https://example.org/1")], []

    orig_sys = local_context_mod.read_system_telemetry

    def _spy_sys(**kwargs: Any) -> Any:
        calls["system"].append(kwargs)
        return orig_sys(**kwargs)

    monkeypatch.setattr(open_meteo_mod, "fetch_weather", _fake_weather)
    monkeypatch.setattr(feeds_mod, "fetch_feeds", _fake_feeds)
    monkeypatch.setattr(local_context_mod, "read_system_telemetry", _spy_sys)

    cfg_file = tmp_path / "cfg_ctx.json"
    cfg_file.write_text('{"notes": ["from cfg"]}', encoding="utf-8")
    arg_file = tmp_path / "arg_ctx.json"
    arg_file.write_text('{"notes": ["from arg"]}', encoding="utf-8")

    cfg = GenUIConfig(
        location="San Francisco",
        cache_dir=tmp_path / "cache",
        feeds=["https://example.org/feed.xml"],
        context_file=cfg_file,
    )

    # weather mode: fetches weather, skips feeds
    b_weather = gather_context(Mode.WEATHER, cfg, context_file=arg_file, bypass_cache=True)
    assert b_weather.is_fixture is False
    assert b_weather.location == "Testville"
    assert b_weather.notes == ["from arg"]
    assert len(calls["weather"]) == 1 and calls["weather"][0]["bypass_cache"] is True
    assert len(calls["feeds"]) == 0
    assert calls["system"][-1]["sunrise_iso"] == "2026-05-14T06:00"

    # paperzine mode: fetches feeds, skips weather
    calls["weather"].clear()
    calls["feeds"].clear()
    b_zine = gather_context(Mode.PAPERZINE, cfg)
    assert len(calls["weather"]) == 0
    assert len(calls["feeds"]) == 1
    assert len(b_zine.headlines) == 1

    # focus_hud mode: skips both weather and feeds, builds focus
    calls["weather"].clear()
    calls["feeds"].clear()
    b_focus = gather_context(Mode.FOCUS_HUD, cfg)
    assert len(calls["weather"]) == 0
    assert len(calls["feeds"]) == 0
    assert b_focus.focus is not None

    # Fault isolation: unexpected exceptions from every provider become warnings
    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(open_meteo_mod, "fetch_weather", _boom)
    monkeypatch.setattr(feeds_mod, "fetch_feeds", _boom)
    monkeypatch.setattr(local_context_mod, "read_system_telemetry", _boom)

    b_fault = gather_context(Mode.MORNING_BRIEF, cfg)
    assert b_fault.weather is None
    assert b_fault.headlines == []
    assert b_fault.system is None
    joined = "\n".join(b_fault.provider_warnings)
    assert "weather: provider exploded" in joined
    assert "feeds: provider exploded" in joined
    assert "system: provider exploded" in joined


def test_gather_context_truncates_overlong_config_location_and_bounds_warnings(
    tmp_path: Path,
) -> None:
    cfg = GenUIConfig(
        location="A" * 160,
        cache_dir=tmp_path / "cache",
    )
    bundle = gather_context(Mode.FOCUS_HUD, cfg, offline=False)
    assert len(bundle.location) <= 120
    assert bundle.location.endswith("...")
    assert all(len(w) <= 220 for w in bundle.provider_warnings)
