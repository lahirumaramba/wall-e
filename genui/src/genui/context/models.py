"""Strict Pydantic v2 domain models for Wall-E genui context gathering."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import date, datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from genui.schema import WeatherIconName

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid numeric inputs")
    return value


def _require_finite(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("Value must be a finite number")
    return value


def _strip_non_empty(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError("Value must be a non-empty string")
        return stripped
    return value


def _strip_optional(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


def _validate_iso_datetime(value: str) -> str:
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 datetime: {value!r}") from exc
    return value


def _validate_iso_date(value: str) -> str:
    if not _ISO_DATE_RE.match(value):
        raise ValueError(f"Invalid ISO-8601 date (expected YYYY-MM-DD): {value!r}")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 date: {value!r}") from exc
    return value


def _validate_optional_http_url(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    cleaned = value.strip()
    if not cleaned:
        return None
    if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in cleaned):
        raise ValueError(
            f"Invalid URL {cleaned!r}: whitespace and control characters are not allowed"
        )
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid URL {cleaned!r}: {exc}") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(
            f"Invalid URL {cleaned!r}: only http:// and https:// URLs with a host are allowed"
        )
    return cleaned


NonBoolInt = Annotated[int, BeforeValidator(_reject_bool)]
FiniteFloat = Annotated[
    float,
    BeforeValidator(_reject_bool),
    AfterValidator(_require_finite),
]
NonNegFiniteFloat = Annotated[
    float,
    Field(ge=0.0),
    BeforeValidator(_reject_bool),
    AfterValidator(_require_finite),
]
PositiveFiniteFloat = Annotated[
    float,
    Field(gt=0.0),
    BeforeValidator(_reject_bool),
    AfterValidator(_require_finite),
]
NonEmptyStr = Annotated[str, BeforeValidator(_strip_non_empty), Field(min_length=1)]
OptionalCleanStr = Annotated[str | None, BeforeValidator(_strip_optional)]
IsoDateTimeStr = Annotated[
    str,
    BeforeValidator(_strip_non_empty),
    Field(min_length=1, max_length=40),
    AfterValidator(_validate_iso_datetime),
]
IsoDateStr = Annotated[
    str,
    BeforeValidator(_strip_non_empty),
    Field(min_length=1, max_length=20),
    AfterValidator(_validate_iso_date),
]
OptionalHttpUrl = Annotated[str | None, BeforeValidator(_validate_optional_http_url)]

_FreeBlockStr = Annotated[
    str,
    BeforeValidator(_strip_non_empty),
    Field(min_length=1, max_length=40),
]
_GearItemStr = Annotated[
    str,
    BeforeValidator(_strip_non_empty),
    Field(min_length=1, max_length=80),
]
_NoteStr = Annotated[
    str,
    BeforeValidator(_strip_non_empty),
    Field(min_length=1, max_length=240),
]
_WarningStr = Annotated[
    str,
    BeforeValidator(_strip_non_empty),
    Field(min_length=1, max_length=240),
]

UnitSystem = Literal["metric", "imperial"]
DayPeriod = Literal["morning", "afternoon", "evening", "night"]
ScheduleEventStatus = Literal["past", "now", "next", "future"]
FocusTaskState = Literal["todo", "done", "active", "warn"]
CommuteMode = Literal["transit", "bike", "walk", "drive", "mixed"]
CommuteLegMode = Literal["walk", "bike", "train", "bus", "subway", "ferry", "drive"]
CommuteStatus = Literal["on_time", "minor_delay", "major_delay", "disrupted"]
CommuteLegStatus = Literal["on_time", "delayed", "cancelled"]

_SEVERE_WEATHER_ICONS = frozenset({"thunderstorm", "heavy_rain", "snow"})
_SEVERE_WMO_CODES = frozenset({65, 67, 75, 82, 86, 95, 96, 99})


class _StrictContextModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class HourlyForecast(_StrictContextModel):
    """Single hourly weather forecast point."""

    time_iso: IsoDateTimeStr
    hour_label: OptionalCleanStr = Field(default=None, max_length=12)
    temperature: FiniteFloat
    feels_like: FiniteFloat | None = None
    precip_probability: NonBoolInt = Field(default=0, ge=0, le=100)
    precip_mm: NonNegFiniteFloat = 0.0
    wind_speed: NonNegFiniteFloat = 0.0
    uv_index: NonNegFiniteFloat | None = None
    wmo_code: NonBoolInt = Field(default=0, ge=0, le=99)
    condition: NonEmptyStr = Field(default="Clear", max_length=64)
    icon: WeatherIconName = "sun"
    is_day: bool = True

    @property
    def display_hour(self) -> str:
        """Compact label (<=8 chars) suitable for chart axes."""
        if self.hour_label is not None:
            return self.hour_label[:8]
        return datetime.fromisoformat(self.time_iso).strftime("%H:%M")


class DailyForecast(_StrictContextModel):
    """Single daily weather forecast summary."""

    date_iso: IsoDateStr
    day_label: OptionalCleanStr = Field(default=None, max_length=12)
    temp_max: FiniteFloat
    temp_min: FiniteFloat
    precip_probability: NonBoolInt = Field(default=0, ge=0, le=100)
    precip_sum_mm: NonNegFiniteFloat = 0.0
    uv_index_max: NonNegFiniteFloat | None = None
    wind_speed_max: NonNegFiniteFloat | None = None
    sunrise_iso: IsoDateTimeStr | None = None
    sunset_iso: IsoDateTimeStr | None = None
    wmo_code: NonBoolInt = Field(default=0, ge=0, le=99)
    condition: NonEmptyStr = Field(default="Clear", max_length=64)
    icon: WeatherIconName = "sun"

    @model_validator(mode="after")
    def _validate_temp_range(self) -> DailyForecast:
        if self.temp_min > self.temp_max:
            raise ValueError("temp_min must not exceed temp_max")
        return self

    @property
    def display_day(self) -> str:
        """Compact weekday label (<=8 chars) suitable for bar charts."""
        if self.day_label is not None:
            return self.day_label[:8]
        return date.fromisoformat(self.date_iso).strftime("%a")


class WeatherContext(_StrictContextModel):
    """Current conditions, 24h hourly series, and 5-day daily forecast."""

    location: NonEmptyStr = Field(max_length=120)
    latitude: FiniteFloat | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: FiniteFloat | None = Field(default=None, ge=-180.0, le=180.0)
    timezone: NonEmptyStr = Field(default="UTC", max_length=64)
    units: UnitSystem = "metric"
    temperature: FiniteFloat
    feels_like: FiniteFloat
    temp_high: FiniteFloat | None = None
    temp_low: FiniteFloat | None = None
    humidity_pct: NonBoolInt = Field(default=0, ge=0, le=100)
    wind_speed: NonNegFiniteFloat = 0.0
    wind_direction_deg: NonBoolInt | None = Field(default=None, ge=0, le=360)
    wind_direction: OptionalCleanStr = Field(default=None, max_length=8)
    wind_gusts: NonNegFiniteFloat | None = None
    uv_index: NonNegFiniteFloat | None = None
    uv_index_max: NonNegFiniteFloat | None = None
    precip_probability: NonBoolInt = Field(default=0, ge=0, le=100)
    precip_mm: NonNegFiniteFloat = 0.0
    wmo_code: NonBoolInt = Field(default=0, ge=0, le=99)
    condition: NonEmptyStr = Field(max_length=64)
    icon: WeatherIconName = "sun"
    is_day: bool = True
    sunrise_iso: IsoDateTimeStr | None = None
    sunset_iso: IsoDateTimeStr | None = None
    alert: OptionalCleanStr = Field(default=None, max_length=160)
    hourly: list[HourlyForecast] = Field(default_factory=list, max_length=48)
    daily: list[DailyForecast] = Field(default_factory=list, max_length=7)
    source: NonEmptyStr = Field(default="open-meteo", max_length=64)
    fetched_at_iso: IsoDateTimeStr | None = None
    stale: bool = False

    @model_validator(mode="after")
    def _validate_weather_invariants(self) -> WeatherContext:
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must both be set or both be None")
        if (
            self.temp_low is not None
            and self.temp_high is not None
            and self.temp_low > self.temp_high
        ):
            raise ValueError("temp_low must not exceed temp_high")
        return self

    @property
    def temp_unit(self) -> str:
        """Display temperature unit string."""
        return "°C" if self.units == "metric" else "°F"

    @property
    def speed_unit(self) -> str:
        """Display wind-speed unit string."""
        return "km/h" if self.units == "metric" else "mph"

    @property
    def effective_temp_high(self) -> float | None:
        """Today's high temperature, falling back to first daily entry."""
        if self.temp_high is not None:
            return self.temp_high
        return self.daily[0].temp_max if self.daily else None

    @property
    def effective_temp_low(self) -> float | None:
        """Today's low temperature, falling back to first daily entry."""
        if self.temp_low is not None:
            return self.temp_low
        return self.daily[0].temp_min if self.daily else None

    @property
    def is_severe(self) -> bool:
        """Return True when weather conditions warrant a high-priority advisory."""
        high_wind = 50.0 if self.units == "metric" else 31.0
        return (
            self.alert is not None
            or self.icon in _SEVERE_WEATHER_ICONS
            or self.wmo_code in _SEVERE_WMO_CODES
            or self.wind_speed >= high_wind
        )


