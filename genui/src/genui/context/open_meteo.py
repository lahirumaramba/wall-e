"""Live no-key Open-Meteo weather & geocoding provider with atomic disk TTL cache (F05)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from genui.context.models import (
    DailyForecast,
    FiniteFloat,
    HourlyForecast,
    UnitSystem,
    WeatherContext,
)
from genui.schema import WeatherIconName

DEFAULT_GEOCODING_URL: str = "https://geocoding-api.open-meteo.com/v1/search"
DEFAULT_FORECAST_URL: str = "https://api.open-meteo.com/v1/forecast"
DEFAULT_TIMEOUT_SECONDS: float = 8.0
MAX_RESPONSE_BYTES: int = 1_048_576
MAX_CACHE_FILE_BYTES: int = 2_097_152
MAX_REDIRECTS: int = 5
_READ_CHUNK_BYTES: int = 65_536
_MAX_WARNING_LEN: int = 220
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_USER_AGENT: str = "wall-e-genui/0.1"
_WHITESPACE_RE = re.compile(r"\s+")
_URL_IN_TEXT_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>]+")

_COORD_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*,\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*$"
)
_COMPASS_POINTS: tuple[str, ...] = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
_US_STATE_ABBREVS: dict[str, str] = {
    "al": "alabama",
    "ak": "alaska",
    "az": "arizona",
    "ar": "arkansas",
    "ca": "california",
    "co": "colorado",
    "ct": "connecticut",
    "de": "delaware",
    "fl": "florida",
    "ga": "georgia",
    "hi": "hawaii",
    "id": "idaho",
    "il": "illinois",
    "in": "indiana",
    "ia": "iowa",
    "ks": "kansas",
    "ky": "kentucky",
    "la": "louisiana",
    "me": "maine",
    "md": "maryland",
    "ma": "massachusetts",
    "mi": "michigan",
    "mn": "minnesota",
    "ms": "mississippi",
    "mo": "missouri",
    "mt": "montana",
    "ne": "nebraska",
    "nv": "nevada",
    "nh": "new hampshire",
    "nj": "new jersey",
    "nm": "new mexico",
    "ny": "new york",
    "nc": "north carolina",
    "nd": "north dakota",
    "oh": "ohio",
    "ok": "oklahoma",
    "or": "oregon",
    "pa": "pennsylvania",
    "ri": "rhode island",
    "sc": "south carolina",
    "sd": "south dakota",
    "tn": "tennessee",
    "tx": "texas",
    "ut": "utah",
    "vt": "vermont",
    "va": "virginia",
    "wa": "washington",
    "wv": "west virginia",
    "wi": "wisconsin",
    "wy": "wyoming",
    "dc": "district of columbia",
}


def _build_wmo_code_map() -> dict[int, tuple[WeatherIconName, str]]:
    mapping: dict[int, tuple[WeatherIconName, str]] = {
        0: ("sun", "Clear sky"),
        1: ("sun", "Mainly clear"),
        2: ("partly_cloudy", "Partly cloudy"),
        3: ("cloud", "Overcast"),
        4: ("fog", "Smoke / haze"),
        5: ("fog", "Haze"),
        6: ("wind", "Widespread dust"),
        7: ("wind", "Blowing dust"),
        8: ("wind", "Dust whirls"),
        9: ("wind", "Duststorm"),
        10: ("fog", "Mist"),
        11: ("fog", "Patchy shallow fog"),
        12: ("fog", "Continuous shallow fog"),
        13: ("thunderstorm", "Lightning visible"),
        14: ("rain", "Distant precipitation"),
        15: ("rain", "Distant precipitation"),
        16: ("rain", "Distant precipitation"),
        17: ("thunderstorm", "Dry thunderstorm"),
        18: ("wind", "Squalls"),
        19: ("wind", "Funnel cloud"),
        20: ("drizzle", "Recent drizzle"),
        21: ("rain", "Recent rain"),
        22: ("snow", "Recent snow"),
        23: ("snow", "Recent rain and snow"),
        24: ("rain", "Recent freezing rain"),
        25: ("rain", "Recent rain showers"),
        26: ("snow", "Recent snow showers"),
        27: ("heavy_rain", "Recent hail showers"),
        28: ("fog", "Recent fog"),
        29: ("thunderstorm", "Recent thunderstorm"),
    }
    for code in range(30, 36):
        mapping[code] = ("wind", "Duststorm / sandstorm")
    for code in range(36, 40):
        mapping[code] = ("snow", "Blowing snow")
    for code in range(40, 50):
        mapping[code] = ("fog", "Depositing rime fog" if code == 48 else "Fog")
    for code in range(50, 60):
        mapping[code] = ("drizzle", "Drizzle")
    mapping.update(
        {
            51: ("drizzle", "Light drizzle"),
            53: ("drizzle", "Moderate drizzle"),
            55: ("drizzle", "Dense drizzle"),
            56: ("drizzle", "Light freezing drizzle"),
            57: ("drizzle", "Dense freezing drizzle"),
        }
    )
    for code in range(60, 70):
        mapping[code] = ("rain", "Rain")
    mapping.update(
        {
            61: ("rain", "Slight rain"),
            63: ("rain", "Moderate rain"),
            64: ("heavy_rain", "Heavy rain"),
            65: ("heavy_rain", "Heavy rain"),
            66: ("rain", "Light freezing rain"),
            67: ("heavy_rain", "Heavy freezing rain"),
            69: ("heavy_rain", "Heavy rain"),
        }
    )
    for code in range(70, 80):
        mapping[code] = ("snow", "Snow")
    mapping.update(
        {
            71: ("snow", "Slight snow"),
            73: ("snow", "Moderate snow"),
            75: ("snow", "Heavy snow"),
            77: ("snow", "Snow grains"),
        }
    )
    mapping.update(
        {
            80: ("rain", "Slight rain showers"),
            81: ("rain", "Moderate rain showers"),
            82: ("heavy_rain", "Violent rain showers"),
            83: ("snow", "Sleet showers"),
            84: ("snow", "Sleet showers"),
            85: ("snow", "Slight snow showers"),
            86: ("snow", "Heavy snow showers"),
            87: ("heavy_rain", "Hail showers"),
            88: ("heavy_rain", "Hail showers"),
            89: ("heavy_rain", "Hail showers"),
        }
    )
    for code in range(90, 100):
        mapping[code] = ("thunderstorm", "Thunderstorm")
    mapping.update(
        {
            96: ("thunderstorm", "Thunderstorm with slight hail"),
            99: ("thunderstorm", "Thunderstorm with heavy hail"),
        }
    )
    return mapping


WMO_CODE_MAP: dict[int, tuple[WeatherIconName, str]] = _build_wmo_code_map()


class GeoLocation(BaseModel):
    """Resolved geographic coordinates and display name."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=120)
    latitude: FiniteFloat = Field(ge=-90.0, le=90.0)
    longitude: FiniteFloat = Field(ge=-180.0, le=180.0)
    timezone: str = "auto"
    country: str | None = None
    admin1: str | None = None


