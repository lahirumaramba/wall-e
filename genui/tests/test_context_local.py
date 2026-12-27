"""Hermetic unit tests for genui.context.local_context (F06)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from genui.context.local_context import (
    MAX_CONTEXT_FILE_BYTES,
    _finalize_schedule,
    _ParsedEvent,
    build_focus_context,
    compute_daylight_progress,
    load_local_context_file,
    parse_ics_content_line,
    parse_ics_file,
    parse_ics_text,
    parse_json_context_text,
    read_system_telemetry,
    sanitize_text,
    unescape_ics_text,
    unfold_ics_lines,
)
from genui.context.models import FocusContext


def test_ics_unfolding_line_endings_and_leading_continuation() -> None:
    raw = (
        "\ufeffBEGIN:VCALENDAR\r\nSUMMARY:Hello \r\n World\r\tAgain\n"
        "DTSTART;\n TZID=UTC:20260415T090000\nEND:VCALENDAR\r"
    )
    lines = unfold_ics_lines(raw)
    assert lines == [
        "BEGIN:VCALENDAR",
        "SUMMARY:Hello WorldAgain",
        "DTSTART;TZID=UTC:20260415T090000",
        "END:VCALENDAR",
    ]
    # Malformed leading continuation line must not crash
    assert unfold_ics_lines("  orphan line\nBEGIN:VCALENDAR") == [
        "orphan line",
        "BEGIN:VCALENDAR",
    ]


def test_ics_content_line_quote_aware_and_single_pass_unescape() -> None:
    parsed = parse_ics_content_line('DTSTART;TZID="America/New_York";X-TAG="a:b;c":20260415T090000')
    assert parsed == (
        "DTSTART",
        {"TZID": "America/New_York", "X-TAG": "a:b;c"},
        "20260415T090000",
    )
    assert parse_ics_content_line("NO_COLON_LINE") is None

    # Critical single-pass check: \\n becomes literal \n, NOT a newline!
    assert unescape_ics_text(r"A\,B\;C\nD\NE\\F\\nG\\") == "A,B;C\nD\nE\\F\\nG\\"


def test_ics_vevent_variants_valarm_cancelled_and_statuses() -> None:
    tz = ZoneInfo("America/Los_Angeles")
    now = datetime(2026, 4, 15, 10, 15, tzinfo=tz)

    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        # Past UTC event (08:00 PDT = 15:00Z -> 08:30 PDT)
        "BEGIN:VEVENT\r\n"
        "DTSTART:20260415T150000Z\r\n"
        "DTEND:20260415T153000Z\r\n"
        "SUMMARY:Early Sync\\, Team\r\n"
        "LOCATION:Room\\; 1\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "SUMMARY:ALARM SHOULD NOT OVERWRITE\r\n"
        "DESCRIPTION:BEEP\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        # Ongoing event with DURATION (10:00..11:30 PDT using Windows TZID)
        "BEGIN:VEVENT\r\n"
        'DTSTART;TZID="Pacific Standard Time":20260415T100000\r\n'
        "DURATION:PT1H30M\r\n"
        "SUMMARY:Deep Work Session\r\n"
        "DESCRIPTION:Line 1\\nLine 2\r\n"
        "END:VEVENT\r\n"
        # Next upcoming event with leading-slash TZID (13:00 EDT = 10:00? Use 15:00 EDT = 12:00 PDT)
        "BEGIN:VEVENT\r\n"
        "DTSTART;TZID=/America/New_York:20260415T150000\r\n"
        "DTEND;TZID=/America/New_York:20260415T160000\r\n"
        "SUMMARY:East Coast Review\r\n"
        "END:VEVENT\r\n"
        # Future floating local event (14:00 PDT)
        "BEGIN:VEVENT\r\n"
        "DTSTART:20260415T140000\r\n"
        "SUMMARY:Floating Afternoon Check\r\n"
        "END:VEVENT\r\n"
        # All-day event today
        "BEGIN:VEVENT\r\n"
        "DTSTART;VALUE=DATE:20260415\r\n"
        "SUMMARY:Hardware Demo Day\r\n"
        "END:VEVENT\r\n"
        # Cancelled event -> skipped
        "BEGIN:VEVENT\r\n"
        "DTSTART:20260415T110000\r\n"
        "SUMMARY:Cancelled Sync\r\n"
        "STATUS:CANCELLED\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )

    schedule, warnings = parse_ics_text(ics, now=now, local_tz=tz)
    assert warnings == []
    assert schedule.source == "local-ics"
    assert schedule.date_iso == "2026-04-15"

    titles = [ev.title for ev in schedule.events]
    assert "Cancelled Sync" not in titles
    assert "ALARM SHOULD NOT OVERWRITE" not in titles
    assert len(schedule.events) == 5

    by_title = {ev.title: ev for ev in schedule.events}
    assert by_title["Hardware Demo Day"].all_day is True
    assert by_title["Hardware Demo Day"].status == "now"
    assert by_title["Hardware Demo Day"].display_time == "All day"

    assert by_title["Early Sync, Team"].status == "past"
    assert by_title["Early Sync, Team"].location == "Room; 1"
    assert by_title["Early Sync, Team"].display_time == "08:00"

    assert by_title["Deep Work Session"].status == "now"
    assert by_title["Deep Work Session"].notes == "Line 1\nLine 2"

    assert by_title["East Coast Review"].status == "next"
    assert by_title["East Coast Review"].display_time == "12:00"
    assert schedule.next_event_title == "East Coast Review"
    assert schedule.next_event_in_minutes == 105

    assert by_title["Floating Afternoon Check"].status == "future"
    assert schedule.busy_hours_today > 0.0


def test_ics_malformed_resilience_and_unknown_tzid(tmp_path: Path) -> None:
    tz = ZoneInfo("UTC")
    now = datetime(2026, 4, 15, 9, 0, tzinfo=tz)
    ics = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\n"
        "DTSTART;TZID=Mars/Olympus:20260415T100000\n"
        "DTEND:20260415T090000Z\n"
        "SUMMARY:Valid With Warnings\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "DTSTART:20260230T090000Z\n"
        "SUMMARY:Impossible Feb 30\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "SUMMARY:Missing DTSTART\n"
        "END:VEVENT\n"
        "END:VTODO\n"
        "BEGIN:VEVENT\n"
        "DTSTART:20260415T110000Z\n"
        "SUMMARY:Unclosed Tail\n"
    )
    schedule, warnings = parse_ics_text(ics, now=now, local_tz=tz)
    assert len(schedule.events) == 1
    assert schedule.events[0].title == "Valid With Warnings"
    assert schedule.events[0].end_iso is None
    joined = "\n".join(warnings).lower()
    assert "unknown tzid" in joined
    assert "earlier than dtstart" in joined
    assert "missing dtstart" in joined
    assert "mismatched end:vtodo" in joined
    assert "unclosed vevent" in joined

    # File error cases: missing, directory, non-UTF-8, oversized
    sched_missing, w_miss = parse_ics_file(tmp_path / "missing.ics")
    assert sched_missing is None and any("not found" in w.lower() for w in w_miss)

    sched_dir, w_dir = parse_ics_file(tmp_path)
    assert sched_dir is None and any("not a regular file" in w.lower() for w in w_dir)

    bad_bin = tmp_path / "bad.ics"
    bad_bin.write_bytes(b"\xff\xfe\x00\x01")
    sched_bin, w_bin = parse_ics_file(bad_bin)
    assert sched_bin is None and any("not valid utf-8" in w.lower() for w in w_bin)

    huge = tmp_path / "huge.ics"
    huge.write_bytes(b"A" * (MAX_CONTEXT_FILE_BYTES + 10))
    sched_huge, w_huge = parse_ics_file(huge)
    assert sched_huge is None and any("byte limit" in w.lower() for w in w_huge)


def test_json_context_loader_shapes_fault_isolation_and_sniffing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tz = ZoneInfo("UTC")
    now = datetime(2026, 4, 15, 9, 0, tzinfo=tz)

    # 1. List-only JSON with shorthand HH:MM and bad event isolation
    list_payload = parse_json_context_text(
        json.dumps(
            [
                {"title": "Morning Standup", "time": "09:30", "end": "10:00"},
                {"summary": "All Day Summit", "start": "2026-04-15"},
                {"title": "Missing start"},
            ]
        ),
        now=now,
        local_tz=tz,
    )
    assert list_payload.schedule is not None
    assert len(list_payload.schedule.events) == 2
    assert len(list_payload.warnings) == 1

    # 2. Rich object with valid schedule + notes + broken focus (isolated!)
    rich_payload = parse_json_context_text(
        json.dumps(
            {
                "location": "Zurich, CH",
                "events": [{"title": "Demo", "start": "11:00"}],
                "focus": {"elapsed_minutes": True},
                "commute": {
                    "origin": "A",
                    "destination": "B",
                    "total_duration_minutes": 25,
                },
                "notes": ["Check battery", 123],
            }
        ),
        now=now,
        local_tz=tz,
    )
    assert rich_payload.location_override == "Zurich, CH"
    assert rich_payload.schedule is not None and len(rich_payload.schedule.events) == 1
    assert rich_payload.focus is None
    assert rich_payload.commute is not None and rich_payload.commute.total_duration_minutes == 25
    assert rich_payload.notes == ["Check battery"]
    assert any("focus" in w.lower() for w in rich_payload.warnings)
    assert any("non-string note" in w.lower() for w in rich_payload.warnings)

    # 3. Non-finite JSON constants, invalid root, deep recursion
    nan_payload = parse_json_context_text('{"notes": [NaN]}', now=now, local_tz=tz)
    assert any("non-finite" in w.lower() for w in nan_payload.warnings)

    scalar_payload = parse_json_context_text("42", now=now, local_tz=tz)
    assert any("object or array" in w.lower() for w in scalar_payload.warnings)

    def _raise_recursion(*args: object, **kwargs: object) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(json, "loads", _raise_recursion)
    deep_payload = parse_json_context_text("[]", now=now, local_tz=tz)
    assert any("invalid json" in w.lower() for w in deep_payload.warnings)
    monkeypatch.undo()

    # 4. Extension sniffing on .txt files
    ics_txt = tmp_path / "cal.txt"
    ics_txt.write_text(
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:20260415T100000Z\nSUMMARY:Sniffed\nEND:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    sniff_ics = load_local_context_file(ics_txt, now=now, local_tz=tz)
    assert sniff_ics.schedule is not None and sniff_ics.schedule.events[0].title == "Sniffed"

    json_txt = tmp_path / "ctx.txt"
    json_txt.write_text('{"notes": ["Sniffed JSON"]}', encoding="utf-8")
    sniff_json = load_local_context_file(json_txt, now=now, local_tz=tz)
    assert sniff_json.notes == ["Sniffed JSON"]

    plain_txt = tmp_path / "plain.txt"
    plain_txt.write_text("Just random text", encoding="utf-8")
    sniff_plain = load_local_context_file(plain_txt, now=now, local_tz=tz)
    assert any("unsupported context file format" in w.lower() for w in sniff_plain.warnings)


def test_daylight_progress_periods_and_focus_context() -> None:
    tz = UTC
    sunrise = "2026-05-14T06:00:00+00:00"
    sunset = "2026-05-14T18:00:00+00:00"

    assert compute_daylight_progress(
        datetime(2026, 5, 14, 4, 30, tzinfo=tz), sunrise_iso=sunrise, sunset_iso=sunset
    ) == (0.0, 720, "night")
    assert compute_daylight_progress(
        datetime(2026, 5, 14, 6, 0, tzinfo=tz), sunrise_iso=sunrise, sunset_iso=sunset
    ) == (0.0, 720, "morning")
    assert compute_daylight_progress(
        datetime(2026, 5, 14, 12, 0, tzinfo=tz), sunrise_iso=sunrise, sunset_iso=sunset
    ) == (50.0, 360, "afternoon")
    assert compute_daylight_progress(
        datetime(2026, 5, 14, 18, 0, tzinfo=tz), sunrise_iso=sunrise, sunset_iso=sunset
    ) == (100.0, 0, "evening")
    assert compute_daylight_progress(
        datetime(2026, 5, 14, 22, 0, tzinfo=tz), sunrise_iso=sunrise, sunset_iso=sunset
    ) == (100.0, 0, "night")

    # Inverted sunset <= sunrise falls back to default 06:30..19:30 cleanly
    pct_fb, rem_fb, period_fb = compute_daylight_progress(
        datetime(2026, 5, 14, 13, 0, tzinfo=tz),
        sunrise_iso="2026-05-14T19:00",
        sunset_iso="2026-05-14T07:00",
    )
    assert pct_fb == 50.0 and rem_fb == 390 and period_fb == "afternoon"

    default_focus = build_focus_context(None)
    assert default_focus.active is False
    custom = FocusContext(active=True, session_name="Sprint", elapsed_minutes=10, target_minutes=40)
    copied = build_focus_context(custom)
    assert copied == custom
    assert copied is not custom


def test_read_system_telemetry_with_mock_proc_and_missing_paths(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "device-tree").mkdir(parents=True)
    (proc / "device-tree" / "model").write_text(
        "Raspberry Pi Zero 2 W Rev 1.0\x00", encoding="utf-8"
    )
    (proc / "loadavg").write_text("0.42 0.31 0.25 1/120 456\n", encoding="utf-8")
    (proc / "meminfo").write_text(
        "MemTotal:        524288 kB\nMemFree:         102400 kB\nMemAvailable:    314572 kB\n",
        encoding="utf-8",
    )
    (proc / "uptime").write_text("310925.44 123456.00\n", encoding="utf-8")
    thermal = tmp_path / "temp"
    thermal.write_text("48123\n", encoding="utf-8")

    sys_ctx = read_system_telemetry(
        proc_root=proc,
        thermal_path=thermal,
        disk_path=tmp_path,
        now=datetime(2026, 5, 14, 13, 0, tzinfo=UTC),
    )
    assert sys_ctx.is_raspberry_pi is True
    assert sys_ctx.cpu_load_1m == 0.42
    assert sys_ctx.cpu_temp_c == 48.1
    assert sys_ctx.memory_total_mb == 512.0
    assert sys_ctx.memory_used_mb == 204.8
    assert sys_ctx.memory_used_pct == 40.0
    assert sys_ctx.uptime_seconds == 310925
    assert sys_ctx.uptime_label == "3d 14h 22m"
    assert sys_ctx.disk_used_pct is not None and 0.0 <= sys_ctx.disk_used_pct <= 100.0
    assert sys_ctx.local_time_label == "13:00"
    assert sys_ctx.day_period == "afternoon"

    # Meminfo fallback (no MemAvailable), direct degrees temp, non-finite loadavg, zero MemTotal
    proc2 = tmp_path / "proc2"
    proc2.mkdir()
    (proc2 / "loadavg").write_text("NaN 0.1 0.1\n", encoding="utf-8")
    (proc2 / "meminfo").write_text(
        "MemTotal: 102400 kB\nMemFree: 20480 kB\nBuffers: 10240 kB\nCached: 20480 kB\n",
        encoding="utf-8",
    )
    (proc2 / "uptime").write_text("45.0 10.0\n", encoding="utf-8")
    thermal2 = tmp_path / "temp2"
    thermal2.write_text("51.5\n", encoding="utf-8")
    ctx2 = read_system_telemetry(proc_root=proc2, thermal_path=thermal2, disk_path=tmp_path)
    assert ctx2.cpu_load_1m is None
    assert ctx2.cpu_temp_c == 51.5
    assert ctx2.memory_total_mb == 100.0
    assert ctx2.memory_used_mb == 50.0
    assert ctx2.uptime_label == "<1m"

    # Out-of-range temp and MemTotal=0 (no ZeroDivisionError)
    (proc2 / "meminfo").write_text("MemTotal: 0 kB\nMemFree: 0 kB\n", encoding="utf-8")
    thermal2.write_text("999999\n", encoding="utf-8")
    ctx3 = read_system_telemetry(proc_root=proc2, thermal_path=thermal2, disk_path=tmp_path)
    assert ctx3.cpu_temp_c is None
    assert ctx3.memory_total_mb is None

    # Completely absent proc/thermal paths never raise
    missing_ctx = read_system_telemetry(
        proc_root=tmp_path / "does_not_exist",
        thermal_path=tmp_path / "no_temp",
        disk_path=tmp_path,
    )
    assert missing_ctx.cpu_load_1m is None
    assert missing_ctx.cpu_temp_c is None
    assert missing_ctx.memory_total_mb is None
    assert missing_ctx.uptime_seconds is None
    assert missing_ctx.hostname != ""


def test_sanitize_text_strips_control_chars_and_bounds_length() -> None:
    assert sanitize_text("Hello\x00\u200b  World\n!", max_len=20) == "Hello World !"
    assert sanitize_text("A very long sentence here", max_len=10) == "A very..."
    assert (
        sanitize_text("Line 1\r\n\r\n\r\nLine 2\t", max_len=50, single_line=False)
        == "Line 1\n\nLine 2"
    )


def test_json_mixed_date_and_datetime_events_and_validation_isolation() -> None:
    now = datetime(2026, 4, 15, 8, 0, tzinfo=UTC)
    payload = parse_json_context_text(
        json.dumps(
            [
                {"title": "Mix1", "start": "2026-04-15T09:00:00Z", "end": "2026-04-16"},
                {
                    "title": "Mix2",
                    "start": "2026-04-15",
                    "end": "2026-04-15T17:00:00+00:00",
                    "all_day": False,
                },
                {
                    "title": "AllDayExplicit",
                    "start": "2026-04-15T09:00:00Z",
                    "end": "2026-04-16T17:00:00Z",
                    "all_day": True,
                },
            ]
        ),
        now=now,
        local_tz=UTC,
    )
    assert payload.warnings == []
    assert payload.schedule is not None
    assert len(payload.schedule.events) == 3
    by_title = {ev.title: ev for ev in payload.schedule.events}
    assert by_title["Mix1"].all_day is False
    assert by_title["Mix1"].end_iso == "2026-04-16T00:00:00+00:00"
    assert by_title["Mix2"].all_day is False
    assert by_title["Mix2"].start_iso == "2026-04-15T00:00:00+00:00"
    assert by_title["Mix2"].end_iso == "2026-04-15T17:00:00+00:00"
    assert by_title["AllDayExplicit"].all_day is True
    assert by_title["AllDayExplicit"].start_iso == "2026-04-15"
    assert by_title["AllDayExplicit"].end_iso == "2026-04-16"

    # Defense-in-depth: an invalid ScheduleEvent in _finalize_schedule is skipped into warnings
    warns: list[str] = []
    bad_ev = _ParsedEvent(
        title="BadEvent",
        start_dt=now,
        end_dt=now,
        start_iso="2026-04-15T10:00:00+00:00",
        end_iso="2026-04-15",  # mismatched awareness
        time_label="10:00",
        location=None,
        notes=None,
        all_day=False,
        category=None,
    )
    good_ev = _ParsedEvent(
        title="GoodEvent",
        start_dt=now + timedelta(hours=1),
        end_dt=now + timedelta(hours=2),
        start_iso="2026-04-15T09:00:00+00:00",
        end_iso="2026-04-15T10:00:00+00:00",
        time_label="09:00",
        location=None,
        notes=None,
        all_day=False,
        category=None,
    )
    sched = _finalize_schedule(
        [bad_ev, good_ev], now=now, local_tz=UTC, source="local-json", warnings=warns
    )
    assert [ev.title for ev in sched.events] == ["GoodEvent"]
    assert len(warns) == 1 and len(warns[0]) <= 220


def test_ics_huge_duration_overflow_isolated_into_warning() -> None:
    now = datetime(2026, 4, 12, 8, 0, tzinfo=UTC)
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "BEGIN:VEVENT\r\n"
        "DTSTART:20260412T090000Z\r\n"
        "DURATION:P9999999999D\r\n"
        "SUMMARY:HugeTimedelta\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "DTSTART:20260412T100000Z\r\n"
        "DURATION:P5000000D\r\n"
        "SUMMARY:HugeEndDate\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    sched, warns = parse_ics_text(ics, now=now, local_tz=UTC)
    assert [ev.title for ev in sched.events] == ["HugeTimedelta", "HugeEndDate"]
    assert all(ev.end_iso is None for ev in sched.events)
    assert len(warns) == 2
    assert all(len(w) <= 220 for w in warns)


def test_extreme_boundary_dates_never_raise_overflow() -> None:
    tz_plus5 = timezone(timedelta(hours=5))
    tz_minus5 = timezone(timedelta(hours=-5))
    now_plus5 = datetime(2026, 4, 12, 8, 0, tzinfo=tz_plus5)
    now_minus5 = datetime(2026, 4, 12, 8, 0, tzinfo=tz_minus5)
    now_utc = datetime(2026, 4, 12, 8, 0, tzinfo=UTC)

    # 1. ICS astimezone overflow at year 9999 and year 0001
    s1, w1 = parse_ics_text(
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:99991231T235959Z\r\nSUMMARY:Max\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n",
        now=now_plus5,
        local_tz=tz_plus5,
    )
    assert s1.events == [] and w1 and all(len(w) <= 220 for w in w1)

    s1b, w1b = parse_ics_text(
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:00010101T000000Z\r\nSUMMARY:Min\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n",
        now=now_minus5,
        local_tz=tz_minus5,
    )
    assert s1b.events == [] and w1b and all(len(w) <= 220 for w in w1b)

    # 2. ICS default-duration + UTC sort key near 9999-12-31
    s2, _ = parse_ics_text(
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:99991231T235000Z\r\nSUMMARY:NearMax\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n",
        now=now_utc,
        local_tz=UTC,
    )
    assert len(s2.events) == 1

    # 3. JSON astimezone overflow & date_iso="9999-12-31" day_end overflow
    p3 = parse_json_context_text(
        json.dumps([{"title": "Max", "start": "9999-12-31T23:59:59+00:00"}]),
        now=now_plus5,
        local_tz=tz_plus5,
    )
    assert p3.schedule is not None and p3.schedule.events == []
    assert p3.warnings and all(len(w) <= 220 for w in p3.warnings)

    p4 = parse_json_context_text(
        json.dumps({"schedule": {"date_iso": "9999-12-31", "events": []}}),
        now=now_utc,
        local_tz=UTC,
    )
    assert p4.schedule is not None and p4.schedule.date_iso == "9999-12-31"

    # 4. compute_daylight_progress astimezone overflow
    pct, rem, period = compute_daylight_progress(
        now_plus5,
        sunrise_iso="9999-12-31T23:59:59+00:00",
        sunset_iso="2026-04-12T19:00:00+00:00",
    )
    assert 0.0 <= pct <= 100.0 and 0 <= rem <= 1440 and period == "morning"


def test_system_telemetry_corrupt_binary_and_extreme_proc_values(tmp_path: Path) -> None:
    # Case A: invalid UTF-8 across /proc files & thermal sensor
    p1 = tmp_path / "p1"
    p1.mkdir()
    (p1 / "meminfo").write_bytes(b"\xff\xfe\x80\x81")
    (p1 / "uptime").write_bytes(b"\xff\xfe\x80\x81")
    (p1 / "loadavg").write_bytes(b"\xff\xfe\x80\x81")
    t1 = p1 / "temp"
    t1.write_bytes(b"\xff\xfe\x80\x81")
    ctx1 = read_system_telemetry(proc_root=p1, thermal_path=t1, disk_path=tmp_path)
    assert ctx1.memory_total_mb is None
    assert ctx1.uptime_seconds is None and ctx1.uptime_label is None
    assert ctx1.cpu_load_1m is None and ctx1.cpu_temp_c is None

    # Case B: 400-digit MemTotal causing float OverflowError
    p2 = tmp_path / "p2"
    p2.mkdir()
    (p2 / "meminfo").write_text(
        f"MemTotal: {'9' * 400} kB\nMemAvailable: 100 kB\n", encoding="utf-8"
    )
    ctx2 = read_system_telemetry(proc_root=p2, thermal_path=p2 / "none", disk_path=tmp_path)
    assert ctx2.memory_total_mb is None and ctx2.memory_used_mb is None

    # Case C: huge finite float in /proc/uptime that would exceed 32-char uptime_label
    p3 = tmp_path / "p3"
    p3.mkdir()
    (p3 / "uptime").write_text("1e40 0.0\n", encoding="utf-8")
    ctx3 = read_system_telemetry(proc_root=p3, thermal_path=p3 / "none", disk_path=tmp_path)
    assert ctx3.uptime_seconds is None and ctx3.uptime_label is None


def test_ics_multiday_all_day_event_spanning_today_is_now() -> None:
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "BEGIN:VEVENT\r\n"
        "DTSTART;VALUE=DATE:20260414\r\n"
        "DTEND;VALUE=DATE:20260417\r\n"
        "SUMMARY:Multi-Day Conference\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    # Before start -> promoted to next
    s_before, _ = parse_ics_text(ics, now=datetime(2026, 4, 13, 10, 0, tzinfo=UTC), local_tz=UTC)
    assert s_before.events[0].status == "next"

    # Start day, middle day, and final active day -> "now"
    for day in (14, 15, 16):
        s_during, _ = parse_ics_text(
            ics, now=datetime(2026, 4, day, 10, 0, tzinfo=UTC), local_tz=UTC
        )
        assert s_during.events[0].status == "now"

    # Exclusive end date -> "past"
    s_after, _ = parse_ics_text(ics, now=datetime(2026, 4, 17, 10, 0, tzinfo=UTC), local_tz=UTC)
    assert s_after.events[0].status == "past"
