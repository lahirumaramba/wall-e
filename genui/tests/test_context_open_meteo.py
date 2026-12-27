"""Hermetic offline unit tests for genui.context.open_meteo (F05)."""

from __future__ import annotations

import gzip
import http.server
import json
import math
import os
import socket
import threading
import time
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from genui.context.open_meteo import (
    WMO_CODE_MAP,
    GeoLocation,
    _format_geo_display_name,
    _parse_forecast_payload,
    degrees_to_compass,
    fetch_weather,
    geocode_location,
    map_wmo_code,
    parse_coordinates,
)
from genui.schema import WEATHER_ICON_NAMES


def _build_forecast_json(*, temp: float = 18.5, is_day: int = 1, wmo: int = 2) -> dict[str, Any]:
    hourly_times = [f"2026-06-15T{h:02d}:00" for h in range(24)] + [
        f"2026-06-16T{h:02d}:00" for h in range(24)
    ]
    return {
        "latitude": 37.7749,
        "longitude": -122.4194,
        "timezone": "America/Los_Angeles",
        "current": {
            "time": "2026-06-15T14:15",
            "temperature_2m": temp,
            "relative_humidity_2m": 62,
            "apparent_temperature": temp - 0.5,
            "is_day": is_day,
            "precipitation": 0.5,
            "weather_code": wmo,
            "wind_speed_10m": 16.4,
            "wind_direction_10m": 285,
        },
        "hourly": {
            "time": hourly_times,
            "temperature_2m": [round(12.0 + (i % 24) * 0.4, 1) for i in range(48)],
            "precipitation_probability": [15 + (i % 5) * 5 for i in range(48)],
            "weather_code": [0 if (i % 24) in range(6, 20) else 0 for i in range(48)],
            "uv_index": [6.5 if (i % 24) in range(10, 16) else 0.0 for i in range(48)],
            "is_day": [1 if 6 <= (i % 24) < 20 else 0 for i in range(48)],
        },
        "daily": {
            "time": [
                "2026-06-15",
                "2026-06-16",
                "2026-06-17",
                "2026-06-18",
                "2026-06-19",
            ],
            "weather_code": [2, 0, 61, 3, 1],
            "temperature_2m_max": [22.4, 23.0, 19.5, 20.1, 21.8],
            "temperature_2m_min": [11.2, 11.8, 10.4, 10.9, 11.5],
            "sunrise": [f"2026-06-{15 + i}T05:48" for i in range(5)],
            "sunset": [f"2026-06-{15 + i}T20:32" for i in range(5)],
            "uv_index_max": [7.2, 7.8, 4.1, 5.5, 6.9],
            "precipitation_probability_max": [20, 5, 80, 15, 10],
        },
    }


@contextmanager
def _mock_open_meteo_server(
    handler_fn: Any,
) -> Iterator[tuple[str, list[tuple[str, dict[str, list[str]]]]]]:
    requests_seen: list[tuple[str, dict[str, list[str]]]] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            requests_seen.append((parsed.path, qs))
            status, headers, body = handler_fn(parsed.path, qs)
            self.send_response(status)
            for key, val in headers.items():
                self.send_header(key, val)
            self.end_headers()
            if body:
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    return

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}", requests_seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("37.77,-122.42", (37.77, -122.42)),
        (" 37.7749 , -122.4194 ", (37.7749, -122.4194)),
        ("-33.8688,151.2093", (-33.8688, 151.2093)),
        ("+51.5, 0", (51.5, 0.0)),
        ("90, -180", (90.0, -180.0)),
        ("-90, 180", (-90.0, 180.0)),
    ],
)
def test_parse_coordinates_valid(raw: str, expected: tuple[float, float]) -> None:
    assert parse_coordinates(raw) == expected


@pytest.mark.parametrize("bad", ["90.1, 0", "-91, 0", "0, 180.1", "999, 999"])
def test_parse_coordinates_out_of_range(bad: str) -> None:
    with pytest.raises(ValueError, match="Coordinates out of range"):
        parse_coordinates(bad)


@pytest.mark.parametrize("place", ["San Francisco", "London, UK", "New York, NY", "Paris 75001"])
def test_parse_coordinates_returns_none_for_places(place: str) -> None:
    assert parse_coordinates(place) is None


