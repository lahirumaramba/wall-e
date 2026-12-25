"""Unit tests for genui.context.models and package export surface."""

from __future__ import annotations

import json
import math
from typing import Any

import pytest
from pydantic import ValidationError

import genui.context as ctx_pkg
from genui.context.models import (
    CommuteContext,
    CommuteLeg,
    ContextBundle,
    DailyForecast,
    FocusContext,
    FocusTask,
    HeadlineItem,
    HourlyForecast,
    ScheduleContext,
    ScheduleEvent,
    SystemContext,
    WeatherContext,
)


def _sample_bundle() -> ContextBundle:
    return ContextBundle(
        timestamp_iso="2026-05-14T09:30:00-07:00",
        timezone="America/Los_Angeles",
        location="San Francisco, CA",
        weather=WeatherContext(
            location="San Francisco, CA",
            latitude=37.7749,
            longitude=-122.4194,
            timezone="America/Los_Angeles",
            units="metric",
            temperature=19.4,
            feels_like=18.8,
            temp_high=22.0,
            temp_low=11.5,
            humidity_pct=56,
            wind_speed=15.0,
            wind_direction_deg=290,
            wind_direction="NW",
            wind_gusts=22.0,
            uv_index=6.2,
            uv_index_max=6.8,
            precip_probability=10,
            precip_mm=0.0,
            wmo_code=1,
            condition="Mostly Sunny",
            icon="sun",
            is_day=True,
            sunrise_iso="2026-05-14T05:58",
            sunset_iso="2026-05-14T20:13",
            hourly=[
                HourlyForecast(
                    time_iso="2026-05-14T10:00",
                    temperature=19.4,
                    feels_like=18.8,
                    precip_probability=5,
                    precip_mm=0.0,
                    wind_speed=14.0,
                    uv_index=5.5,
                    wmo_code=1,
                    condition="Mainly clear",
                    icon="sun",
                ),
                HourlyForecast(
                    time_iso="2026-05-14T11:00",
                    hour_label="11h",
                    temperature=20.1,
                    icon="partly_cloudy",
                ),
            ],
            daily=[
                DailyForecast(
                    date_iso="2026-05-14",
                    temp_max=22.0,
                    temp_min=11.5,
                    precip_probability=10,
                    precip_sum_mm=0.0,
                    uv_index_max=6.8,
                    wind_speed_max=20.0,
                    sunrise_iso="2026-05-14T05:58",
                    sunset_iso="2026-05-14T20:13",
                    wmo_code=1,
                    condition="Mostly sunny",
                    icon="sun",
                )
            ],
            source="open-meteo",
            fetched_at_iso="2026-05-14T16:30:00+00:00",
            stale=False,
        ),
        schedule=ScheduleContext(
            date_iso="2026-05-14",
            events=[
                ScheduleEvent(
                    title="Standup",
                    start_iso="2026-05-14T09:00:00-07:00",
                    end_iso="2026-05-14T09:30:00-07:00",
                    location="Room A",
                    notes="Quick sync",
                    status="past",
                    category="meeting",
                ),
                ScheduleEvent(
                    title="Launch Day",
                    start_iso="2026-05-14",
                    all_day=True,
                    status="now",
                ),
            ],
            next_event_title="Design Review",
            next_event_in_minutes=45,
            busy_hours_today=2.5,
            free_blocks=["10:00-12:00"],
            source="local-json",
        ),
        focus=FocusContext(
            active=True,
            session_name="Deep Work",
            objective="Finish context layer",
            mode_label="Pomodoro",
            elapsed_minutes=30,
            target_minutes=50,
            sessions_completed=2,
            daily_session_goal=4,
            streak_days=7,
            do_not_disturb=True,
            tasks=[
                FocusTask(text="Write tests", state="active", meta="25m"),
                FocusTask(text="Run mypy", state="todo"),
            ],
            mantra="Keep it simple.",
            mantra_attribution="Desk",
        ),
        headlines=[
            HeadlineItem(
                title="E-Ink Displays Reach New Clarity",
                source="Hardware Wire",
                summary="Zero-dither palettes deliver crisp text.",
                url="https://example.org/eink-clarity",
                published_iso="2026-05-14T08:00:00+00:00",
                category="Hardware",
                reading_minutes=3,
            )
        ],
        commute=CommuteContext(
            origin="Home",
            destination="Studio",
            primary_mode="transit",
            total_duration_minutes=35,
            normal_duration_minutes=30,
            delay_minutes=5,
            status="minor_delay",
            recommended_departure="08:10",
            estimated_arrival="08:45",
            legs=[
                CommuteLeg(
                    mode="train",
                    line="Express Line",
                    from_stop="Central",
                    to_stop="North",
                    departure_time="08:15",
                    arrival_time="08:40",
                    duration_minutes=25,
                    delay_minutes=5,
                    status="delayed",
                    note="Platform 2",
                )
            ],
            advisory="Allow 5 extra minutes.",
            gear_checklist=["Umbrella", "Badge"],
            source="local-json",
        ),
        system=SystemContext(
            hostname="wall-e-pi",
            platform="linux/aarch64",
            is_raspberry_pi=True,
            uptime_seconds=7200,
            uptime_label="2h 0m",
            cpu_load_1m=0.35,
            cpu_temp_c=48.2,
            memory_used_mb=200.0,
            memory_total_mb=512.0,
            disk_used_pct=41.5,
            daylight_progress_pct=25.0,
            daylight_remaining_minutes=620,
            local_time_label="09:30",
            local_date_label="Thu, May 14",
            day_period="morning",
        ),
        notes=["Remember umbrella"],
        provider_warnings=["Using cached feed"],
        is_fixture=False,
        fixture_name=None,
    )