class ScheduleEvent(_StrictContextModel):
    """Single scheduled calendar event."""

    title: NonEmptyStr = Field(max_length=120)
    start_iso: IsoDateTimeStr
    end_iso: IsoDateTimeStr | None = None
    time_label: OptionalCleanStr = Field(default=None, max_length=16)
    location: OptionalCleanStr = Field(default=None, max_length=120)
    notes: OptionalCleanStr = Field(default=None, max_length=240)
    all_day: bool = False
    status: ScheduleEventStatus = "future"
    category: OptionalCleanStr = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def _validate_time_order(self) -> ScheduleEvent:
        if self.end_iso is not None:
            start_dt = datetime.fromisoformat(self.start_iso)
            end_dt = datetime.fromisoformat(self.end_iso)
            if (start_dt.tzinfo is None) != (end_dt.tzinfo is None):
                raise ValueError("start_iso and end_iso must have consistent timezone awareness")
            if end_dt < start_dt:
                raise ValueError("end_iso must not be earlier than start_iso")
        return self

    @property
    def display_time(self) -> str:
        """Compact time label (<=12 chars) for timeline display."""
        if self.time_label is not None:
            return self.time_label[:12]
        if self.all_day:
            return "All day"
        return datetime.fromisoformat(self.start_iso).strftime("%H:%M")