def test_wmo_code_map_exhaustive_0_to_99_and_day_night() -> None:
    assert len(WMO_CODE_MAP) == 100
    for code in range(100):
        icon_day, desc_day = map_wmo_code(code, is_day=True)
        icon_night, desc_night = map_wmo_code(code, is_day=False)
        assert icon_day in WEATHER_ICON_NAMES
        assert icon_night in WEATHER_ICON_NAMES
        assert desc_day
        assert desc_night

    assert map_wmo_code(0, is_day=True) == ("sun", "Clear sky")
    assert map_wmo_code(0, is_day=False) == ("moon_clear", "Clear night")
    assert map_wmo_code(1, is_day=False)[0] == "moon_clear"
    assert map_wmo_code(65, is_day=False)[0] == "heavy_rain"
    assert map_wmo_code(95, is_day=True)[0] == "thunderstorm"

    for invalid in (-1, 100, 999, None, True, False):
        assert map_wmo_code(invalid) == ("cloud", "Unknown conditions")


def test_degrees_to_compass() -> None:
    assert degrees_to_compass(0) == "N"
    assert degrees_to_compass(45) == "NE"
    assert degrees_to_compass(90) == "E"
    assert degrees_to_compass(180) == "S"
    assert degrees_to_compass(270) == "W"
    assert degrees_to_compass(359) == "N"
    assert degrees_to_compass(-45) == "NW"
    assert degrees_to_compass(None) is None
    assert degrees_to_compass(math.nan) is None
    assert degrees_to_compass(True) is None


def test_live_geocoding_and_forecast_metric_and_imperial(tmp_path: Path) -> None:
    def _handler(path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, str], bytes]:
        if path == "/v1/search":
            name = qs.get("name", [""])[0]
            if name == "Austin, TX":
                body = json.dumps({"results": []}).encode("utf-8")
            elif name == "Austin":
                body = json.dumps(
                    {
                        "results": [
                            {
                                "name": "Austin",
                                "admin1": "Minnesota",
                                "country": "United States",
                                "country_code": "US",
                                "latitude": 43.6666,
                                "longitude": -92.9746,
                                "timezone": "America/Chicago",
                            },
                            {
                                "name": "Austin",
                                "admin1": "Texas",
                                "country": "United States",
                                "country_code": "US",
                                "latitude": 30.2672,
                                "longitude": -97.7431,
                                "timezone": "America/Chicago",
                            },
                        ]
                    }
                ).encode("utf-8")
            else:
                body = json.dumps(
                    {
                        "results": [
                            {
                                "name": "San Francisco",
                                "admin1": "California",
                                "country": "United States",
                                "country_code": "US",
                                "latitude": 37.7749,
                                "longitude": -122.4194,
                                "timezone": "America/Los_Angeles",
                            }
                        ]
                    }
                ).encode("utf-8")
            return 200, {"Content-Type": "application/json"}, body

        if path == "/v1/forecast":
            return (
                200,
                {"Content-Type": "application/json"},
                json.dumps(_build_forecast_json(temp=21.2, is_day=1, wmo=2)).encode("utf-8"),
            )
        return 404, {}, b""

    with _mock_open_meteo_server(_handler) as (base_url, reqs):
        weather, warnings = fetch_weather(
            "San Francisco",
            units="metric",
            cache_dir=tmp_path,
            geocoding_url=f"{base_url}/v1/search",
            forecast_url=f"{base_url}/v1/forecast",
            now_fn=lambda: 1_700_000_000.0,
        )
        assert warnings == []
        assert weather is not None
        assert weather.location == "San Francisco, California"
        assert weather.units == "metric"
        assert weather.temperature == 21.2
        assert weather.icon == "partly_cloudy"
        assert weather.wind_direction == "W"
        assert len(weather.hourly) == 24
        # Hourly series must start at current.time hour (14:00), not midnight.
        assert weather.hourly[0].time_iso == "2026-06-15T14:00"
        assert len(weather.daily) == 5
        assert weather.sunrise_iso == "2026-06-15T05:48"
        assert weather.sunset_iso == "2026-06-15T20:32"
        assert weather.uv_index == 6.5
        assert weather.uv_index_max == 7.2
        assert weather.precip_mm == 0.5
        assert weather.stale is False

        forecast_qs = [qs for p, qs in reqs if p == "/v1/forecast"][0]
        assert forecast_qs["temperature_unit"] == ["celsius"]
        assert forecast_qs["wind_speed_unit"] == ["kmh"]
        assert forecast_qs["precipitation_unit"] == ["mm"]

        # Imperial units + direct coordinate bypasses /v1/search completely
        search_count_before = sum(1 for p, _ in reqs if p == "/v1/search")
        imp_weather, imp_warnings = fetch_weather(
            "37.7749, -122.4194",
            units="imperial",
            cache_dir=tmp_path,
            geocoding_url=f"{base_url}/v1/search",
            forecast_url=f"{base_url}/v1/forecast",
            now_fn=lambda: 1_700_000_000.0,
        )
        assert imp_warnings == []
        assert imp_weather is not None
        assert imp_weather.units == "imperial"
        assert imp_weather.temp_unit == "°F"
        assert imp_weather.speed_unit == "mph"
        # 0.5 inch converted to mm
        assert imp_weather.precip_mm == 12.7
        assert sum(1 for p, _ in reqs if p == "/v1/search") == search_count_before

        imp_qs = [qs for p, qs in reqs if p == "/v1/forecast"][-1]
        assert imp_qs["temperature_unit"] == ["fahrenheit"]
        assert imp_qs["wind_speed_unit"] == ["mph"]
        assert imp_qs["precipitation_unit"] == ["inch"]

        # Comma fallback ("Austin, TX" -> retries "Austin" and picks Texas)
        geo, geo_warnings = geocode_location(
            "Austin, TX",
            cache_dir=tmp_path,
            geocoding_url=f"{base_url}/v1/search",
            now_fn=lambda: 1_700_000_000.0,
        )
        assert geo_warnings == []
        assert geo is not None
        assert geo.admin1 == "Texas"
        assert geo.latitude == pytest.approx(30.2672)