def test_full_bundle_json_round_trip() -> None:
    bundle = _sample_bundle()
    dumped = bundle.model_dump_json()
    reloaded = ContextBundle.model_validate_json(dumped)
    assert reloaded == bundle


@pytest.mark.parametrize(
    ("model_cls", "kwargs"),
    [
        (HourlyForecast, {"time_iso": "2026-05-14T10:00", "temperature": 18.0}),
        (DailyForecast, {"date_iso": "2026-05-14", "temp_max": 22.0, "temp_min": 12.0}),
        (
            WeatherContext,
            {"location": "SF", "temperature": 18.0, "feels_like": 17.5, "condition": "Clear"},
        ),
        (ScheduleEvent, {"title": "Sync", "start_iso": "2026-05-14T09:00:00Z"}),
        (ScheduleContext, {"date_iso": "2026-05-14"}),
        (FocusTask, {"text": "Ship PR"}),
        (FocusContext, {}),
        (HeadlineItem, {"title": "Hello World"}),
        (
            CommuteLeg,
            {
                "mode": "walk",
                "line": "Walk",
                "from_stop": "A",
                "to_stop": "B",
                "departure_time": "08:00",
                "duration_minutes": 10,
            },
        ),
        (
            CommuteContext,
            {"origin": "A", "destination": "B", "total_duration_minutes": 20},
        ),
        (SystemContext, {}),
        (
            ContextBundle,
            {"timestamp_iso": "2026-05-14T09:00:00Z", "location": "San Francisco"},
        ),
    ],
)
def test_all_models_forbid_extra_fields(model_cls: type[Any], kwargs: dict[str, Any]) -> None:
    valid_obj = model_cls(**kwargs)
    assert model_cls.model_validate_json(valid_obj.model_dump_json()) == valid_obj

    with pytest.raises(ValidationError):
        model_cls(**kwargs, unexpected_extra_field="boom")


@pytest.mark.parametrize("bad_num", [True, False, math.nan, math.inf, -math.inf])
def test_numeric_fields_reject_bools_and_non_finite_floats(bad_num: Any) -> None:
    with pytest.raises(ValidationError):
        HourlyForecast(time_iso="2026-05-14T10:00", temperature=bad_num)

    with pytest.raises(ValidationError):
        WeatherContext(
            location="SF",
            temperature=18.0,
            feels_like=18.0,
            condition="Clear",
            wind_speed=bad_num,
        )

    with pytest.raises(ValidationError):
        SystemContext(cpu_load_1m=bad_num)


@pytest.mark.parametrize("bad_int", [True, False])
def test_int_fields_reject_booleans(bad_int: bool) -> None:
    with pytest.raises(ValidationError):
        WeatherContext(
            location="SF",
            temperature=18.0,
            feels_like=18.0,
            condition="Clear",
            humidity_pct=bad_int,
        )
    with pytest.raises(ValidationError):
        FocusContext(elapsed_minutes=bad_int)
    with pytest.raises(ValidationError):
        CommuteContext(origin="A", destination="B", total_duration_minutes=bad_int)
    with pytest.raises(ValidationError):
        SystemContext(uptime_seconds=bad_int)


def test_string_trimming_and_iso_validation() -> None:
    ev = ScheduleEvent(
        title="  Standup  ",
        start_iso=" 2026-05-14T09:00:00Z ",
        location="   ",
        notes="  Agenda  ",
    )
    assert ev.title == "Standup"
    assert ev.location is None
    assert ev.notes == "Agenda"

    with pytest.raises(ValidationError):
        ScheduleEvent(title="   ", start_iso="2026-05-14T09:00:00Z")

    with pytest.raises(ValidationError):
        ScheduleEvent(title="Bad date", start_iso="not-a-datetime")

    with pytest.raises(ValidationError):
        DailyForecast(date_iso="2026-05-14T00:00:00", temp_max=20.0, temp_min=10.0)

    with pytest.raises(ValidationError):
        DailyForecast(date_iso="2026-02-30", temp_max=20.0, temp_min=10.0)