class ScheduleContext(_StrictContextModel):
    """Daily schedule summary and ordered event list."""

    date_iso: IsoDateStr
    events: list[ScheduleEvent] = Field(default_factory=list, max_length=64)
    next_event_title: OptionalCleanStr = Field(default=None, max_length=120)
    next_event_in_minutes: NonBoolInt | None = Field(default=None, ge=0, le=10080)
    busy_hours_today: NonNegFiniteFloat = Field(default=0.0, le=24.0)
    free_blocks: list[_FreeBlockStr] = Field(default_factory=list, max_length=12)
    source: NonEmptyStr = Field(default="local", max_length=64)


class FocusTask(_StrictContextModel):
    """Checklist task inside a focus session."""

    text: NonEmptyStr = Field(max_length=120)
    state: FocusTaskState = "todo"
    meta: OptionalCleanStr = Field(default=None, max_length=24)


class FocusContext(_StrictContextModel):
    """Deep-work / focus HUD session state and task checklist."""

    active: bool = False
    session_name: NonEmptyStr = Field(default="Deep Work", max_length=80)
    objective: OptionalCleanStr = Field(default=None, max_length=160)
    mode_label: NonEmptyStr = Field(default="Pomodoro", max_length=32)
    elapsed_minutes: NonBoolInt = Field(default=0, ge=0, le=1440)
    target_minutes: NonBoolInt = Field(default=50, ge=1, le=1440)
    sessions_completed: NonBoolInt = Field(default=0, ge=0, le=50)
    daily_session_goal: NonBoolInt = Field(default=4, ge=1, le=50)
    streak_days: NonBoolInt = Field(default=0, ge=0, le=36500)
    do_not_disturb: bool = False
    tasks: list[FocusTask] = Field(default_factory=list, max_length=20)
    mantra: OptionalCleanStr = Field(default=None, max_length=240)
    mantra_attribution: OptionalCleanStr = Field(default=None, max_length=60)

    @property
    def remaining_minutes(self) -> int:
        """Remaining minutes in the current focus block (0 when in overtime)."""
        return max(0, self.target_minutes - self.elapsed_minutes)

    @property
    def progress_pct(self) -> float:
        """Clamped 0..100 completion percentage of the current focus block."""
        return min(100.0, round((self.elapsed_minutes / self.target_minutes) * 100.0, 1))