def _reject_non_finite_json(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant {token!r} is not allowed")


def _redact_url_for_log(url: str) -> str:
    """Format a URL for warning messages with credentials, query, and fragment stripped."""
    if not isinstance(url, str):
        return "<invalid-url>"
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        if not scheme or not host:
            return "<invalid-url>"
        if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in host):
            return "<invalid-url>"
        port = parsed.port
        host_fmt = f"[{host}]" if ":" in host else host
        port_part = f":{port}" if port is not None else ""
        clean_path = "".join(
            ch
            for ch in parsed.path
            if not ch.isspace() and unicodedata.category(ch) not in ("Cc", "Cf")
        )
        return f"{scheme}://{host_fmt}{port_part}{clean_path}"
    except ValueError:
        return "<invalid-url>"


def _redact_urls_in_text(text: str) -> str:
    """Redact credentials, query strings, and fragments from any URLs embedded in text."""

    def _repl(match: re.Match[str]) -> str:
        token = match.group(0)
        suffix = ""
        while token and token[-1] in ".,;:)":
            suffix = token[-1] + suffix
            token = token[:-1]
        if not token:
            return suffix
        return _redact_url_for_log(token) + suffix

    return _URL_IN_TEXT_RE.sub(_repl, text)


def _bound_warning(msg: str, *, max_len: int = _MAX_WARNING_LEN) -> str:
    """Redact URL secrets, strip control characters, and bound warning length."""
    redacted = _redact_urls_in_text(str(msg))
    normalized = redacted.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    filtered = "".join(
        ch for ch in normalized if ch != "\x00" and unicodedata.category(ch) not in ("Cc", "Cf")
    )
    cleaned = _WHITESPACE_RE.sub(" ", filtered).strip()
    if len(cleaned) <= max_len:
        return cleaned
    if max_len >= 4:
        return cleaned[: max_len - 3].rstrip() + "..."
    return cleaned[:max_len]