def test_ttl_cache_bypass_stale_fallback_corrupt_cache_and_atomic_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1_700_000_000.0]
    mode = ["ok"]

    def _handler(path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, str], bytes]:
        if mode[0] == "error500":
            return 500, {}, b"internal error"
        if mode[0] == "bad_json":
            return 200, {"Content-Type": "application/json"}, b"{not valid json"
        if mode[0] == "nan_json":
            return (
                200,
                {"Content-Type": "application/json"},
                b'{"current": {"temperature_2m": NaN}}',
            )
        if mode[0] == "api_error":
            return (
                200,
                {"Content-Type": "application/json"},
                json.dumps({"error": True, "reason": "rate limited"}).encode("utf-8"),
            )
        if mode[0] == "slow":
            time.sleep(0.35)
            return 200, {}, b"{}"
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps(_build_forecast_json(temp=19.0)).encode("utf-8"),
        )

    with _mock_open_meteo_server(_handler) as (base_url, reqs):
        # 1. Initial live fetch populates cache with zero leftover .tmp files
        w1, warn1 = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            cache_ttl_seconds=600,
            forecast_url=f"{base_url}/v1/forecast",
            now_fn=lambda: clock[0],
        )
        assert w1 is not None and w1.stale is False and warn1 == []
        assert len(reqs) == 1
        assert list(tmp_path.glob("*.tmp")) == []
        cache_files = list(tmp_path.glob("weather_*.json"))
        assert len(cache_files) == 1

        # 2. Second fetch within TTL hits cache
        clock[0] += 100.0
        w2, warn2 = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            cache_ttl_seconds=600,
            forecast_url=f"{base_url}/v1/forecast",
            now_fn=lambda: clock[0],
        )
        assert w2 is not None and w2.stale is False and warn2 == []
        assert len(reqs) == 1

        # 3. bypass_cache=True forces live refresh
        w3, _ = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            cache_ttl_seconds=600,
            bypass_cache=True,
            forecast_url=f"{base_url}/v1/forecast",
            now_fn=lambda: clock[0],
        )
        assert w3 is not None and len(reqs) == 2

        # 4. Expired cache + upstream failures -> stale fallback with warning
        clock[0] += 700.0
        for failure_mode in ("error500", "bad_json", "nan_json", "api_error", "slow"):
            mode[0] = failure_mode
            stale_w, stale_warns = fetch_weather(
                "37.77,-122.42",
                cache_dir=tmp_path,
                cache_ttl_seconds=600,
                timeout=0.1,
                forecast_url=f"{base_url}/v1/forecast",
                now_fn=lambda: clock[0],
            )
            assert stale_w is not None
            assert stale_w.stale is True
            assert any("stale cached weather" in msg.lower() for msg in stale_warns)

        # 5. Corrupt cache file ignored cleanly and refetched
        mode[0] = "ok"
        cache_files[0].write_text("{corrupt", encoding="utf-8")
        w_recovered, rec_warns = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            cache_ttl_seconds=600,
            forecast_url=f"{base_url}/v1/forecast",
            now_fn=lambda: clock[0],
        )
        assert w_recovered is not None and w_recovered.stale is False
        assert any("corrupt cache" in msg.lower() for msg in rec_warns)

        # 6. Atomic write failure cleans up temp file and still returns live weather
        def _boom_replace(src: Any, dst: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", _boom_replace)
        w_os_err, os_warns = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            cache_ttl_seconds=600,
            bypass_cache=True,
            forecast_url=f"{base_url}/v1/forecast",
            now_fn=lambda: clock[0],
        )
        assert w_os_err is not None
        assert any("failed to write cache" in msg.lower() for msg in os_warns)
        assert list(tmp_path.glob("*.tmp")) == []