class HeadlineItem(_StrictContextModel):
    """Sanitized RSS/Atom headline item with safe optional HTTP(S) URL."""

    title: NonEmptyStr = Field(max_length=200)
    source: NonEmptyStr = Field(default="Feed", max_length=80)
    summary: OptionalCleanStr = Field(default=None, max_length=400)
    url: OptionalHttpUrl = Field(default=None, max_length=512)
    published_iso: IsoDateTimeStr | None = None
    category: OptionalCleanStr = Field(default=None, max_length=40)
    reading_minutes: NonBoolInt | None = Field(default=None, ge=1, le=240)

    @property
    def qr_safe_url(self) -> str | None:
        """Return URL if safe and short enough (<=256 chars) for a QR code."""
        if self.url is not None and len(self.url) <= 256:
            return self.url
        return None


class CommuteLeg(_StrictContextModel):
    """Single transit/walk/bike/drive leg of a commute."""

    mode: CommuteLegMode
    line: NonEmptyStr = Field(max_length=48)
    from_stop: NonEmptyStr = Field(max_length=64)
    to_stop: NonEmptyStr = Field(max_length=64)
    departure_time: NonEmptyStr = Field(max_length=16)
    arrival_time: OptionalCleanStr = Field(default=None, max_length=16)
    duration_minutes: NonBoolInt = Field(ge=1, le=720)
    delay_minutes: NonBoolInt = Field(default=0, ge=0, le=360)
    status: CommuteLegStatus = "on_time"
    note: OptionalCleanStr = Field(default=None, max_length=100)


class CommuteContext(_StrictContextModel):
    """End-to-end commute summary, legs, advisories, and gear checklist."""

    origin: NonEmptyStr = Field(max_length=80)
    destination: NonEmptyStr = Field(max_length=80)
    primary_mode: CommuteMode = "transit"
    total_duration_minutes: NonBoolInt = Field(ge=1, le=720)
    normal_duration_minutes: NonBoolInt | None = Field(default=None, ge=1, le=720)
    delay_minutes: NonBoolInt = Field(default=0, ge=0, le=360)
    status: CommuteStatus = "on_time"
    recommended_departure: OptionalCleanStr = Field(default=None, max_length=16)
    estimated_arrival: OptionalCleanStr = Field(default=None, max_length=16)
    legs: list[CommuteLeg] = Field(default_factory=list, max_length=8)
    advisory: OptionalCleanStr = Field(default=None, max_length=160)
    gear_checklist: list[_GearItemStr] = Field(default_factory=list, max_length=8)
    source: NonEmptyStr = Field(default="local", max_length=64)


class SystemContext(_StrictContextModel):
    """Local clock, daylight progress, and optional Linux/Raspberry Pi telemetry."""

    hostname: NonEmptyStr = Field(default="localhost", max_length=64)
    platform: NonEmptyStr = Field(default="linux", max_length=64)
    is_raspberry_pi: bool = False
    uptime_seconds: NonBoolInt | None = Field(default=None, ge=0)
    uptime_label: OptionalCleanStr = Field(default=None, max_length=32)
    cpu_load_1m: NonNegFiniteFloat | None = None
    cpu_temp_c: FiniteFloat | None = Field(default=None, ge=-40.0, le=125.0)
    memory_used_mb: NonNegFiniteFloat | None = None
    memory_total_mb: PositiveFiniteFloat | None = None
    disk_used_pct: NonNegFiniteFloat | None = Field(default=None, le=100.0)
    daylight_progress_pct: NonNegFiniteFloat | None = Field(default=None, le=100.0)
    daylight_remaining_minutes: NonBoolInt | None = Field(default=None, ge=0, le=1440)
    local_time_label: OptionalCleanStr = Field(default=None, max_length=24)
    local_date_label: OptionalCleanStr = Field(default=None, max_length=40)
    day_period: DayPeriod = "morning"

    @model_validator(mode="after")
    def _validate_memory_bounds(self) -> SystemContext:
        if (
            self.memory_used_mb is not None
            and self.memory_total_mb is not None
            and self.memory_used_mb > self.memory_total_mb
        ):
            raise ValueError("memory_used_mb cannot exceed memory_total_mb")
        return self

    @property
    def memory_used_pct(self) -> float | None:
        """Percentage of RAM used, or None when memory telemetry is absent."""
        if self.memory_used_mb is None or self.memory_total_mb is None:
            return None
        return round((self.memory_used_mb / self.memory_total_mb) * 100.0, 1)


