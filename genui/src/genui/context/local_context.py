"""Local schedule (.ics / .json), focus, clock/daylight, and Pi system telemetry (F06)."""

from __future__ import annotations

import json
import math
import platform
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from genui.context.models import (
    CommuteContext,
    DayPeriod,
    FocusContext,
    FocusTask,
    ScheduleContext,
    ScheduleEvent,
    ScheduleEventStatus,
    SystemContext,
)

MAX_CONTEXT_FILE_BYTES: int = 2 * 1024 * 1024
MAX_PARSED_EVENTS: int = 200
MAX_SCHEDULE_EVENTS: int = 16
MAX_TITLE_LEN: int = 120
MAX_LOCATION_LEN: int = 120
MAX_NOTES_LEN: int = 240
MAX_CATEGORY_LEN: int = 32
MAX_NOTE_LEN: int = 240
MAX_NOTES: int = 20
_MAX_WARNING_LEN: int = 220
_MAX_UPTIME_SECONDS: float = 1e12
DEFAULT_SUNRISE_HM: tuple[int, int] = (6, 30)
DEFAULT_SUNSET_HM: tuple[int, int] = (19, 30)
DEFAULT_EVENT_DURATION_MINUTES: int = 30

_WHITESPACE_RE = re.compile(r"\s+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_ICS_DATE_RE = re.compile(r"^\d{8}$")
_ICS_UTC_DT_RE = re.compile(r"^\d{8}T\d{6}Z$")
_ICS_LOCAL_DT_RE = re.compile(r"^\d{8}T\d{6}$")
_ICS_DURATION_RE = re.compile(
    r"^([+-])?P(?:(\d+)W|(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?)$"
)
_SHORT_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_ISO_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_WINDOWS_TZ_MAP: dict[str, str] = {
    "pacific standard time": "America/Los_Angeles",
    "mountain standard time": "America/Denver",
    "central standard time": "America/Chicago",
    "eastern standard time": "America/New_York",
    "gmt standard time": "Europe/London",
    "w. europe standard time": "Europe/Berlin",
    "romance standard time": "Europe/Paris",
    "tokyo standard time": "Asia/Tokyo",
    "utc": "UTC",
    "coordinated universal time": "UTC",
}
_VALID_EVENT_STATUSES: frozenset[str] = frozenset({"past", "now", "next", "future"})


class _IcsEventError(ValueError):
    """Internal per-VEVENT parse error isolated from sibling events."""


@dataclass(slots=True)
class LocalFilePayload:
    """Result of parsing a local ``.ics`` or ``.json`` context file."""

    schedule: ScheduleContext | None = None
    focus: FocusContext | None = None
    commute: CommuteContext | None = None
    notes: list[str] = field(default_factory=list)
    location_override: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _ParsedEvent:
    title: str
    start_dt: datetime
    end_dt: datetime | None
    start_iso: str
    end_iso: str | None
    time_label: str | None
    location: str | None
    notes: str | None
    all_day: bool
    category: str | None
    explicit_status: ScheduleEventStatus | None = None


def _reject_non_finite_json(token: str) -> Any:
    raise ValueError(f"Non-finite JSON number {token!r} is not allowed")


def _resolve_now_and_tz(
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> tuple[datetime, tzinfo]:
    if now is None:
        current = datetime.now().astimezone()
    elif now.tzinfo is None:
        tz_attach = local_tz if local_tz is not None else datetime.now().astimezone().tzinfo
        current = now.replace(tzinfo=tz_attach or UTC)
    else:
        current = now

    effective_tz = local_tz if local_tz is not None else (current.tzinfo or UTC)
    try:
        return current.astimezone(effective_tz), effective_tz
    except OverflowError:
        return current.replace(tzinfo=effective_tz), effective_tz


def _safe_utc_sort_key(dt: datetime) -> datetime:
    try:
        return dt.astimezone(UTC)
    except OverflowError:
        return (
            datetime.max.replace(tzinfo=UTC)
            if dt.year >= 5000
            else datetime.min.replace(tzinfo=UTC)
        )


def _safe_add_timedelta(dt: datetime, delta: timedelta) -> datetime:
    try:
        return dt + delta
    except OverflowError:
        if delta >= timedelta(0):
            return datetime.max.replace(tzinfo=dt.tzinfo)
        return datetime.min.replace(tzinfo=dt.tzinfo)


def _bound_warning(msg: str) -> str:
    return sanitize_text(str(msg), max_len=_MAX_WARNING_LEN, single_line=True)


def sanitize_text(value: str, *, max_len: int, single_line: bool = True) -> str:
    """Strip NUL and Unicode Cc/Cf control chars, normalize whitespace, and bound length."""
    if max_len <= 0 or not value:
        return ""

    if single_line:
        normalized = value.replace("\r", " ").replace("\n", " ").replace("\t", " ")
        filtered = "".join(
            ch for ch in normalized if ch != "\x00" and unicodedata.category(ch) not in ("Cc", "Cf")
        )
        cleaned = _WHITESPACE_RE.sub(" ", filtered).strip()
    else:
        normalized = value.replace("\r\n", "\n").replace("\r", "\n")
        filtered = "".join(
            ch
            for ch in normalized
            if ch in ("\n", "\t") or (ch != "\x00" and unicodedata.category(ch) not in ("Cc", "Cf"))
        )
        lines = [line.rstrip(" \t") for line in filtered.split("\n")]
        cleaned = _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()

    if len(cleaned) <= max_len:
        return cleaned
    if max_len >= 4:
        return cleaned[: max_len - 3].rstrip() + "..."
    return cleaned[:max_len]


def _read_bounded_text(path: Path) -> tuple[str | None, str | None]:
    try:
        if not path.exists():
            return None, _bound_warning(f"Context file not found: {path}")
        if not path.is_file():
            return None, _bound_warning(f"Context path is not a regular file: {path}")
        if path.stat().st_size > MAX_CONTEXT_FILE_BYTES:
            return None, _bound_warning(
                f"Context file exceeds {MAX_CONTEXT_FILE_BYTES} byte limit: {path}"
            )
        with path.open("rb") as handle:
            raw_bytes = handle.read(MAX_CONTEXT_FILE_BYTES + 1)
        if len(raw_bytes) > MAX_CONTEXT_FILE_BYTES:
            return None, _bound_warning(
                f"Context file exceeds {MAX_CONTEXT_FILE_BYTES} byte limit: {path}"
            )
        return raw_bytes.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return None, _bound_warning(f"Context file is not valid UTF-8: {path}")
    except OSError as exc:
        return None, _bound_warning(f"Failed to read context file {path}: {exc}")


def unfold_ics_lines(raw_text: str) -> list[str]:
    """Unfold RFC 5545 folded content lines across CRLF, LF, and bare CR endings."""
    text = raw_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    unfolded: list[str] = []
    for line in text.split("\n"):
        if line.startswith((" ", "\t")):
            if unfolded:
                unfolded[-1] += line[1:]
            else:
                stripped = line.lstrip(" \t")
                if stripped:
                    unfolded.append(stripped)
        elif line != "":
            unfolded.append(line)
    return unfolded


def unescape_ics_text(value: str) -> str:
    """Single-pass RFC 5545 TEXT unescaper (prevents ``\\\\n`` double-unescaping)."""
    out: list[str] = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "\\" and i + 1 < n:
            nxt = value[i + 1]
            if nxt == "\\":
                out.append("\\")
            elif nxt in ("n", "N"):
                out.append("\n")
            elif nxt == ",":
                out.append(",")
            elif nxt == ";":
                out.append(";")
            else:
                out.append("\\" + nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_ics_content_line(line: str) -> tuple[str, dict[str, str], str] | None:
    """Parse one unfolded RFC 5545 content line respecting double-quoted parameters."""
    in_quotes = False
    colon_idx = -1
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon_idx = idx
            break
    if colon_idx == -1:
        return None

    left = line[:colon_idx]
    value = line[colon_idx + 1 :]

    segments: list[str] = []
    start = 0
    in_quotes = False
    for idx, ch in enumerate(left):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ";" and not in_quotes:
            segments.append(left[start:idx])
            start = idx + 1
    segments.append(left[start:])

    prop_name = segments[0].strip().upper()
    if not prop_name:
        return None

    params: dict[str, str] = {}
    for seg in segments[1:]:
        p_key, sep, p_val = seg.partition("=")
        if not sep:
            continue
        key_norm = p_key.strip().upper()
        val_norm = p_val.strip()
        if len(val_norm) >= 2 and val_norm[0] == '"' and val_norm[-1] == '"':
            val_norm = val_norm[1:-1]
        if key_norm:
            params[key_norm] = val_norm

    return prop_name, params, value


def _parse_ics_datetime(
    raw_value: str,
    params: dict[str, str],
    *,
    local_tz: tzinfo,
    warnings: list[str],
) -> tuple[datetime, str, bool]:
    value_type = params.get("VALUE", "").strip().upper()
    tzid = params.get("TZID", "").strip()
    raw = raw_value.strip()

    if value_type == "DATE" or _ICS_DATE_RE.fullmatch(raw):
        if not _ICS_DATE_RE.fullmatch(raw):
            raise _IcsEventError(f"Invalid ICS DATE value {raw!r}")
        try:
            d_obj = date(int(raw[0:4]), int(raw[4:6]), int(raw[6:8]))
        except ValueError as exc:
            raise _IcsEventError(f"Invalid calendar date {raw!r}") from exc
        sort_dt = datetime(d_obj.year, d_obj.month, d_obj.day, 0, 0, tzinfo=local_tz)
        return sort_dt, d_obj.isoformat(), True

    if _ICS_UTC_DT_RE.fullmatch(raw):
        try:
            utc_dt = datetime(
                int(raw[0:4]),
                int(raw[4:6]),
                int(raw[6:8]),
                int(raw[9:11]),
                int(raw[11:13]),
                int(raw[13:15]),
                tzinfo=UTC,
            )
            local_dt = utc_dt.astimezone(local_tz)
        except (ValueError, OverflowError) as exc:
            raise _IcsEventError(f"Invalid UTC ICS datetime {raw!r}") from exc
        return local_dt, local_dt.isoformat(), False

    if _ICS_LOCAL_DT_RE.fullmatch(raw):
        resolved_tz: tzinfo = local_tz
        if tzid:
            clean_tzid = tzid.lstrip("/")
            mapped_tzid = _WINDOWS_TZ_MAP.get(clean_tzid.lower(), clean_tzid)
            try:
                resolved_tz = ZoneInfo(mapped_tzid)
            except (ZoneInfoNotFoundError, ValueError):
                warnings.append(_bound_warning(f"ICS unknown TZID {tzid!r}; using local timezone"))
                resolved_tz = local_tz
        try:
            dt_obj = datetime(
                int(raw[0:4]),
                int(raw[4:6]),
                int(raw[6:8]),
                int(raw[9:11]),
                int(raw[11:13]),
                int(raw[13:15]),
                tzinfo=resolved_tz,
            )
            local_dt = dt_obj.astimezone(local_tz)
        except (ValueError, OverflowError) as exc:
            raise _IcsEventError(f"Invalid ICS datetime {raw!r}") from exc
        return local_dt, local_dt.isoformat(), False

    raise _IcsEventError(f"Invalid ICS date/time {raw!r}")


def _parse_ics_duration(raw_value: str) -> timedelta:
    text = raw_value.strip().upper()
    match = _ICS_DURATION_RE.fullmatch(text)
    if match is None or text in ("P", "+P", "-P", "PT", "+PT", "-PT"):
        raise _IcsEventError(f"Invalid ICS DURATION {raw_value!r}")
    sign, weeks, days, hours, minutes, seconds = match.groups()
    if sign == "-":
        raise _IcsEventError(f"Negative ICS DURATION {raw_value!r} is not supported")
    if not any((weeks, days, hours, minutes, seconds)):
        raise _IcsEventError(f"Empty ICS DURATION {raw_value!r}")
    try:
        return timedelta(
            weeks=int(weeks or 0),
            days=int(days or 0),
            hours=int(hours or 0),
            minutes=int(minutes or 0),
            seconds=int(seconds or 0),
        )
    except (ValueError, OverflowError) as exc:
        raise _IcsEventError(f"ICS DURATION out of range {raw_value!r}") from exc


def _compute_busy_and_free(
    events: list[_ParsedEvent],
    *,
    target_date: date,
    local_tz: tzinfo,
) -> tuple[float, list[str]]:
    day_start = datetime(
        target_date.year, target_date.month, target_date.day, 0, 0, tzinfo=local_tz
    )
    day_end = _safe_add_timedelta(day_start, timedelta(days=1))

    intervals: list[tuple[datetime, datetime]] = []
    for ev in events:
        if ev.all_day:
            continue
        try:
            ev_start = ev.start_dt.astimezone(local_tz)
            ev_end = (
                ev.end_dt.astimezone(local_tz)
                if ev.end_dt is not None
                else _safe_add_timedelta(
                    ev_start, timedelta(minutes=DEFAULT_EVENT_DURATION_MINUTES)
                )
            )
        except OverflowError:
            continue
        clipped_start = max(day_start, ev_start)
        clipped_end = min(day_end, ev_end)
        if clipped_end > clipped_start:
            intervals.append((clipped_start, clipped_end))

    if not intervals:
        return 0.0, ["08:00-18:00"]

    intervals.sort(key=lambda pair: pair[0])
    merged: list[tuple[datetime, datetime]] = [intervals[0]]
    for start_dt, end_dt in intervals[1:]:
        prev_start, prev_end = merged[-1]
        if start_dt <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end_dt))
        else:
            merged.append((start_dt, end_dt))

    busy_seconds = sum((end_dt - start_dt).total_seconds() for start_dt, end_dt in merged)
    busy_hours = min(24.0, round(busy_seconds / 3600.0, 1))

    work_start = datetime(
        target_date.year, target_date.month, target_date.day, 8, 0, tzinfo=local_tz
    )
    work_end = datetime(
        target_date.year, target_date.month, target_date.day, 18, 0, tzinfo=local_tz
    )
    cursor = work_start
    free_blocks: list[str] = []
    for start_dt, end_dt in merged:
        if end_dt <= work_start:
            continue
        if start_dt >= work_end:
            break
        if start_dt > cursor and (start_dt - cursor) >= timedelta(minutes=30):
            free_blocks.append(f"{cursor.strftime('%H:%M')}-{start_dt.strftime('%H:%M')}")
        cursor = max(cursor, min(end_dt, work_end))
    if work_end > cursor and (work_end - cursor) >= timedelta(minutes=30):
        free_blocks.append(f"{cursor.strftime('%H:%M')}-{work_end.strftime('%H:%M')}")

    return busy_hours, free_blocks[:12]


def _finalize_schedule(
    parsed_events: list[_ParsedEvent],
    *,
    now: datetime,
    local_tz: tzinfo,
    source: str,
    date_iso_override: str | None = None,
    warnings: list[str] | None = None,
) -> ScheduleContext:
    sorted_events = sorted(
        parsed_events,
        key=lambda ev: (_safe_utc_sort_key(ev.start_dt), 0 if ev.all_day else 1, ev.title.lower()),
    )

    if len(sorted_events) > MAX_SCHEDULE_EVENTS:
        win_start = _safe_add_timedelta(now, -timedelta(hours=2))
        win_end = _safe_add_timedelta(now, timedelta(hours=48))
        in_window = [
            ev
            for ev in sorted_events
            if ev.start_dt.date() == now.date()
            or (
                ev.all_day
                and ev.end_dt is not None
                and ev.start_dt.date() <= now.date() < ev.end_dt.date()
            )
            or (win_start <= ev.start_dt <= win_end)
        ]
        selected = (
            in_window[:MAX_SCHEDULE_EVENTS] if in_window else sorted_events[:MAX_SCHEDULE_EVENTS]
        )
    else:
        selected = sorted_events

    next_promoted = False
    next_event_title: str | None = None
    next_event_in_minutes: int | None = None
    final_events: list[ScheduleEvent] = []
    valid_parsed: list[_ParsedEvent] = []

    for ev in selected:
        candidate_next = False
        if ev.explicit_status is not None:
            status: ScheduleEventStatus = ev.explicit_status
            if status == "next" and next_event_title is None:
                candidate_next = True
        else:
            if ev.all_day:
                ev_date = ev.start_dt.date()
                today = now.date()
                if ev.end_dt is not None and ev.end_dt.date() > ev_date:
                    end_date = ev.end_dt.date()
                    if today >= end_date:
                        status = "past"
                    elif ev_date <= today < end_date:
                        status = "now"
                    else:
                        status = "future"
                else:
                    if ev_date < today:
                        status = "past"
                    elif ev_date == today:
                        status = "now"
                    else:
                        status = "future"
            else:
                eff_end = (
                    ev.end_dt
                    if ev.end_dt is not None
                    else _safe_add_timedelta(
                        ev.start_dt, timedelta(minutes=DEFAULT_EVENT_DURATION_MINUTES)
                    )
                )
                if eff_end <= now:
                    status = "past"
                elif ev.start_dt <= now < eff_end:
                    status = "now"
                else:
                    status = "future"

            if status == "future" and not next_promoted:
                status = "next"
                candidate_next = True

        try:
            event_model = ScheduleEvent(
                title=ev.title,
                start_iso=ev.start_iso,
                end_iso=ev.end_iso,
                time_label=ev.time_label,
                location=ev.location,
                notes=ev.notes,
                all_day=ev.all_day,
                status=status,
                category=ev.category,
            )
        except (ValidationError, ValueError, OverflowError) as exc:
            if warnings is not None:
                warnings.append(
                    _bound_warning(f"Skipped invalid schedule event {ev.title!r}: {exc}")
                )
            continue

        final_events.append(event_model)
        valid_parsed.append(ev)
        if candidate_next:
            next_promoted = True
            next_event_title = ev.title
            try:
                delta_min = int((ev.start_dt - now).total_seconds() // 60)
            except OverflowError:
                delta_min = 10080 if ev.start_dt.year >= now.year else 0
            next_event_in_minutes = max(0, min(10080, delta_min))

    target_date = now.date()
    if date_iso_override is not None:
        try:
            target_date = date.fromisoformat(date_iso_override)
        except ValueError:
            target_date = now.date()

    busy_hours, free_blocks = _compute_busy_and_free(
        valid_parsed,
        target_date=target_date,
        local_tz=local_tz,
    )

    return ScheduleContext(
        date_iso=target_date.isoformat(),
        events=final_events,
        next_event_title=next_event_title,
        next_event_in_minutes=next_event_in_minutes,
        busy_hours_today=busy_hours,
        free_blocks=free_blocks,
        source=source,
    )


def _extract_vevent(
    props: dict[str, tuple[dict[str, str], str]],
    *,
    local_tz: tzinfo,
    warnings: list[str],
) -> _ParsedEvent | None:
    status_entry = props.get("STATUS")
    if status_entry is not None and status_entry[1].strip().upper() in {"CANCELLED", "CANCELED"}:
        return None

    dtstart_entry = props.get("DTSTART")
    if dtstart_entry is None:
        warnings.append(_bound_warning("ICS VEVENT skipped: missing DTSTART"))
        return None

    start_params, start_raw = dtstart_entry
    start_dt, start_iso, all_day = _parse_ics_datetime(
        start_raw, start_params, local_tz=local_tz, warnings=warnings
    )

    end_dt: datetime | None = None
    end_iso: str | None = None
    if "DTEND" in props:
        end_params, end_raw = props["DTEND"]
        try:
            parsed_end_dt, parsed_end_iso, end_all_day = _parse_ics_datetime(
                end_raw, end_params, local_tz=local_tz, warnings=warnings
            )
            if parsed_end_dt < start_dt:
                warnings.append(
                    _bound_warning("ICS VEVENT had DTEND earlier than DTSTART; ignoring DTEND")
                )
            elif all_day != end_all_day:
                end_dt = parsed_end_dt
                end_iso = parsed_end_dt.date().isoformat() if all_day else parsed_end_dt.isoformat()
            else:
                end_dt = parsed_end_dt
                end_iso = parsed_end_iso
        except (_IcsEventError, ValueError, OverflowError) as exc:
            warnings.append(_bound_warning(f"ICS VEVENT invalid DTEND ignored: {exc}"))
    elif "DURATION" in props:
        try:
            dur = _parse_ics_duration(props["DURATION"][1])
            end_dt = start_dt + dur
            end_iso = end_dt.date().isoformat() if all_day else end_dt.isoformat()
        except (_IcsEventError, ValueError, OverflowError) as exc:
            end_dt = None
            end_iso = None
            warnings.append(_bound_warning(f"ICS VEVENT invalid DURATION ignored: {exc}"))

    summary_raw = unescape_ics_text(props["SUMMARY"][1]) if "SUMMARY" in props else ""
    title = (
        sanitize_text(summary_raw, max_len=MAX_TITLE_LEN, single_line=True) or "(Untitled event)"
    )

    location_val: str | None = None
    if "LOCATION" in props:
        loc_clean = sanitize_text(
            unescape_ics_text(props["LOCATION"][1]),
            max_len=MAX_LOCATION_LEN,
            single_line=True,
        )
        location_val = loc_clean or None

    notes_val: str | None = None
    if "DESCRIPTION" in props:
        desc_clean = sanitize_text(
            unescape_ics_text(props["DESCRIPTION"][1]),
            max_len=MAX_NOTES_LEN,
            single_line=False,
        )
        notes_val = desc_clean or None

    category_val: str | None = None
    if "CATEGORIES" in props:
        first_cat = unescape_ics_text(props["CATEGORIES"][1]).split(",", 1)[0]
        cat_clean = sanitize_text(first_cat, max_len=MAX_CATEGORY_LEN, single_line=True)
        category_val = cat_clean or None

    time_label = "All day" if all_day else start_dt.strftime("%H:%M")

    return _ParsedEvent(
        title=title,
        start_dt=start_dt,
        end_dt=end_dt,
        start_iso=start_iso,
        end_iso=end_iso,
        time_label=time_label,
        location=location_val,
        notes=notes_val,
        all_day=all_day,
        category=category_val,
    )


def parse_ics_text(
    raw_text: str,
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> tuple[ScheduleContext, list[str]]:
    """Parse RFC 5545 ``.ics`` calendar text into a ``ScheduleContext`` and warnings."""
    current_now, effective_tz = _resolve_now_and_tz(now, local_tz)
    warnings: list[str] = []
    parsed_events: list[_ParsedEvent] = []

    stack: list[str] = []
    saw_vcalendar = False
    current_props: dict[str, tuple[dict[str, str], str]] | None = None
    truncated_warned = False

    for line in unfold_ics_lines(raw_text):
        parsed_line = parse_ics_content_line(line)
        if parsed_line is None:
            continue
        prop_name, params, value = parsed_line

        if prop_name == "BEGIN":
            comp = value.strip().upper()
            if comp == "VCALENDAR":
                saw_vcalendar = True
            if comp == "VEVENT" and "VEVENT" not in stack:
                current_props = {}
            stack.append(comp)
            continue

        if prop_name == "END":
            comp = value.strip().upper()
            if stack and stack[-1] == comp:
                stack.pop()
                if comp == "VEVENT" and current_props is not None:
                    if len(parsed_events) >= MAX_PARSED_EVENTS:
                        if not truncated_warned:
                            warnings.append(
                                f"ICS calendar exceeded {MAX_PARSED_EVENTS} events; truncated"
                            )
                            truncated_warned = True
                    else:
                        try:
                            ev = _extract_vevent(
                                current_props,
                                local_tz=effective_tz,
                                warnings=warnings,
                            )
                            if ev is not None:
                                parsed_events.append(ev)
                        except (_IcsEventError, ValueError, OverflowError) as exc:
                            warnings.append(_bound_warning(f"ICS VEVENT skipped: {exc}"))
                    current_props = None
            else:
                warnings.append(_bound_warning(f"Malformed ICS: mismatched END:{comp}"))
            continue

        if (
            stack
            and stack[-1] == "VEVENT"
            and current_props is not None
            and prop_name not in current_props
        ):
            current_props[prop_name] = (params, value)

    if "VEVENT" in stack:
        warnings.append(_bound_warning("Malformed ICS: unclosed VEVENT block"))
    if not saw_vcalendar and not parsed_events:
        warnings.append(_bound_warning("ICS content missing VCALENDAR/VEVENT blocks"))

    schedule = _finalize_schedule(
        parsed_events,
        now=current_now,
        local_tz=effective_tz,
        source="local-ics",
        warnings=warnings,
    )
    return schedule, warnings


def parse_ics_file(
    path: Path | str,
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> tuple[ScheduleContext | None, list[str]]:
    """Read and parse a local ``.ics`` file safely without raising."""
    raw_text, err = _read_bounded_text(Path(path))
    if err is not None or raw_text is None:
        return None, [_bound_warning(err or f"Failed to read ICS file: {path}")]
    return parse_ics_text(raw_text, now=now, local_tz=local_tz)


def _parse_flexible_json_time(
    raw: Any,
    *,
    now: datetime,
    local_tz: tzinfo,
) -> tuple[datetime, str, bool]:
    if not isinstance(raw, str):
        raise ValueError("Timestamp must be a string")
    text = raw.strip()
    if not text:
        raise ValueError("Empty timestamp")

    if _ISO_DATE_ONLY_RE.fullmatch(text):
        d_obj = date.fromisoformat(text)
        dt_obj = datetime(d_obj.year, d_obj.month, d_obj.day, 0, 0, tzinfo=local_tz)
        return dt_obj, d_obj.isoformat(), True

    short_match = _SHORT_TIME_RE.fullmatch(text)
    if short_match is not None:
        hour = int(short_match.group(1))
        minute = int(short_match.group(2))
        second = int(short_match.group(3) or 0)
        t_obj = time(hour, minute, second)
        dt_obj = datetime.combine(now.date(), t_obj, tzinfo=local_tz)
        return dt_obj, dt_obj.isoformat(), False

    dt_parsed = datetime.fromisoformat(text)
    try:
        if dt_parsed.tzinfo is None:
            dt_local = dt_parsed.replace(tzinfo=local_tz)
        else:
            dt_local = dt_parsed.astimezone(local_tz)
    except OverflowError as exc:
        raise ValueError(f"Timestamp out of range: {text!r}") from exc
    return dt_local, dt_local.isoformat(), False


def _parse_json_event(
    item: Any,
    *,
    now: datetime,
    local_tz: tzinfo,
) -> _ParsedEvent:
    if not isinstance(item, dict):
        raise ValueError("Event entry must be a JSON object")

    raw_title = item.get("title") if item.get("title") is not None else item.get("summary")
    if not isinstance(raw_title, str):
        raise ValueError("Event missing string 'title' or 'summary'")
    title = sanitize_text(raw_title, max_len=MAX_TITLE_LEN, single_line=True)
    if not title:
        raise ValueError("Event title must be non-empty")

    raw_start = (
        item.get("start_iso")
        if item.get("start_iso") is not None
        else item.get("start")
        if item.get("start") is not None
        else item.get("time")
    )
    if raw_start is None:
        raise ValueError("Event missing 'start_iso', 'start', or 'time'")

    start_dt, _raw_start_iso, inferred_all_day = _parse_flexible_json_time(
        raw_start, now=now, local_tz=local_tz
    )
    all_day_flag = item.get("all_day")
    if all_day_flag is not None and not isinstance(all_day_flag, bool):
        raise ValueError("Event 'all_day' must be a boolean")
    all_day = all_day_flag if isinstance(all_day_flag, bool) else inferred_all_day
    start_iso = start_dt.date().isoformat() if all_day else start_dt.isoformat()

    end_dt: datetime | None = None
    end_iso: str | None = None
    raw_end = item.get("end_iso") if item.get("end_iso") is not None else item.get("end")
    if raw_end is not None:
        parsed_end_dt, _parsed_end_iso, _ = _parse_flexible_json_time(
            raw_end, now=now, local_tz=local_tz
        )
        if parsed_end_dt < start_dt:
            raise ValueError("Event end time must not be earlier than start time")
        end_dt = parsed_end_dt
        end_iso = parsed_end_dt.date().isoformat() if all_day else parsed_end_dt.isoformat()

    loc_raw = item.get("location")
    location = (
        sanitize_text(loc_raw, max_len=MAX_LOCATION_LEN, single_line=True) or None
        if isinstance(loc_raw, str)
        else None
    )

    notes_raw = item.get("notes") if item.get("notes") is not None else item.get("description")
    notes = (
        sanitize_text(notes_raw, max_len=MAX_NOTES_LEN, single_line=False) or None
        if isinstance(notes_raw, str)
        else None
    )

    cat_raw = item.get("category")
    category = (
        sanitize_text(cat_raw, max_len=MAX_CATEGORY_LEN, single_line=True) or None
        if isinstance(cat_raw, str)
        else None
    )

    explicit_status: ScheduleEventStatus | None = None
    raw_status = item.get("status")
    if isinstance(raw_status, str) and raw_status.strip().lower() in _VALID_EVENT_STATUSES:
        explicit_status = raw_status.strip().lower()  # type: ignore[assignment]

    label_raw = item.get("time_label")
    time_label = (
        sanitize_text(label_raw, max_len=16, single_line=True) or None
        if isinstance(label_raw, str)
        else ("All day" if all_day else start_dt.strftime("%H:%M"))
    )

    return _ParsedEvent(
        title=title,
        start_dt=start_dt,
        end_dt=end_dt,
        start_iso=start_iso,
        end_iso=end_iso,
        time_label=time_label,
        location=location,
        notes=notes,
        all_day=all_day,
        category=category,
        explicit_status=explicit_status,
    )


def _parse_json_focus(raw_focus: Any) -> FocusContext:
    if not isinstance(raw_focus, dict):
        raise ValueError("'focus' section must be a JSON object")

    cleaned: dict[str, Any] = dict(raw_focus)
    if "tasks" in cleaned and isinstance(cleaned["tasks"], list):
        sanitized_tasks: list[Any] = []
        for task in cleaned["tasks"]:
            if isinstance(task, str):
                text = sanitize_text(task, max_len=120, single_line=True)
                if text:
                    sanitized_tasks.append(FocusTask(text=text))
            elif isinstance(task, dict):
                t_copy = dict(task)
                if isinstance(t_copy.get("text"), str):
                    t_copy["text"] = sanitize_text(t_copy["text"], max_len=120, single_line=True)
                if isinstance(t_copy.get("meta"), str):
                    t_copy["meta"] = (
                        sanitize_text(t_copy["meta"], max_len=24, single_line=True) or None
                    )
                sanitized_tasks.append(t_copy)
            else:
                sanitized_tasks.append(task)
        cleaned["tasks"] = sanitized_tasks

    return FocusContext.model_validate(cleaned)


def parse_json_context_text(
    raw_text: str,
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> LocalFilePayload:
    """Parse local schedule/focus/commute/notes JSON text with per-section fault isolation."""
    current_now, effective_tz = _resolve_now_and_tz(now, local_tz)
    try:
        data = json.loads(raw_text, parse_constant=_reject_non_finite_json)
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        return LocalFilePayload(warnings=[_bound_warning(f"Invalid JSON context file: {exc}")])

    payload = LocalFilePayload()

    if isinstance(data, list):
        parsed_events: list[_ParsedEvent] = []
        for idx, item in enumerate(data[:MAX_PARSED_EVENTS]):
            try:
                parsed_events.append(
                    _parse_json_event(item, now=current_now, local_tz=effective_tz)
                )
            except (ValueError, OverflowError) as exc:
                payload.warnings.append(
                    _bound_warning(f"Skipped malformed JSON event at index {idx}: {exc}")
                )
        payload.schedule = _finalize_schedule(
            parsed_events,
            now=current_now,
            local_tz=effective_tz,
            source="local-json",
            warnings=payload.warnings,
        )
        return payload

    if not isinstance(data, dict):
        payload.warnings.append(_bound_warning("JSON context root must be an object or array"))
        return payload

    raw_location = data.get("location")
    if raw_location is not None:
        if isinstance(raw_location, str):
            loc_clean = sanitize_text(raw_location, max_len=120, single_line=True)
            if loc_clean:
                payload.location_override = loc_clean
        else:
            payload.warnings.append(
                _bound_warning("Ignoring non-string 'location' in JSON context")
            )

    raw_events: list[Any] | None = None
    date_iso_override: str | None = None
    if "schedule" in data and data["schedule"] is not None:
        sched_val = data["schedule"]
        if isinstance(sched_val, list):
            raw_events = sched_val
        elif isinstance(sched_val, dict):
            ev_list = sched_val.get("events", [])
            if isinstance(ev_list, list):
                raw_events = ev_list
            else:
                payload.warnings.append(
                    _bound_warning("Invalid 'schedule.events': expected a list")
                )
            if isinstance(sched_val.get("date_iso"), str):
                date_iso_override = sched_val["date_iso"].strip()
        else:
            payload.warnings.append(
                _bound_warning("Invalid 'schedule' section: expected an object or list")
            )
    elif "events" in data and data["events"] is not None:
        if isinstance(data["events"], list):
            raw_events = data["events"]
        else:
            payload.warnings.append(_bound_warning("Invalid 'events' section: expected a list"))

    if raw_events is not None:
        parsed_events = []
        for idx, item in enumerate(raw_events[:MAX_PARSED_EVENTS]):
            try:
                parsed_events.append(
                    _parse_json_event(item, now=current_now, local_tz=effective_tz)
                )
            except (ValueError, OverflowError) as exc:
                payload.warnings.append(
                    _bound_warning(f"Skipped malformed JSON event at index {idx}: {exc}")
                )
        payload.schedule = _finalize_schedule(
            parsed_events,
            now=current_now,
            local_tz=effective_tz,
            source="local-json",
            date_iso_override=date_iso_override,
            warnings=payload.warnings,
        )

    if "focus" in data and data["focus"] is not None:
        try:
            payload.focus = _parse_json_focus(data["focus"])
        except (ValidationError, ValueError) as exc:
            payload.warnings.append(_bound_warning(f"Invalid 'focus' section ignored: {exc}"))

    if "commute" in data and data["commute"] is not None:
        try:
            payload.commute = CommuteContext.model_validate(data["commute"])
        except (ValidationError, ValueError) as exc:
            payload.warnings.append(_bound_warning(f"Invalid 'commute' section ignored: {exc}"))

    if "notes" in data and data["notes"] is not None:
        raw_notes = data["notes"]
        if isinstance(raw_notes, list):
            for idx, entry in enumerate(raw_notes):
                if len(payload.notes) >= MAX_NOTES:
                    break
                if not isinstance(entry, str):
                    payload.warnings.append(
                        _bound_warning(f"Ignored non-string note at index {idx}")
                    )
                    continue
                clean_note = sanitize_text(entry, max_len=MAX_NOTE_LEN, single_line=True)
                if clean_note:
                    payload.notes.append(clean_note)
        else:
            payload.warnings.append(
                _bound_warning("Invalid 'notes' section: expected a list of strings")
            )

    return payload


def load_local_context_file(
    path: Path | str | None,
    *,
    now: datetime | None = None,
    local_tz: tzinfo | None = None,
) -> LocalFilePayload:
    """Load a local ``.ics`` or ``.json`` context file safely without raising."""
    if path is None:
        return LocalFilePayload()

    file_path = Path(path)
    raw_text, err = _read_bounded_text(file_path)
    if err is not None or raw_text is None:
        return LocalFilePayload(
            warnings=[_bound_warning(err or f"Failed to read context file: {file_path}")]
        )

    suffix = file_path.suffix.lower()
    if suffix in (".ics", ".ical", ".ifb"):
        schedule, warnings = parse_ics_text(raw_text, now=now, local_tz=local_tz)
        return LocalFilePayload(schedule=schedule, warnings=warnings)
    if suffix == ".json":
        return parse_json_context_text(raw_text, now=now, local_tz=local_tz)

    stripped = raw_text.lstrip()
    upper_head = stripped[:200].upper()
    if upper_head.startswith("BEGIN:VCALENDAR") or "\nBEGIN:VEVENT" in raw_text.upper():
        schedule, warnings = parse_ics_text(raw_text, now=now, local_tz=local_tz)
        return LocalFilePayload(schedule=schedule, warnings=warnings)
    if stripped.startswith(("{", "[")):
        return parse_json_context_text(raw_text, now=now, local_tz=local_tz)

    return LocalFilePayload(
        warnings=[_bound_warning(f"Unsupported context file format: {file_path}")]
    )


def _parse_solar_time(iso_str: str | None, *, now: datetime) -> datetime | None:
    if not iso_str:
        return None
    try:
        parsed = datetime.fromisoformat(iso_str.strip())
        if parsed.tzinfo is None:
            localized = parsed.replace(tzinfo=now.tzinfo)
        else:
            localized = parsed.astimezone(now.tzinfo)
        if localized.date() != now.date():
            localized = localized.replace(year=now.year, month=now.month, day=now.day)
        return localized
    except (ValueError, OverflowError):
        return None


def compute_daylight_progress(
    now: datetime,
    *,
    sunrise_iso: str | None = None,
    sunset_iso: str | None = None,
) -> tuple[float, int, DayPeriod]:
    """Compute ``(daylight_progress_pct, daylight_remaining_minutes, day_period)``."""
    aware_now, _ = _resolve_now_and_tz(now)
    sunrise_dt = _parse_solar_time(sunrise_iso, now=aware_now)
    sunset_dt = _parse_solar_time(sunset_iso, now=aware_now)

    if sunrise_dt is None or sunset_dt is None or sunset_dt <= sunrise_dt:
        sunrise_dt = datetime(
            aware_now.year,
            aware_now.month,
            aware_now.day,
            DEFAULT_SUNRISE_HM[0],
            DEFAULT_SUNRISE_HM[1],
            tzinfo=aware_now.tzinfo,
        )
        sunset_dt = datetime(
            aware_now.year,
            aware_now.month,
            aware_now.day,
            DEFAULT_SUNSET_HM[0],
            DEFAULT_SUNSET_HM[1],
            tzinfo=aware_now.tzinfo,
        )

    total_sec = (sunset_dt - sunrise_dt).total_seconds()
    if aware_now <= sunrise_dt:
        pct = 0.0
        rem_min = int(round(total_sec / 60.0))
    elif aware_now >= sunset_dt:
        pct = 100.0
        rem_min = 0
    else:
        elapsed_sec = (aware_now - sunrise_dt).total_seconds()
        pct = round(max(0.0, min(100.0, 100.0 * elapsed_sec / total_sec)), 1)
        rem_min = max(0, int(round((sunset_dt - aware_now).total_seconds() / 60.0)))

    hour = aware_now.hour
    if 5 <= hour < 12:
        period: DayPeriod = "morning"
    elif 12 <= hour < 17:
        period = "afternoon"
    elif 17 <= hour < 21:
        period = "evening"
    else:
        period = "night"

    return pct, min(1440, max(0, rem_min)), period


def build_focus_context(focus: FocusContext | None = None) -> FocusContext:
    """Return a deep-copied ``FocusContext`` or a clean standby default."""
    if focus is not None:
        return focus.model_copy(deep=True)
    return FocusContext(
        active=False,
        session_name="Standby",
        mode_label="Ready",
        elapsed_minutes=0,
        target_minutes=50,
        sessions_completed=0,
        daily_session_goal=4,
    )


def _format_uptime(seconds: int) -> str:
    if seconds < 60:
        return "<1m"
    total_mins = seconds // 60
    if total_mins < 60:
        return f"{total_mins}m"
    hours, mins = divmod(total_mins, 60)
    if hours < 24:
        return f"{hours}h {mins}m"
    days, rem_hours = divmod(hours, 24)
    return f"{days}d {rem_hours}h {mins}m"


def _detect_raspberry_pi(proc_root: Path) -> bool:
    for rel in (Path("device-tree/model"), Path("cpuinfo")):
        try:
            text = (proc_root / rel).read_text(encoding="utf-8", errors="ignore")
            if "raspberry pi" in text.lower():
                return True
        except OSError:
            continue
    return False


def _read_load_1m(proc_root: Path) -> float | None:
    try:
        first_line = (proc_root / "loadavg").read_text(encoding="utf-8").splitlines()[0]
        parts = first_line.split()
        if not parts:
            return None
        val = float(parts[0])
        if not math.isfinite(val) or val < 0.0:
            return None
        return round(val, 2)
    except (OSError, UnicodeDecodeError, ValueError, OverflowError, IndexError):
        return None


def _read_memory_mb(proc_root: Path) -> tuple[float | None, float | None]:
    try:
        content = (proc_root / "meminfo").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None, None

    values_kb: dict[str, int] = {}
    for line in content.splitlines():
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        tokens = rest.strip().split()
        if not tokens:
            continue
        try:
            values_kb[key.strip()] = int(tokens[0])
        except ValueError:
            continue

    mem_total = values_kb.get("MemTotal")
    if mem_total is None or mem_total <= 0:
        return None, None

    if "MemAvailable" in values_kb:
        avail_kb = values_kb["MemAvailable"]
    elif all(k in values_kb for k in ("MemFree", "Buffers", "Cached")):
        avail_kb = values_kb["MemFree"] + values_kb["Buffers"] + values_kb["Cached"]
    elif "MemFree" in values_kb:
        avail_kb = values_kb["MemFree"]
    else:
        return None, None

    avail_kb = max(0, min(mem_total, avail_kb))
    used_kb = mem_total - avail_kb
    try:
        total_mb = round(mem_total / 1024.0, 1)
        used_mb = min(total_mb, round(used_kb / 1024.0, 1))
    except OverflowError:
        return None, None
    if not (math.isfinite(total_mb) and math.isfinite(used_mb)) or total_mb <= 0.0:
        return None, None
    return used_mb, total_mb


def _read_uptime(proc_root: Path) -> tuple[int | None, str | None]:
    try:
        tokens = (proc_root / "uptime").read_text(encoding="utf-8").split()
        if not tokens:
            return None, None
        val = float(tokens[0])
        if not math.isfinite(val) or val < 0.0 or val > _MAX_UPTIME_SECONDS:
            return None, None
        secs = int(val)
        label = _format_uptime(secs)
        if len(label) > 32:
            return None, None
        return secs, label
    except (OSError, UnicodeDecodeError, ValueError, OverflowError):
        return None, None


def _read_cpu_temp(thermal_path: Path) -> float | None:
    try:
        raw = float(thermal_path.read_text(encoding="utf-8").strip())
        if not math.isfinite(raw):
            return None
        temp_c = raw / 1000.0 if abs(raw) >= 1000.0 else raw
        if not (-40.0 <= temp_c <= 125.0):
            return None
        return round(temp_c, 1)
    except (OSError, UnicodeDecodeError, ValueError, OverflowError):
        return None


def _read_disk_used_pct(disk_path: Path | str) -> float | None:
    try:
        usage = shutil.disk_usage(disk_path)
        if usage.total <= 0:
            return None
        pct = 100.0 * usage.used / usage.total
        if not math.isfinite(pct):
            return None
        return round(max(0.0, min(100.0, pct)), 1)
    except (OSError, ValueError, OverflowError, ZeroDivisionError):
        return None


def read_system_telemetry(
    *,
    proc_root: Path = Path("/proc"),
    thermal_path: Path = Path("/sys/class/thermal/thermal_zone0/temp"),
    disk_path: Path | str = "/",
    now: datetime | None = None,
    sunrise_iso: str | None = None,
    sunset_iso: str | None = None,
) -> SystemContext:
    """Collect local clock/daylight and optional Linux/Raspberry Pi telemetry safely."""
    aware_now, _ = _resolve_now_and_tz(now)
    daylight_pct, daylight_rem, day_period = compute_daylight_progress(
        aware_now,
        sunrise_iso=sunrise_iso,
        sunset_iso=sunset_iso,
    )

    host = (
        sanitize_text(platform.node() or "localhost", max_len=64, single_line=True) or "localhost"
    )
    sys_name = (platform.system() or "linux").lower()
    arch = platform.machine() or "unknown"
    plat = sanitize_text(f"{sys_name}/{arch}", max_len=64, single_line=True) or "linux"

    uptime_seconds, uptime_label = _read_uptime(proc_root)
    memory_used_mb, memory_total_mb = _read_memory_mb(proc_root)

    return SystemContext(
        hostname=host,
        platform=plat,
        is_raspberry_pi=_detect_raspberry_pi(proc_root),
        uptime_seconds=uptime_seconds,
        uptime_label=uptime_label,
        cpu_load_1m=_read_load_1m(proc_root),
        cpu_temp_c=_read_cpu_temp(thermal_path),
        memory_used_mb=memory_used_mb,
        memory_total_mb=memory_total_mb,
        disk_used_pct=_read_disk_used_pct(disk_path),
        daylight_progress_pct=daylight_pct,
        daylight_remaining_minutes=daylight_rem,
        local_time_label=aware_now.strftime("%H:%M"),
        local_date_label=aware_now.strftime("%a, %b %d"),
        day_period=day_period,
    )


load_local_context = load_local_context_file
collect_system_context = read_system_telemetry

__all__ = [
    "DEFAULT_EVENT_DURATION_MINUTES",
    "DEFAULT_SUNRISE_HM",
    "DEFAULT_SUNSET_HM",
    "MAX_CONTEXT_FILE_BYTES",
    "MAX_NOTES",
    "MAX_PARSED_EVENTS",
    "MAX_SCHEDULE_EVENTS",
    "LocalFilePayload",
    "build_focus_context",
    "collect_system_context",
    "compute_daylight_progress",
    "load_local_context",
    "load_local_context_file",
    "parse_ics_content_line",
    "parse_ics_file",
    "parse_ics_text",
    "parse_json_context_text",
    "read_system_telemetry",
    "sanitize_text",
    "unescape_ics_text",
    "unfold_ics_lines",
]