def test_cache_ttl_zero_writes_no_files(tmp_path: Path) -> None:
    def _handler(path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, str], bytes]:
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps(_build_forecast_json()).encode(),
        )

    with _mock_open_meteo_server(_handler) as (base_url, _):
        w, warnings = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            cache_ttl_seconds=0,
            forecast_url=f"{base_url}/v1/forecast",
        )
        assert w is not None and warnings == []
        assert list(tmp_path.glob("*.json")) == []


def test_offline_mode_enforces_zero_sockets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # First seed cache via loopback before blocking sockets
    def _handler(path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, str], bytes]:
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps(_build_forecast_json()).encode(),
        )

    with _mock_open_meteo_server(_handler) as (base_url, _):
        w_seed, _ = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            forecast_url=f"{base_url}/v1/forecast",
            now_fn=lambda: 1000.0,
        )
        assert w_seed is not None

    def _no_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Network socket touched while offline=True!")

    monkeypatch.setattr(socket, "socket", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)

    # Empty cache -> (None, [warning])
    w_miss, warn_miss = fetch_weather("40.71,-74.01", cache_dir=tmp_path, offline=True)
    assert w_miss is None
    assert any("offline mode" in msg.lower() for msg in warn_miss)

    # Fresh cache hit -> stale=False
    w_fresh, warn_fresh = fetch_weather(
        "37.77,-122.42",
        cache_dir=tmp_path,
        cache_ttl_seconds=300,
        offline=True,
        now_fn=lambda: 1100.0,
    )
    assert w_fresh is not None and w_fresh.stale is False and warn_fresh == []

    # Stale cache hit -> stale=True + warning
    w_stale, warn_stale = fetch_weather(
        "37.77,-122.42",
        cache_dir=tmp_path,
        cache_ttl_seconds=300,
        offline=True,
        now_fn=lambda: 2000.0,
    )
    assert w_stale is not None and w_stale.stale is True
    assert any("stale cached weather" in msg.lower() for msg in warn_stale)