class ContextBundle(_StrictContextModel):
    """Unified context payload passed into the agentic UI synthesizer."""

    timestamp_iso: IsoDateTimeStr
    timezone: NonEmptyStr = Field(default="UTC", max_length=64)
    location: NonEmptyStr = Field(max_length=120)
    weather: WeatherContext | None = None
    schedule: ScheduleContext | None = None
    focus: FocusContext | None = None
    headlines: list[HeadlineItem] = Field(default_factory=list, max_length=50)
    commute: CommuteContext | None = None
    system: SystemContext | None = None
    notes: list[_NoteStr] = Field(default_factory=list, max_length=20)
    provider_warnings: list[_WarningStr] = Field(default_factory=list, max_length=50)
    is_fixture: bool = False
    fixture_name: OptionalCleanStr = Field(default=None, max_length=64)

    def to_prompt_json(
        self,
        *,
        max_hourly: int = 12,
        max_events: int = 10,
        max_headlines: int = 8,
    ) -> str:
        """Serialize a bounded JSON representation for LLM prompts without mutating self."""
        hourly_cap = max(0, max_hourly)
        events_cap = max(0, max_events)
        headlines_cap = max(0, max_headlines)

        payload = self.model_dump(mode="json", exclude_none=True)
        if isinstance(payload.get("weather"), dict) and "hourly" in payload["weather"]:
            payload["weather"]["hourly"] = payload["weather"]["hourly"][:hourly_cap]
        if isinstance(payload.get("schedule"), dict) and "events" in payload["schedule"]:
            payload["schedule"]["events"] = payload["schedule"]["events"][:events_cap]
        if "headlines" in payload:
            payload["headlines"] = payload["headlines"][:headlines_cap]

        return json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)

    def summary_dict(self) -> dict[str, Any]:
        """Return compact telemetry metadata describing populated sections."""
        return {
            "timestamp_iso": self.timestamp_iso,
            "timezone": self.timezone,
            "location": self.location,
            "has_weather": self.weather is not None,
            "has_schedule": self.schedule is not None,
            "has_focus": self.focus is not None,
            "headline_count": len(self.headlines),
            "has_commute": self.commute is not None,
            "has_system": self.system is not None,
            "note_count": len(self.notes),
            "warning_count": len(self.provider_warnings),
            "is_fixture": self.is_fixture,
            "fixture_name": self.fixture_name,
        }


__all__ = [
    "CommuteContext",
    "CommuteLeg",
    "CommuteLegMode",
    "CommuteLegStatus",
    "CommuteMode",
    "CommuteStatus",
    "ContextBundle",
    "DailyForecast",
    "DayPeriod",
    "FiniteFloat",
    "FocusContext",
    "FocusTask",
    "FocusTaskState",
    "HeadlineItem",
    "HourlyForecast",
    "IsoDateStr",
    "IsoDateTimeStr",
    "NonBoolInt",
    "NonEmptyStr",
    "NonNegFiniteFloat",
    "OptionalCleanStr",
    "OptionalHttpUrl",
    "PositiveFiniteFloat",
    "ScheduleContext",
    "ScheduleEvent",
    "ScheduleEventStatus",
    "SystemContext",
    "UnitSystem",
    "WeatherContext",
]
