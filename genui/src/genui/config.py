"""Configuration, mode definitions, and display profile registry for genui."""

from __future__ import annotations

import math
import os
import re
import unicodedata
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_EXPORT_PREFIX_RE = re.compile(r"^export[ \t]+")
_INLINE_COMMENT_RE = re.compile(r"\s+#.*$")
_TRUTHY_STRINGS = frozenset({"1", "true", "yes", "on"})
_FALSY_STRINGS = frozenset({"0", "false", "no", "off"})


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid numeric inputs")
    return value


def _require_finite_float(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("Value must be a finite number")
    return value


_StrictInt = Annotated[int, BeforeValidator(_reject_bool)]


class Mode(StrEnum):
    """Supported agentic e-ink display modes."""

    WEATHER = "weather"
    MORNING_BRIEF = "morning_brief"
    FOCUS_HUD = "focus_hud"
    PAPERZINE = "paperzine"
    COMMUTE_GLANCE = "commute_glance"
    AUTO = "auto"
    PROMPT = "prompt"

    @classmethod
    def from_str(cls, value: str) -> Mode:
        """Parse a mode name case-insensitively, accepting hyphenated CLI aliases."""
        normalized = value.strip().lower().replace("-", "_")
        try:
            return cls(normalized)
        except ValueError as exc:
            valid = ", ".join(m.value for m in cls)
            raise ValueError(f"Unknown mode {value!r}; expected one of: {valid}") from exc


class DisplayProfile(BaseModel):
    """Physical display geometry and color-palette metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    name: str = Field(min_length=1)
    width: _StrictInt = Field(gt=0)
    height: _StrictInt = Field(gt=0)
    ppi: _StrictInt = Field(gt=0)
    colors: _StrictInt = Field(default=6, ge=2, le=256)
    scale: Annotated[
        float,
        Field(gt=0.0),
        BeforeValidator(_reject_bool),
        AfterValidator(_require_finite_float),
    ]

    @field_validator("name", mode="before")
    @classmethod
    def _strip_non_empty_name(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("DisplayProfile name must be a non-empty string")
            return stripped
        return value

    @property
    def resolution(self) -> tuple[int, int]:
        """Return ``(width, height)`` in pixels."""
        return (self.width, self.height)


DEFAULT_DISPLAY_PROFILE: str = "inky-7.3"

DISPLAY_PROFILES: dict[str, DisplayProfile] = {
    "inky-7.3": DisplayProfile(
        name="inky-7.3", width=800, height=480, ppi=127, colors=6, scale=1.0
    ),
    "inky-5.7": DisplayProfile(
        name="inky-5.7", width=600, height=448, ppi=131, colors=6, scale=0.82
    ),
    "inky-4.0": DisplayProfile(
        name="inky-4.0", width=600, height=400, ppi=180, colors=6, scale=0.78
    ),
    "inky-13.3": DisplayProfile(
        name="inky-13.3", width=1600, height=1200, ppi=150, colors=6, scale=1.85
    ),
}


def get_display_profile(
    name: str,
    hw_resolution: tuple[int, int] | None = None,
) -> DisplayProfile:
    """Resolve a display profile by canonical name or ``"auto"`` with optional HW resolution."""
    key = name.strip().lower()
    if key in DISPLAY_PROFILES:
        return DISPLAY_PROFILES[key]

    if key == "auto":
        if hw_resolution is None:
            return DISPLAY_PROFILES[DEFAULT_DISPLAY_PROFILE]
        if (
            not isinstance(hw_resolution, tuple)
            or len(hw_resolution) != 2
            or isinstance(hw_resolution[0], bool)
            or isinstance(hw_resolution[1], bool)
            or not isinstance(hw_resolution[0], int)
            or not isinstance(hw_resolution[1], int)
            or hw_resolution[0] <= 0
            or hw_resolution[1] <= 0
        ):
            raise ValueError(
                f"Invalid hardware resolution {hw_resolution!r}: "
                "width and height must be positive integers"
            )
        w, h = hw_resolution
        for profile in DISPLAY_PROFILES.values():
            if profile.resolution == (w, h):
                return profile
        scale = round(max(0.75, min(2.0, min(w / 800.0, h / 480.0))), 2)
        return DisplayProfile(
            name=f"custom-{w}x{h}",
            width=w,
            height=h,
            ppi=127,
            colors=6,
            scale=scale,
        )

    valid = ", ".join([*DISPLAY_PROFILES.keys(), "auto"])
    raise ValueError(f"Unknown display profile {name!r}. Valid profiles: {valid}")


def _parse_double_quoted_value(value: str) -> str | None:
    """Parse a double-quoted ``.env`` value with optional trailing ``#`` comment."""
    out: list[str] = []
    i = 1
    n = len(value)
    escapes = {'"': '"', "\\": "\\", "n": "\n", "t": "\t"}
    while i < n:
        ch = value[i]
        if ch == "\\":
            if i + 1 < n and value[i + 1] in escapes:
                out.append(escapes[value[i + 1]])
                i += 2
                continue
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            trailing = value[i + 1 :].lstrip(" \t")
            if not trailing or trailing.startswith("#"):
                return "".join(out)
            return None
        out.append(ch)
        i += 1
    return None


def _parse_single_quoted_value(value: str) -> str | None:
    """Parse a single-quoted ``.env`` value verbatim with optional trailing ``#`` comment."""
    close_idx = value.find("'", 1)
    if close_idx == -1:
        return None
    trailing = value[close_idx + 1 :].lstrip(" \t")
    if not trailing or trailing.startswith("#"):
        return value[1:close_idx]
    return None


def _parse_dotenv_value(raw_val: str) -> str:
    val = raw_val.strip()
    if not val:
        return ""
    if val[0] == '"':
        parsed = _parse_double_quoted_value(val)
        if parsed is not None:
            return parsed
    elif val[0] == "'":
        parsed = _parse_single_quoted_value(val)
        if parsed is not None:
            return parsed
    return _INLINE_COMMENT_RE.sub("", raw_val).strip()


def load_dotenv_file(path: Path | str) -> dict[str, str]:
    """Parse a ``.env`` file into a dictionary without mutating ``os.environ``."""
    env_path = Path(path)
    if not env_path.is_file():
        return {}

    values: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if _EXPORT_PREFIX_RE.match(line):
            line = _EXPORT_PREFIX_RE.sub("", line, count=1).lstrip(" \t")
        key, sep, raw_val = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        if not key or not _ENV_KEY_RE.match(key):
            continue
        values[key] = _parse_dotenv_value(raw_val)
    return values


def load_default_dotenv() -> dict[str, str]:
    """Load ``.env`` from CWD and overlay ``genui/.env`` when invoked from the repo root."""
    merged = load_dotenv_file(Path(".env"))
    nested = Path("genui") / ".env"
    if nested.is_file():
        merged.update(load_dotenv_file(nested))
    return merged


def _parse_int(var_name: str, raw: str) -> int:
    text = raw.strip()
    try:
        return int(text, 10)
    except ValueError as exc:
        raise ValueError(f"Invalid integer for {var_name}: {raw!r}") from exc


def _parse_bool(var_name: str, raw: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUTHY_STRINGS:
        return True
    if normalized in _FALSY_STRINGS:
        return False
    raise ValueError(f"Invalid boolean for {var_name}: {raw!r}")


def _validate_feed_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned or any(
        ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in cleaned
    ):
        raise ValueError(
            f"Invalid feed URL {cleaned!r}: whitespace and control characters are not allowed"
        )
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid feed URL {cleaned!r}: {exc}") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(
            f"Invalid feed URL {cleaned!r}: only http:// and https:// URLs with a host are allowed"
        )
    return cleaned


class GenUIConfig(BaseModel):
    """Runtime configuration for Wall-E Project 2 (``genui``).

    API secrets (``GEMINI_API_KEY``, ``GEMINI_RAW_API_KEY``) are intentionally
    excluded from this model so serialized config or logs cannot leak secrets.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    model_id: str = Field(default="gemini-helium", min_length=1)
    thinking_level: Literal["minimal", "low", "medium", "high"] = "low"
    location: str = Field(default="San Francisco", min_length=1)
    units: Literal["metric", "imperial"] = "metric"
    display_profile: str = Field(default=DEFAULT_DISPLAY_PROFILE)
    rotation: Annotated[Literal[0, 180], BeforeValidator(_reject_bool)] = 0
    out_dir: Path = Field(default=Path("genui_out"))
    cache_dir: Path = Field(default=Path(".cache/genui"))
    cache_ttl_seconds: _StrictInt = Field(default=900, ge=0, le=86400)
    feeds: list[str] = Field(default_factory=list)
    context_file: Path | None = None
    btn_a: _StrictInt = Field(default=5, ge=0, le=27)
    btn_b: _StrictInt = Field(default=6, ge=0, le=27)
    btn_c: _StrictInt = Field(default=16, ge=0, le=27)
    btn_d: _StrictInt = Field(default=24, ge=0, le=27)
    sounds: bool = False
    min_refresh_seconds: _StrictInt = Field(default=60, ge=60, le=86400)
    partial_refresh: bool = True
    full_refresh_every: _StrictInt = Field(default=10, ge=1, le=100)
    mic_hw: str = Field(default="plughw:CARD=Device,DEV=0", min_length=1)
    speaker_hw: str = Field(default="plughw:CARD=sndrpigooglevoi,DEV=0", min_length=1)

    @field_validator("model_id", "location", "mic_hw", "speaker_hw", mode="before")
    @classmethod
    def _strip_non_empty_str(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("Value must be a non-empty string")
            return stripped
        return value

    @field_validator("units", "thinking_level", mode="before")
    @classmethod
    def _normalize_units(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("display_profile", mode="before")
    @classmethod
    def _validate_display_profile(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("display_profile must be a string")
        normalized = value.strip().lower()
        if normalized not in DISPLAY_PROFILES and normalized != "auto":
            valid = ", ".join([*DISPLAY_PROFILES.keys(), "auto"])
            raise ValueError(f"Unknown display profile {value!r}. Valid profiles: {valid}")
        return normalized

    @field_validator("out_dir", "cache_dir", mode="before")
    @classmethod
    def _normalize_required_path(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("Directory path must not be empty")
            return Path(stripped).expanduser()
        if isinstance(value, Path):
            if not str(value).strip():
                raise ValueError("Directory path must not be empty")
            return value.expanduser()
        return value

    @field_validator("context_file", mode="before")
    @classmethod
    def _normalize_optional_path(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            return Path(stripped).expanduser()
        if isinstance(value, Path):
            return value.expanduser()
        return value

    @field_validator("feeds", mode="before")
    @classmethod
    def _normalize_feeds(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            raw_items = value.split(",")
        elif isinstance(value, (list, tuple)):
            raw_items = list(value)
        else:
            raise ValueError("feeds must be a list of URLs or a comma-separated string")

        cleaned: list[str] = []
        for item in raw_items:
            if not isinstance(item, str):
                raise ValueError("Each feed URL must be a string")
            trimmed = item.strip()
            if not trimmed:
                continue
            cleaned.append(_validate_feed_url(trimmed))
        return cleaned

    @field_validator("sounds", "partial_refresh", mode="before")
    @classmethod
    def _normalize_bool_flags(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return _parse_bool("boolean setting", value)
        raise ValueError(f"Invalid boolean value: {value!r}")

    @model_validator(mode="after")
    def _validate_distinct_buttons(self) -> GenUIConfig:
        pins = (self.btn_a, self.btn_b, self.btn_c, self.btn_d)
        if len(set(pins)) != 4:
            raise ValueError("Button GPIO pins (btn_a, btn_b, btn_c, btn_d) must be distinct")
        return self

    def resolve_display_profile(
        self, hw_resolution: tuple[int, int] | None = None
    ) -> DisplayProfile:
        """Resolve the configured ``display_profile`` into a concrete ``DisplayProfile``."""
        return get_display_profile(self.display_profile, hw_resolution=hw_resolution)

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        dotenv_path: Path | str | None = None,
        load_dotenv: bool | None = None,
    ) -> GenUIConfig:
        """Build a ``GenUIConfig`` from environment variables and optional ``.env`` file.

        Explicit ``env`` (or ``os.environ`` when ``env is None``) always takes
        precedence over values loaded from ``dotenv_path``. Never mutates ``os.environ``.
        """
        should_load = (
            (dotenv_path is not None) or (env is None) if load_dotenv is None else bool(load_dotenv)
        )
        if not should_load:
            file_env: dict[str, str] = {}
        elif dotenv_path is not None:
            file_env = load_dotenv_file(dotenv_path)
        else:
            file_env = load_default_dotenv()
        source: Mapping[str, str] = os.environ if env is None else env
        merged: dict[str, str] = {**file_env, **dict(source)}

        kwargs: dict[str, Any] = {}

        def _get_non_empty(var_name: str) -> str | None:
            raw = merged.get(var_name)
            if raw is None or not raw.strip():
                return None
            return raw

        str_fields = (
            ("GENUI_MODEL_ID", "model_id"),
            ("GENUI_THINKING_LEVEL", "thinking_level"),
            ("GENUI_LOCATION", "location"),
            ("GENUI_UNITS", "units"),
            ("GENUI_DISPLAY_PROFILE", "display_profile"),
            ("GENUI_OUT_DIR", "out_dir"),
            ("GENUI_CACHE_DIR", "cache_dir"),
            ("GENUI_MIC_HW", "mic_hw"),
            ("GENUI_SPEAKER_HW", "speaker_hw"),
        )
        for var_name, field_name in str_fields:
            val = _get_non_empty(var_name)
            if val is not None:
                kwargs[field_name] = val

        int_fields = (
            ("GENUI_ROTATION", "rotation"),
            ("GENUI_CACHE_TTL_SECONDS", "cache_ttl_seconds"),
            ("GENUI_BTN_A", "btn_a"),
            ("GENUI_BTN_B", "btn_b"),
            ("GENUI_BTN_C", "btn_c"),
            ("GENUI_BTN_D", "btn_d"),
            ("GENUI_MIN_REFRESH_SECONDS", "min_refresh_seconds"),
            ("GENUI_FULL_REFRESH_EVERY", "full_refresh_every"),
        )
        for var_name, field_name in int_fields:
            val = _get_non_empty(var_name)
            if val is not None:
                kwargs[field_name] = _parse_int(var_name, val)

        sounds_val = _get_non_empty("GENUI_SOUNDS")
        if sounds_val is not None:
            kwargs["sounds"] = _parse_bool("GENUI_SOUNDS", sounds_val)

        partial_val = _get_non_empty("GENUI_PARTIAL_REFRESH")
        if partial_val is not None:
            kwargs["partial_refresh"] = _parse_bool("GENUI_PARTIAL_REFRESH", partial_val)

        feeds_val = _get_non_empty("GENUI_FEEDS")
        if feeds_val is not None:
            kwargs["feeds"] = feeds_val

        ctx_val = _get_non_empty("GENUI_CONTEXT_FILE")
        if ctx_val is not None:
            kwargs["context_file"] = ctx_val

        return cls(**kwargs)