def test_security_hardening_redirects_schemes_oversize_and_gzip_bomb(tmp_path: Path) -> None:
    # 1. Invalid non-HTTP base URL rejected before network
    w_bad, warn_bad = fetch_weather(
        "37.77,-122.42",
        cache_dir=tmp_path,
        forecast_url="file:///etc/passwd",
    )
    assert w_bad is None
    assert any("only http:// and https://" in msg.lower() for msg in warn_bad)

    # 2. Redirect to file://, oversized body, and gzip bomb all rejected cleanly
    def _handler(path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, str], bytes]:
        if path == "/redirect_file":
            return 302, {"Location": "file:///etc/passwd"}, b""
        if path == "/redirect_ftp":
            return 302, {"Location": "ftp://example.org/data.json"}, b""
        if path == "/huge":
            return 200, {"Content-Type": "application/json"}, b" " * 4096
        if path == "/gzip_bomb":
            compressed = gzip.compress(b"A" * 50_000)
            return 200, {"Content-Type": "application/json", "Content-Encoding": "gzip"}, compressed
        return 404, {}, b""

    with _mock_open_meteo_server(_handler) as (base_url, _):
        for redir_path in ("/redirect_file", "/redirect_ftp"):
            w_redir, warn_redir = fetch_weather(
                "37.77,-122.42",
                cache_dir=tmp_path,
                forecast_url=f"{base_url}{redir_path}",
            )
            assert w_redir is None
            assert any("http:// and https://" in msg.lower() for msg in warn_redir)

        w_huge, warn_huge = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            forecast_url=f"{base_url}/huge",
            max_bytes=512,
        )
        assert w_huge is None
        assert any("exceeded 512 bytes" in msg.lower() for msg in warn_huge)

        w_bomb, warn_bomb = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            forecast_url=f"{base_url}/gzip_bomb",
            max_bytes=1024,
        )
        assert w_bomb is None
        assert any("exceeded 1024 bytes" in msg.lower() for msg in warn_bomb)


def test_weather_url_validation_and_redirect_warnings_redact_secrets(tmp_path: Path) -> None:
    bad_urls = [
        "ftp://alice:SECRET_PASS_1@example.org/v1/forecast?api_key=SECRET_TOK_1",
        "https://alice:SECRET_PASS_2@example.org:99999/v1/forecast?api_key=SECRET_TOK_2",
        "https://alice:SECRET_PASS_3@example.org/my forecast?api_key=SECRET_TOK_3",
        "https://alice:SECRET_PASS_4@example.org/v1/forecast\x00?api_key=SECRET_TOK_4",
    ]
    for bad_url in bad_urls:
        w, warns = fetch_weather("37.77,-122.42", cache_dir=tmp_path, forecast_url=bad_url)
        assert w is None
        assert warns
        joined = "\n".join(warns)
        assert "SECRET_PASS_" not in joined
        assert "SECRET_TOK_" not in joined
        assert "alice" not in joined
        assert all(len(msg) <= 220 for msg in warns)

    def _handler(path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, str], bytes]:
        if path == "/redirect_secret":
            return (
                302,
                {"Location": "file://bob:REDIR_SECRET_PW@host/etc/passwd?token=REDIR_SECRET_TOK"},
                b"",
            )
        return 404, {}, b""

    with _mock_open_meteo_server(_handler) as (base_url, _):
        w_redir, warn_redir = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            forecast_url=f"{base_url}/redirect_secret",
        )
        assert w_redir is None
        assert warn_redir
        joined_redir = "\n".join(warn_redir)
        assert "REDIR_SECRET_PW" not in joined_redir
        assert "REDIR_SECRET_TOK" not in joined_redir
        assert "bob" not in joined_redir
        assert all(len(msg) <= 220 for msg in warn_redir)