def _validate_http_url(url: str) -> str:
    """Validate an http:// or https:// URL without whitespace or control chars."""
    if not isinstance(url, str):
        raise ValueError("URL must be a string")
    cleaned = url.strip()
    redacted = _redact_url_for_log(cleaned)
    if not cleaned or any(
        ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in cleaned
    ):
        raise ValueError(
            f"Invalid URL {redacted!r}: whitespace and control characters are not allowed"
        )
    try:
        parsed = urllib.parse.urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid URL {redacted!r}: invalid URL syntax or port") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(
            f"Invalid URL {redacted!r}: only http:// and https:// URLs with a host are allowed"
        )
    return cleaned


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler restricting hops to http(s) URLs and capping redirect count."""

    max_redirections = MAX_REDIRECTS

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> Any:
        newurl = headers.get("location") or headers.get("uri")
        if newurl is not None:
            resolved = urllib.parse.urljoin(req.full_url, str(newurl))
            _validate_http_url(resolved)
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        hop_count = int(getattr(req, "_genui_redirect_count", 0)) + 1
        if hop_count > MAX_REDIRECTS:
            raise ValueError(f"Too many HTTP redirects (exceeded {MAX_REDIRECTS})")
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        validated = _validate_http_url(resolved)
        next_req = super().redirect_request(req, fp, code, msg, headers, validated)
        if next_req is not None:
            next_req._genui_redirect_count = hop_count  # type: ignore[attr-defined]
        return next_req


def build_http_opener(*, bypass_proxies: bool = False) -> urllib.request.OpenerDirector:
    """Construct a redirect-hardened urllib opener."""
    handlers: list[Any] = [_SafeRedirectHandler()]
    if bypass_proxies:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _tighten_response_socket_timeout(resp: Any, remaining_secs: float) -> None:
    """Tighten the underlying socket timeout on an HTTP response to honor a wall-clock deadline."""
    target_timeout = max(0.001, float(remaining_secs))
    obj: Any = resp
    visited: set[int] = set()
    for _ in range(6):
        if obj is None or id(obj) in visited:
            break
        visited.add(id(obj))
        settimeout = getattr(obj, "settimeout", None)
        if callable(settimeout):
            with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
                settimeout(target_timeout)
            return
        next_obj = None
        for attr in ("_sock", "raw", "fp"):
            cand = getattr(obj, attr, None)
            if cand is not None and id(cand) not in visited:
                next_obj = cand
                break
        obj = next_obj


def _fetch_url_bytes(
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    accept: str,
    opener: urllib.request.OpenerDirector | None = None,
) -> bytes:
    """Perform a hardened, byte-capped, deadline-bounded HTTP(S) GET request."""
    validated_url = _validate_http_url(url)
    if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0.0:
        raise ValueError("timeout must be a positive finite number")
    if isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    parsed = urllib.parse.urlsplit(validated_url)
    is_loopback = (parsed.hostname or "").lower() in _LOOPBACK_HOSTS
    active_opener = opener if opener is not None else build_http_opener(bypass_proxies=is_loopback)

    req = urllib.request.Request(
        validated_url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": accept,
            "Accept-Encoding": "identity",
        },
        method="GET",
    )
    deadline = time.monotonic() + float(timeout)

    with active_opener.open(req, timeout=float(timeout)) as resp:
        chunks: list[bytes] = []
        total_len = 0
        read1_fn = getattr(resp, "read1", None)
        while True:
            remaining_secs = deadline - time.monotonic()
            if remaining_secs <= 0.0:
                raise TimeoutError(f"Response read exceeded {timeout:.1f}s deadline")
            _tighten_response_socket_timeout(resp, remaining_secs)
            remaining = max_bytes - total_len
            read_size = min(_READ_CHUNK_BYTES, remaining + 1)
            chunk = read1_fn(read_size) if callable(read1_fn) else resp.read(read_size)
            if not chunk:
                break
            total_len += len(chunk)
            if total_len > max_bytes:
                raise ValueError(f"Response exceeded {max_bytes} bytes")
            if time.monotonic() > deadline:
                raise TimeoutError(f"Response read exceeded {timeout:.1f}s deadline")
            chunks.append(chunk)

        raw = b"".join(chunks)
        content_encoding = ""
        if hasattr(resp, "headers") and resp.headers is not None:
            content_encoding = str(resp.headers.get("Content-Encoding", "")).strip().lower()

    if content_encoding == "gzip":
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            out = decomp.decompress(raw, max_bytes + 1)
            if len(out) > max_bytes or decomp.unconsumed_tail:
                raise ValueError(f"Decompressed response exceeded {max_bytes} bytes")
            tail = decomp.flush()
            if len(out) + len(tail) > max_bytes:
                raise ValueError(f"Decompressed response exceeded {max_bytes} bytes")
            return out + tail
        except zlib.error as exc:
            raise ValueError(f"Corrupt gzip response: {exc}") from exc

    return raw


def _cache_path_for_key(cache_dir: Path, prefix: str, key: str) -> Path:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return Path(cache_dir) / f"{prefix}_{digest}.json"


def _read_cache_envelope(
    cache_path: Path,
    *,
    max_file_bytes: int = MAX_CACHE_FILE_BYTES,
) -> tuple[tuple[float, Any] | None, str | None]:
    """Read and validate a disk cache envelope without raising."""
    try:
        if not cache_path.exists() and not cache_path.is_symlink():
            return None, None
        if cache_path.is_symlink() or not cache_path.is_file():
            return None, _bound_warning(
                f"Ignoring unsafe non-regular cache entry {cache_path.name}"
            )
        size = cache_path.stat().st_size
        if size > max_file_bytes:
            return None, _bound_warning(f"Ignoring oversized cache file {cache_path.name}")
        raw_text = cache_path.read_text(encoding="utf-8")
        obj = json.loads(raw_text, parse_constant=_reject_non_finite_json)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
        return None, _bound_warning(f"Corrupt cache file {cache_path.name}; ignoring")

    if not isinstance(obj, dict):
        return None, _bound_warning(f"Invalid cache schema in {cache_path.name}; ignoring")
    schema_version = obj.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1 or "data" not in obj:
        return None, _bound_warning(f"Invalid cache schema in {cache_path.name}; ignoring")

    fetched_at = obj.get("fetched_at_epoch")
    if (
        isinstance(fetched_at, bool)
        or not isinstance(fetched_at, (int, float))
        or not math.isfinite(float(fetched_at))
    ):
        return None, _bound_warning(f"Invalid cache timestamp in {cache_path.name}; ignoring")

    return (float(fetched_at), obj["data"]), None


def _write_cache_atomic(
    cache_path: Path,
    data: Any,
    *,
    fetched_at_epoch: float,
    cache_ttl_seconds: int,
) -> str | None:
    """Atomically write a JSON cache envelope; return warning string on OS failure."""
    if cache_ttl_seconds <= 0:
        return None
    envelope = {
        "schema_version": 1,
        "fetched_at_epoch": float(fetched_at_epoch),
        "data": data,
    }
    tmp_path: Path | None = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=cache_path.parent,
            prefix=f".{cache_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(envelope, tmp, ensure_ascii=False, allow_nan=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, cache_path)
        tmp_path = None
        return None
    except (OSError, TypeError, ValueError) as exc:
        return _bound_warning(f"Failed to write cache {cache_path.name}: {exc}")
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def parse_coordinates(location: str) -> tuple[float, float] | None:
    """Parse ``lat,lon`` strings directly; return None for place names.

    Raises ``ValueError`` if numeric coordinates are out of geographic range.
    """
    match = _COORD_RE.match(location)
    if match is None:
        return None
    lat = float(match.group(1))
    lon = float(match.group(2))
    if not (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90.0 <= lat <= 90.0
        and -180.0 <= lon <= 180.0
    ):
        raise ValueError(
            f"Coordinates out of range in {location!r}: "
            "latitude must be [-90, 90], longitude [-180, 180]"
        )
    return (lat, lon)


def map_wmo_code(code: int | None, *, is_day: bool = True) -> tuple[WeatherIconName, str]:
    """Map WMO weather interpretation code (0..99) to ``(WeatherIconName, condition)``."""
    if code is None or isinstance(code, bool) or not isinstance(code, int) or not (0 <= code <= 99):
        return ("cloud", "Unknown conditions")
    if not is_day and code == 0:
        return ("moon_clear", "Clear night")
    if not is_day and code == 1:
        return ("moon_clear", "Mainly clear")
    return WMO_CODE_MAP[code]


def degrees_to_compass(degrees: float | None) -> str | None:
    """Convert meteorological wind bearing in degrees to an 8-point compass string."""
    if degrees is None or isinstance(degrees, bool) or not math.isfinite(degrees):
        return None
    idx = int(((degrees % 360.0) + 22.5) // 45.0) % 8
    return _COMPASS_POINTS[idx]


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _as_exact_int(value: Any) -> int | None:
    num = _as_finite_float(value)
    if num is None:
        return None
    try:
        return int(round(num))
    except OverflowError:
        return None


def _as_int_in_range(value: Any, *, lo: int, hi: int) -> int | None:
    rounded = _as_exact_int(value)
    if rounded is None:
        return None
    return max(lo, min(hi, rounded))


def _resolve_wmo(value: Any, *, is_day: bool) -> tuple[int, WeatherIconName, str]:
    """Map raw WMO weather code without clamping out-of-range codes to severe 99."""
    raw_code = _as_exact_int(value)
    icon, condition = map_wmo_code(raw_code, is_day=is_day)
    safe_code = raw_code if raw_code is not None and 0 <= raw_code <= 99 else 0
    return safe_code, icon, condition


def _as_bool_flag(value: Any, *, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return bool(int(value))
    return default


def _format_geo_display_name(entry: dict[str, Any]) -> str:
    raw_name = entry.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    raw_admin1 = entry.get("admin1")
    admin1 = raw_admin1.strip() if isinstance(raw_admin1, str) else ""
    if name and admin1 and admin1.lower() != name.lower():
        combined = f"{name}, {admin1}"
        if len(combined) <= 40:
            return combined
    return name[:40] if name else "Unknown"


def _select_geocode_result(results: list[Any], suffix_hint: str | None) -> dict[str, Any] | None:
    valid_entries = [r for r in results if isinstance(r, dict)]
    if not valid_entries:
        return None
    if suffix_hint:
        hint_lower = suffix_hint.strip().lower()
        expanded = _US_STATE_ABBREVS.get(hint_lower, hint_lower)
        for entry in valid_entries:
            candidates = (
                str(entry.get("admin1", "")).strip().lower(),
                str(entry.get("country", "")).strip().lower(),
                str(entry.get("country_code", "")).strip().lower(),
            )
            if hint_lower in candidates or expanded in candidates:
                return entry
    return valid_entries[0]


def _query_geocoding_api(
    query_name: str,
    *,
    geocoding_url: str,
    timeout: float,
    max_bytes: int,
    opener: urllib.request.OpenerDirector | None,
) -> list[Any]:
    base_url = _validate_http_url(geocoding_url)
    qs = urllib.parse.urlencode(
        {"name": query_name, "count": 5, "language": "en", "format": "json"}
    )
    sep = "&" if "?" in base_url else "?"
    raw = _fetch_url_bytes(
        f"{base_url}{sep}{qs}",
        timeout=timeout,
        max_bytes=max_bytes,
        accept="application/json",
        opener=opener,
    )
    payload = json.loads(raw.decode("utf-8"), parse_constant=_reject_non_finite_json)
    if not isinstance(payload, dict):
        raise ValueError("Geocoding response must be a JSON object")
    if payload.get("error"):
        reason = str(payload.get("reason") or "API returned error")
        raise ValueError(f"Open-Meteo geocoding error: {reason}")
    results = payload.get("results")
    return results if isinstance(results, list) else []


def geocode_location(
    location: str,
    *,
    cache_dir: Path = Path(".cache/genui"),
    cache_ttl_seconds: int = 900,
    offline: bool = False,
    bypass_cache: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    geocoding_url: str = DEFAULT_GEOCODING_URL,
    max_bytes: int = MAX_RESPONSE_BYTES,
    opener: urllib.request.OpenerDirector | None = None,
    now_fn: Callable[[], float] = time.time,
) -> tuple[GeoLocation | None, list[str]]:
    """Resolve a place name or ``lat,lon`` coordinate pair to a ``GeoLocation``."""
    warnings: list[str] = []
    cleaned = location.strip()
    if not cleaned:
        return None, ["Empty location string"]

    try:
        coords = parse_coordinates(cleaned)
    except ValueError as exc:
        return None, [_bound_warning(str(exc))]

    if coords is not None:
        lat, lon = coords
        return (
            GeoLocation(
                name=f"{lat:.2f}, {lon:.2f}",
                latitude=lat,
                longitude=lon,
                timezone="auto",
            ),
            warnings,
        )

    cache_path = _cache_path_for_key(cache_dir, "geocode", f"geocode_v1:{cleaned.lower()}")
    envelope, read_warn = _read_cache_envelope(cache_path)
    if read_warn:
        warnings.append(_bound_warning(read_warn))

    cached_geo: GeoLocation | None = None
    is_fresh = False
    now_epoch = float(now_fn())
    if envelope is not None:
        fetched_at, data = envelope
        try:
            cached_geo = GeoLocation.model_validate(data)
            age = now_epoch - fetched_at
            is_fresh = cache_ttl_seconds > 0 and 0.0 <= age < float(cache_ttl_seconds)
        except Exception:
            warnings.append(_bound_warning(f"Corrupt geocoding cache {cache_path.name}; ignoring"))

    if offline:
        if cached_geo is not None and is_fresh:
            return cached_geo, warnings
        if cached_geo is not None:
            warnings.append(
                _bound_warning(f"Offline mode: using stale cached geocoding for {cleaned!r}")
            )
            return cached_geo, warnings
        warnings.append(_bound_warning(f"Offline mode: no cached geocoding for {cleaned!r}"))
        return None, warnings

    if not bypass_cache and cached_geo is not None and is_fresh:
        return cached_geo, warnings

    try:
        results = _query_geocoding_api(
            cleaned,
            geocoding_url=geocoding_url,
            timeout=timeout,
            max_bytes=max_bytes,
            opener=opener,
        )
        suffix_hint: str | None = None
        if not results and "," in cleaned:
            city_part, suffix_part = cleaned.split(",", 1)
            city_part = city_part.strip()
            suffix_hint = suffix_part.strip() or None
            if city_part:
                results = _query_geocoding_api(
                    city_part,
                    geocoding_url=geocoding_url,
                    timeout=timeout,
                    max_bytes=max_bytes,
                    opener=opener,
                )

        best = _select_geocode_result(results, suffix_hint)
        if best is None:
            raise ValueError(f"No geocoding results found for {cleaned!r}")

        lat_val = _as_finite_float(best.get("latitude"))
        lon_val = _as_finite_float(best.get("longitude"))
        if lat_val is None or lon_val is None:
            raise ValueError("Geocoding result missing numeric coordinates")

        tz_raw = best.get("timezone")
        tz_val = tz_raw.strip()[:64] if isinstance(tz_raw, str) and tz_raw.strip() else "auto"
        country_raw = best.get("country")
        country_val = (
            country_raw.strip() if isinstance(country_raw, str) and country_raw.strip() else None
        )
        admin1_raw = best.get("admin1")
        admin1_val = (
            admin1_raw.strip() if isinstance(admin1_raw, str) and admin1_raw.strip() else None
        )

        geo = GeoLocation(
            name=_format_geo_display_name(best),
            latitude=lat_val,
            longitude=lon_val,
            timezone=tz_val,
            country=country_val,
            admin1=admin1_val,
        )
        write_warn = _write_cache_atomic(
            cache_path,
            geo.model_dump(mode="json"),
            fetched_at_epoch=float(now_fn()),
            cache_ttl_seconds=cache_ttl_seconds,
        )
        if write_warn:
            warnings.append(_bound_warning(write_warn))
        return geo, warnings
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
    ) as exc:
        if cached_geo is not None:
            warnings.append(
                _bound_warning(f"Geocoding fallback to stale cache for {cleaned!r}: {exc}")
            )
            return cached_geo, warnings
        warnings.append(_bound_warning(f"Geocoding failed for {cleaned!r}: {exc}"))
        return None, warnings


def _series_val(block: dict[str, Any], key: str, idx: int) -> Any:
    arr = block.get(key)
    if isinstance(arr, list) and idx < len(arr):
        return arr[idx]
    return None


def _parse_hourly_series(
    hourly_block: Any,
    *,
    current_time_iso: str | None,
    precip_to_mm: float,
    warnings: list[str] | None = None,
) -> list[HourlyForecast]:
    if not isinstance(hourly_block, dict):
        return []
    times = hourly_block.get("time")
    if not isinstance(times, list) or not times:
        return []

    start_idx = 0
    if current_time_iso and "T" in current_time_iso:
        current_hour_prefix = current_time_iso[:13] + ":00"
        for i, t_raw in enumerate(times):
            if isinstance(t_raw, str) and t_raw >= current_hour_prefix:
                start_idx = i
                break

    points: list[HourlyForecast] = []
    for idx in range(start_idx, min(len(times), start_idx + 24)):
        t_raw = times[idx]
        if not isinstance(t_raw, str):
            continue
        temp = _as_finite_float(_series_val(hourly_block, "temperature_2m", idx))
        if temp is None:
            continue
        try:
            dt_obj = datetime.fromisoformat(t_raw)
        except ValueError:
            if warnings is not None:
                warnings.append(_bound_warning(f"Skipped invalid hourly timestamp at index {idx}"))
            continue

        is_day = _as_bool_flag(_series_val(hourly_block, "is_day", idx), default=True)
        wmo_code, icon, condition = _resolve_wmo(
            _series_val(hourly_block, "weather_code", idx),
            is_day=is_day,
        )

        precip_prob = (
            _as_int_in_range(
                _series_val(hourly_block, "precipitation_probability", idx),
                lo=0,
                hi=100,
            )
            or 0
        )
        precip_raw = _as_finite_float(_series_val(hourly_block, "precipitation", idx))
        precip_mm = round(max(0.0, precip_raw) * precip_to_mm, 2) if precip_raw is not None else 0.0
        wind_raw = _as_finite_float(_series_val(hourly_block, "wind_speed_10m", idx))
        wind_speed = round(max(0.0, wind_raw), 1) if wind_raw is not None else 0.0
        feels_like = _as_finite_float(_series_val(hourly_block, "apparent_temperature", idx))
        uv_raw = _as_finite_float(_series_val(hourly_block, "uv_index", idx))
        uv_index = round(max(0.0, uv_raw), 1) if uv_raw is not None else None

        try:
            points.append(
                HourlyForecast(
                    time_iso=t_raw,
                    hour_label=dt_obj.strftime("%Hh"),
                    temperature=round(temp, 1),
                    feels_like=round(feels_like, 1) if feels_like is not None else None,
                    precip_probability=precip_prob,
                    precip_mm=precip_mm,
                    wind_speed=wind_speed,
                    uv_index=uv_index,
                    wmo_code=wmo_code,
                    condition=condition,
                    icon=icon,
                    is_day=is_day,
                )
            )
        except (ValidationError, ValueError) as exc:
            if warnings is not None:
                warnings.append(
                    _bound_warning(f"Skipped invalid hourly forecast at index {idx}: {exc}")
                )
    return points


def _parse_daily_series(
    daily_block: Any,
    *,
    precip_to_mm: float,
    warnings: list[str] | None = None,
) -> list[DailyForecast]:
    if not isinstance(daily_block, dict):
        return []
    dates = daily_block.get("time")
    if not isinstance(dates, list) or not dates:
        return []

    days: list[DailyForecast] = []
    for idx in range(min(len(dates), 5)):
        d_raw = dates[idx]
        if not isinstance(d_raw, str):
            continue
        try:
            d_obj = date.fromisoformat(d_raw)
        except ValueError:
            if warnings is not None:
                warnings.append(_bound_warning(f"Skipped invalid daily date at index {idx}"))
            continue
        t_max = _as_finite_float(_series_val(daily_block, "temperature_2m_max", idx))
        t_min = _as_finite_float(_series_val(daily_block, "temperature_2m_min", idx))
        if t_max is None or t_min is None:
            continue
        if t_min > t_max:
            t_min, t_max = t_max, t_min

        wmo_code, icon, condition = _resolve_wmo(
            _series_val(daily_block, "weather_code", idx),
            is_day=True,
        )

        precip_prob = (
            _as_int_in_range(
                _series_val(daily_block, "precipitation_probability_max", idx),
                lo=0,
                hi=100,
            )
            or 0
        )
        precip_raw = _as_finite_float(_series_val(daily_block, "precipitation_sum", idx))
        precip_sum_mm = (
            round(max(0.0, precip_raw) * precip_to_mm, 2) if precip_raw is not None else 0.0
        )
        uv_raw = _as_finite_float(_series_val(daily_block, "uv_index_max", idx))
        uv_max = round(max(0.0, uv_raw), 1) if uv_raw is not None else None
        wind_raw = _as_finite_float(_series_val(daily_block, "wind_speed_10m_max", idx))
        wind_max = round(max(0.0, wind_raw), 1) if wind_raw is not None else None

        sunrise_raw = _series_val(daily_block, "sunrise", idx)
        sunset_raw = _series_val(daily_block, "sunset", idx)
        sunrise_iso: str | None = None
        sunset_iso: str | None = None
        if isinstance(sunrise_raw, str):
            sr_clean = sunrise_raw.strip()
            if sr_clean and len(sr_clean) <= 40:
                try:
                    datetime.fromisoformat(sr_clean)
                    sunrise_iso = sr_clean
                except ValueError:
                    sunrise_iso = None
        if isinstance(sunset_raw, str):
            ss_clean = sunset_raw.strip()
            if ss_clean and len(ss_clean) <= 40:
                try:
                    datetime.fromisoformat(ss_clean)
                    sunset_iso = ss_clean
                except ValueError:
                    sunset_iso = None

        try:
            days.append(
                DailyForecast(
                    date_iso=d_raw,
                    day_label=d_obj.strftime("%a"),
                    temp_max=round(t_max, 1),
                    temp_min=round(t_min, 1),
                    precip_probability=precip_prob,
                    precip_sum_mm=precip_sum_mm,
                    uv_index_max=uv_max,
                    wind_speed_max=wind_max,
                    sunrise_iso=sunrise_iso,
                    sunset_iso=sunset_iso,
                    wmo_code=wmo_code,
                    condition=condition,
                    icon=icon,
                )
            )
        except (ValidationError, ValueError) as exc:
            if warnings is not None:
                warnings.append(
                    _bound_warning(f"Skipped invalid daily forecast at index {idx}: {exc}")
                )
    return days


def _parse_forecast_payload(
    payload: Any,
    *,
    geo: GeoLocation,
    units: UnitSystem,
    fetched_at_epoch: float,
    warnings: list[str] | None = None,
) -> WeatherContext:
    if not isinstance(payload, dict):
        raise ValueError("Forecast response must be a JSON object")
    if payload.get("error"):
        reason = str(payload.get("reason") or "API returned error")
        raise ValueError(f"Open-Meteo forecast error: {reason}")

    current = payload.get("current")
    if not isinstance(current, dict):
        raise ValueError("Forecast response missing 'current' object")

    temp = _as_finite_float(current.get("temperature_2m"))
    if temp is None:
        raise ValueError("Forecast current block missing finite temperature_2m")

    feels_like = _as_finite_float(current.get("apparent_temperature"))
    if feels_like is None:
        feels_like = temp

    is_day = _as_bool_flag(current.get("is_day"), default=True)
    wmo_code, icon, condition = _resolve_wmo(current.get("weather_code"), is_day=is_day)

    precip_to_mm = 25.4 if units == "imperial" else 1.0
    current_time_iso = current.get("time") if isinstance(current.get("time"), str) else None

    hourly = _parse_hourly_series(
        payload.get("hourly"),
        current_time_iso=current_time_iso,
        precip_to_mm=precip_to_mm,
        warnings=warnings,
    )
    daily = _parse_daily_series(
        payload.get("daily"),
        precip_to_mm=precip_to_mm,
        warnings=warnings,
    )

    humidity_pct = _as_int_in_range(current.get("relative_humidity_2m"), lo=0, hi=100) or 0
    wind_speed_raw = _as_finite_float(current.get("wind_speed_10m"))
    wind_speed = round(max(0.0, wind_speed_raw), 1) if wind_speed_raw is not None else 0.0
    wind_dir_deg = _as_int_in_range(current.get("wind_direction_10m"), lo=0, hi=360)
    wind_dir = degrees_to_compass(wind_dir_deg)
    wind_gusts_raw = _as_finite_float(current.get("wind_gusts_10m"))
    wind_gusts = round(max(0.0, wind_gusts_raw), 1) if wind_gusts_raw is not None else None

    precip_raw = _as_finite_float(current.get("precipitation"))
    precip_mm = round(max(0.0, precip_raw) * precip_to_mm, 2) if precip_raw is not None else 0.0

    uv_current = _as_finite_float(current.get("uv_index"))
    if uv_current is not None:
        uv_index: float | None = round(max(0.0, uv_current), 1)
    elif hourly and hourly[0].uv_index is not None:
        uv_index = hourly[0].uv_index
    else:
        uv_index = None

    precip_prob = (
        hourly[0].precip_probability if hourly else (daily[0].precip_probability if daily else 0)
    )
    temp_high = daily[0].temp_max if daily else None
    temp_low = daily[0].temp_min if daily else None
    uv_index_max = daily[0].uv_index_max if daily else None
    sunrise_iso = daily[0].sunrise_iso if daily else None
    sunset_iso = daily[0].sunset_iso if daily else None

    tz_raw = payload.get("timezone")
    tz_str = str(tz_raw).strip()[:64] if isinstance(tz_raw, str) and tz_raw.strip() else "UTC"
    fetched_iso = datetime.fromtimestamp(fetched_at_epoch, tz=UTC).isoformat(timespec="seconds")

    return WeatherContext(
        location=geo.name,
        latitude=round(geo.latitude, 4),
        longitude=round(geo.longitude, 4),
        timezone=tz_str,
        units=units,
        temperature=round(temp, 1),
        feels_like=round(feels_like, 1),
        temp_high=temp_high,
        temp_low=temp_low,
        humidity_pct=humidity_pct,
        wind_speed=wind_speed,
        wind_direction_deg=wind_dir_deg,
        wind_direction=wind_dir,
        wind_gusts=wind_gusts,
        uv_index=uv_index,
        uv_index_max=uv_index_max,
        precip_probability=precip_prob,
        precip_mm=precip_mm,
        wmo_code=wmo_code,
        condition=condition,
        icon=icon,
        is_day=is_day,
        sunrise_iso=sunrise_iso,
        sunset_iso=sunset_iso,
        hourly=hourly,
        daily=daily,
        source="open-meteo",
        fetched_at_iso=fetched_iso,
        stale=False,
    )


def fetch_weather(
    location: str,
    *,
    units: Literal["metric", "imperial"] = "metric",
    cache_dir: Path = Path(".cache/genui"),
    cache_ttl_seconds: int = 900,
    offline: bool = False,
    bypass_cache: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    geocoding_url: str = DEFAULT_GEOCODING_URL,
    forecast_url: str = DEFAULT_FORECAST_URL,
    max_bytes: int = MAX_RESPONSE_BYTES,
    opener: urllib.request.OpenerDirector | None = None,
    now_fn: Callable[[], float] = time.time,
) -> tuple[WeatherContext | None, list[str]]:
    """Fetch current, 24h hourly, and 5-day daily weather from Open-Meteo with TTL cache."""
    if units not in ("metric", "imperial"):
        raise ValueError(f"Unsupported units {units!r}; expected 'metric' or 'imperial'")

    warnings: list[str] = []
    geo, geo_warnings = geocode_location(
        location,
        cache_dir=cache_dir,
        cache_ttl_seconds=cache_ttl_seconds,
        offline=offline,
        bypass_cache=bypass_cache,
        timeout=timeout,
        geocoding_url=geocoding_url,
        max_bytes=max_bytes,
        opener=opener,
        now_fn=now_fn,
    )
    warnings.extend(geo_warnings)
    if geo is None:
        return None, warnings

    cache_key = f"forecast_v1:{geo.latitude:.4f},{geo.longitude:.4f}:{units}"
    cache_path = _cache_path_for_key(cache_dir, "weather", cache_key)
    envelope, read_warn = _read_cache_envelope(cache_path)
    if read_warn:
        warnings.append(_bound_warning(read_warn))

    cached_weather: WeatherContext | None = None
    is_fresh = False
    now_epoch = float(now_fn())
    if envelope is not None:
        fetched_at, data = envelope
        try:
            cached_weather = WeatherContext.model_validate(data)
            age = now_epoch - fetched_at
            is_fresh = cache_ttl_seconds > 0 and 0.0 <= age < float(cache_ttl_seconds)
        except Exception:
            warnings.append(_bound_warning(f"Corrupt weather cache {cache_path.name}; ignoring"))

    if offline:
        if cached_weather is not None and is_fresh:
            return cached_weather.model_copy(update={"stale": False}), warnings
        if cached_weather is not None:
            warnings.append(
                _bound_warning(f"Offline mode: using stale cached weather for {geo.name}")
            )
            return cached_weather.model_copy(update={"stale": True}), warnings
        warnings.append(_bound_warning(f"Offline mode: no cached weather available for {geo.name}"))
        return None, warnings

    if not bypass_cache and cached_weather is not None and is_fresh:
        return cached_weather.model_copy(update={"stale": False}), warnings

    temp_unit_param = "celsius" if units == "metric" else "fahrenheit"
    wind_unit_param = "kmh" if units == "metric" else "mph"
    precip_unit_param = "mm" if units == "metric" else "inch"

    params = {
        "latitude": f"{geo.latitude:.4f}",
        "longitude": f"{geo.longitude:.4f}",
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,"
            "precipitation,weather_code,wind_speed_10m,wind_direction_10m"
        ),
        "hourly": "temperature_2m,precipitation_probability,weather_code,uv_index,is_day",
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,"
            "sunrise,sunset,uv_index_max,precipitation_probability_max"
        ),
        "temperature_unit": temp_unit_param,
        "wind_speed_unit": wind_unit_param,
        "precipitation_unit": precip_unit_param,
        "timezone": "auto",
        "forecast_days": "5",
    }

    try:
        base_url = _validate_http_url(forecast_url)
        sep = "&" if "?" in base_url else "?"
        url = f"{base_url}{sep}{urllib.parse.urlencode(params)}"
        raw = _fetch_url_bytes(
            url,
            timeout=timeout,
            max_bytes=max_bytes,
            accept="application/json",
            opener=opener,
        )
        payload = json.loads(raw.decode("utf-8"), parse_constant=_reject_non_finite_json)
        fetched_epoch = float(now_fn())
        weather = _parse_forecast_payload(
            payload,
            geo=geo,
            units=units,
            fetched_at_epoch=fetched_epoch,
            warnings=warnings,
        )
        write_warn = _write_cache_atomic(
            cache_path,
            weather.model_dump(mode="json"),
            fetched_at_epoch=fetched_epoch,
            cache_ttl_seconds=cache_ttl_seconds,
        )
        if write_warn:
            warnings.append(_bound_warning(write_warn))
        return weather, warnings
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
    ) as exc:
        if cached_weather is not None:
            warnings.append(
                _bound_warning(
                    f"Using stale cached weather for {geo.name} (live fetch failed: {exc})"
                )
            )
            return cached_weather.model_copy(update={"stale": True}), warnings
        warnings.append(_bound_warning(f"Open-Meteo weather fetch failed for {geo.name}: {exc}"))
        return None, warnings


__all__ = [
    "DEFAULT_FORECAST_URL",
    "DEFAULT_GEOCODING_URL",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_CACHE_FILE_BYTES",
    "MAX_REDIRECTS",
    "MAX_RESPONSE_BYTES",
    "WMO_CODE_MAP",
    "GeoLocation",
    "build_http_opener",
    "degrees_to_compass",
    "fetch_weather",
    "geocode_location",
    "map_wmo_code",
    "parse_coordinates",
]