def test_cross_field_invariants() -> None:
    with pytest.raises(ValidationError, match="temp_min must not exceed temp_max"):
        DailyForecast(date_iso="2026-05-14", temp_max=10.0, temp_min=12.0)

    with pytest.raises(ValidationError, match="temp_low must not exceed temp_high"):
        WeatherContext(
            location="SF",
            temperature=15.0,
            feels_like=15.0,
            temp_high=14.0,
            temp_low=18.0,
            condition="Clear",
        )

    with pytest.raises(ValidationError, match="latitude and longitude must both be set"):
        WeatherContext(
            location="SF",
            latitude=37.7,
            longitude=None,
            temperature=15.0,
            feels_like=15.0,
            condition="Clear",
        )

    with pytest.raises(ValidationError, match="earlier than start_iso"):
        ScheduleEvent(
            title="Backwards",
            start_iso="2026-05-14T10:00:00Z",
            end_iso="2026-05-14T09:00:00Z",
        )

    with pytest.raises(ValidationError, match="consistent timezone awareness"):
        ScheduleEvent(
            title="Mixed TZ",
            start_iso="2026-05-14T10:00:00Z",
            end_iso="2026-05-14T11:00:00",
        )

    with pytest.raises(ValidationError, match="memory_used_mb cannot exceed memory_total_mb"):
        SystemContext(memory_used_mb=600.0, memory_total_mb=512.0)


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "vbscript:msgbox(1)",
        "data:text/html,<script>alert(1)</script>",
        "file:///etc/passwd",
        "ftp://example.org/feed.xml",
        "https://example.org/has space",
        "https://example.org/\u200bhidden",
        "https://example.org/\x07bell",
        "https://example.org:99999/badport",
        "https:///missing-host",
    ],
)
def test_headline_url_hardening_rejects_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(ValidationError):
        HeadlineItem(title="Test", url=bad_url)


def test_headline_url_blank_and_qr_safe_url() -> None:
    blank = HeadlineItem(title="No link", url="   ")
    assert blank.url is None
    assert blank.qr_safe_url is None

    short = HeadlineItem(title="Short", url="https://example.org/a")
    assert short.qr_safe_url == "https://example.org/a"

    long_url = "https://example.org/" + ("x" * 260)
    long_item = HeadlineItem(title="Long", url=long_url)
    assert long_item.url == long_url
    assert long_item.qr_safe_url is None


def test_computed_properties_and_prompt_json() -> None:
    bundle = _sample_bundle()
    assert bundle.weather is not None
    assert bundle.weather.temp_unit == "°C"
    assert bundle.weather.speed_unit == "km/h"
    assert bundle.weather.effective_temp_high == 22.0
    assert bundle.weather.effective_temp_low == 11.5
    assert bundle.weather.is_severe is False
    assert bundle.weather.hourly[0].display_hour == "10:00"
    assert bundle.weather.hourly[1].display_hour == "11h"
    assert bundle.weather.daily[0].display_day == "Thu"

    imperial_storm = WeatherContext(
        location="Miami",
        units="imperial",
        temperature=78.0,
        feels_like=82.0,
        wind_speed=35.0,
        condition="Windy",
        icon="wind",
        daily=[DailyForecast(date_iso="2026-05-14", temp_max=84.0, temp_min=71.0)],
    )
    assert imperial_storm.temp_unit == "°F"
    assert imperial_storm.speed_unit == "mph"
    assert imperial_storm.effective_temp_high == 84.0
    assert imperial_storm.effective_temp_low == 71.0
    assert imperial_storm.is_severe is True

    assert bundle.schedule is not None
    assert bundle.schedule.events[0].display_time == "09:00"
    assert bundle.schedule.events[1].display_time == "All day"

    assert bundle.focus is not None
    assert bundle.focus.remaining_minutes == 20
    assert bundle.focus.progress_pct == 60.0

    overtime = FocusContext(elapsed_minutes=70, target_minutes=50)
    assert overtime.remaining_minutes == 0
    assert overtime.progress_pct == 100.0

    assert bundle.system is not None
    assert bundle.system.memory_used_pct == 39.1
    assert SystemContext().memory_used_pct is None

    prompt_str = bundle.to_prompt_json(max_hourly=1, max_events=1, max_headlines=0)
    parsed = json.loads(prompt_str)
    assert len(parsed["weather"]["hourly"]) == 1
    assert len(parsed["schedule"]["events"]) == 1
    assert parsed["headlines"] == []
    # Original bundle must remain unmutated.
    assert len(bundle.weather.hourly) == 2
    assert len(bundle.schedule.events) == 2
    assert len(bundle.headlines) == 1

    summary = bundle.summary_dict()
    assert summary["has_weather"] is True
    assert summary["headline_count"] == 1
    assert summary["warning_count"] == 1
    assert summary["is_fixture"] is False


def test_context_package_public_exports() -> None:
    expected = {
        "ContextBundle",
        "WeatherContext",
        "HourlyForecast",
        "DailyForecast",
        "ScheduleContext",
        "ScheduleEvent",
        "FocusContext",
        "FocusTask",
        "HeadlineItem",
        "CommuteContext",
        "CommuteLeg",
        "SystemContext",
        "gather_context",
        "list_fixtures",
        "get_fixture",
        "fetch_weather",
        "fetch_feeds",
        "fetch_headlines",
        "load_local_context_file",
        "read_system_telemetry",
    }
    assert expected.issubset(set(ctx_pkg.__all__))
    for name in expected:
        assert hasattr(ctx_pkg, name)