def test_slow_loris_trickle_and_two_phase_delay_honor_wall_clock_deadline(tmp_path: Path) -> None:
    stop_event = threading.Event()

    class _SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/trickle":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "100")
                self.end_headers()
                for _ in range(25):
                    if stop_event.is_set():
                        return
                    try:
                        self.wfile.write(b" ")
                        self.wfile.flush()
                    except OSError:
                        return
                    stop_event.wait(0.15)
                return
            if parsed.path == "/two_phase":
                stop_event.wait(0.25)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "2")
                self.end_headers()
                stop_event.wait(0.35)
                try:
                    self.wfile.write(b"{}")
                    self.wfile.flush()
                except OSError:
                    return
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        base_url = f"http://{host}:{port}"

        t0 = time.monotonic()
        w_trickle, warn_trickle = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            forecast_url=f"{base_url}/trickle",
            timeout=0.45,
        )
        elapsed_trickle = time.monotonic() - t0
        assert w_trickle is None
        assert elapsed_trickle < 1.2
        assert warn_trickle and all(len(msg) <= 220 for msg in warn_trickle)

        t1 = time.monotonic()
        w_phase, warn_phase = fetch_weather(
            "37.77,-122.42",
            cache_dir=tmp_path,
            forecast_url=f"{base_url}/two_phase",
            timeout=0.45,
        )
        elapsed_phase = time.monotonic() - t1
        assert w_phase is None
        assert elapsed_phase < 0.9
        assert warn_phase and all(len(msg) <= 220 for msg in warn_phase)
    finally:
        stop_event.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_out_of_range_wmo_codes_do_not_clamp_to_severe() -> None:
    geo = GeoLocation(name="Test", latitude=37.7, longitude=-122.4)
    payload = {
        "timezone": "UTC",
        "current": {
            "time": "2026-06-01T12:00",
            "temperature_2m": 20.0,
            "weather_code": 100,
        },
        "hourly": {
            "time": ["2026-06-01T12:00", "2026-06-01T13:00"],
            "temperature_2m": [20.0, 21.0],
            "weather_code": [-1, 250],
        },
        "daily": {
            "time": ["2026-06-01"],
            "temperature_2m_max": [24.0],
            "temperature_2m_min": [14.0],
            "weather_code": [999],
        },
    }
    weather = _parse_forecast_payload(
        payload,
        geo=geo,
        units="metric",
        fetched_at_epoch=1_700_000_000.0,
    )
    assert weather.wmo_code == 0
    assert weather.icon == "cloud"
    assert weather.condition == "Unknown conditions"
    assert weather.is_severe is False

    assert len(weather.hourly) == 2
    for pt in weather.hourly:
        assert pt.wmo_code == 0
        assert pt.icon == "cloud"
        assert pt.condition == "Unknown conditions"

    assert len(weather.daily) == 1
    assert weather.daily[0].wmo_code == 0
    assert weather.daily[0].icon == "cloud"
    assert weather.daily[0].condition == "Unknown conditions"

    # Genuine code 99 remains severe thunderstorm
    severe_payload = {
        "timezone": "UTC",
        "current": {"time": "2026-06-01T12:00", "temperature_2m": 20.0, "weather_code": 99},
    }
    severe = _parse_forecast_payload(
        severe_payload, geo=geo, units="metric", fetched_at_epoch=1_700_000_000.0
    )
    assert severe.wmo_code == 99
    assert severe.icon == "thunderstorm"
    assert severe.is_severe is True


def test_geolocation_rejects_boolean_coordinates_and_formats_none_name(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        GeoLocation(name="X", latitude=True, longitude=0.0)
    with pytest.raises(ValidationError):
        GeoLocation(name="X", latitude=0.0, longitude=False)

    assert _format_geo_display_name({"name": None}) == "Unknown"
    assert _format_geo_display_name({"name": None, "admin1": "California"}) == "Unknown"
    assert _format_geo_display_name({"name": "   "}) == "Unknown"
    assert _format_geo_display_name({"name": "Paris", "admin1": None}) == "Paris"


def test_anomalous_hourly_and_daily_timestamps_isolated_with_bounded_warnings() -> None:
    geo = GeoLocation(name="Test", latitude=37.7, longitude=-122.4)
    warnings: list[str] = []
    payload = {
        "timezone": "A" * 100,
        "current": {
            "time": "2026-06-01T12:00",
            "temperature_2m": 20.0,
            "weather_code": 0,
        },
        "hourly": {
            "time": ["2026-06-01T12:00:00." + "0" * 35, "2026-06-01T13:00"],
            "temperature_2m": [19.0, 20.5],
            "weather_code": [0, 1],
        },
        "daily": {
            "time": ["20260601", "2026-06-02"],
            "temperature_2m_max": [25.0, 26.0],
            "temperature_2m_min": [15.0, 16.0],
            "weather_code": [0, 2],
        },
    }
    weather = _parse_forecast_payload(
        payload,
        geo=geo,
        units="metric",
        fetched_at_epoch=1_700_000_000.0,
        warnings=warnings,
    )
    assert len(weather.timezone) <= 64
    assert [pt.time_iso for pt in weather.hourly] == ["2026-06-01T13:00"]
    assert [day.date_iso for day in weather.daily] == ["2026-06-02"]
    assert len(warnings) == 2
    assert all(len(msg) <= 220 for msg in warnings)
