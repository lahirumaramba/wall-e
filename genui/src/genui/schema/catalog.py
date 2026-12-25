"""Declarative SurfaceDocument schema and 19-primitive bounded component catalog."""

from __future__ import annotations

import math
import re
from typing import Annotated, Any, Literal, Self, TypeGuard

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from genui.config import Mode

ID_PATTERN: str = r"^[a-zA-Z0-9_-]+$"
ID_REGEX: re.Pattern[str] = re.compile(r"\A[a-zA-Z0-9_-]{1,40}\Z")

MAX_COMPONENTS: int = 60
MAX_TREE_DEPTH: int = 6

COLOR_TOKENS: tuple[str, ...] = (
    "black",
    "white",
    "red",
    "yellow",
    "blue",
    "green",
    "accent",
    "muted",
)
PHYSICAL_INKS: frozenset[str] = frozenset({"black", "white", "red", "yellow", "blue", "green"})

WEATHER_ICON_NAMES: tuple[str, ...] = (
    "sun",
    "partly_cloudy",
    "cloud",
    "fog",
    "drizzle",
    "rain",
    "heavy_rain",
    "snow",
    "thunderstorm",
    "wind",
    "moon_clear",
)

UI_ICON_NAMES: tuple[str, ...] = (
    "alert",
    "check",
    "clock",
    "calendar",
    "umbrella",
    "coffee",
    "bolt",
    "compass",
    "book",
    "train",
    "bike",
    "flame",
    "spark",
    "wifi",
    "pin",
)

ICON_NAMES: tuple[str, ...] = (*UI_ICON_NAMES, *WEATHER_ICON_NAMES)

CONTAINER_TYPES: frozenset[str] = frozenset({"column", "row", "grid", "card"})
EDITORIAL_TYPES: frozenset[str] = frozenset(
    {"header", "text", "badge", "banner", "quote", "divider"}
)
DATA_VIZ_TYPES: frozenset[str] = frozenset(
    {
        "kpi_metric",
        "weather_hero",
        "sparkline",
        "bar_chart",
        "progress_bar",
        "checklist",
        "timeline",
        "key_value_list",
        "qr_code",
    }
)
COMPONENT_TYPES: frozenset[str] = CONTAINER_TYPES | EDITORIAL_TYPES | DATA_VIZ_TYPES

ColorToken = Literal["black", "white", "red", "yellow", "blue", "green", "accent", "muted"]

WeatherIconName = Literal[
    "sun",
    "partly_cloudy",
    "cloud",
    "fog",
    "drizzle",
    "rain",
    "heavy_rain",
    "snow",
    "thunderstorm",
    "wind",
    "moon_clear",
]

IconName = Literal[
    "alert",
    "check",
    "clock",
    "calendar",
    "umbrella",
    "coffee",
    "bolt",
    "compass",
    "book",
    "train",
    "bike",
    "flame",
    "spark",
    "wifi",
    "pin",
    "sun",
    "partly_cloudy",
    "cloud",
    "fog",
    "drizzle",
    "rain",
    "heavy_rain",
    "snow",
    "thunderstorm",
    "wind",
    "moon_clear",
]


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid numeric inputs")
    return value


def _require_finite(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("Value must be a finite number")
    return value


def _require_type_in_schema(schema: dict[str, Any]) -> None:
    req = list(schema.get("required", []))
    if "type" in schema.get("properties", {}) and "type" not in req:
        req.insert(0, "type")
        schema["required"] = req


ComponentId = Annotated[str, Field(min_length=1, max_length=40, pattern=ID_PATTERN)]
NonBoolInt = Annotated[int, BeforeValidator(_reject_bool)]
FiniteFloat = Annotated[float, BeforeValidator(_reject_bool), AfterValidator(_require_finite)]
PositiveFiniteFloat = Annotated[
    float, Field(gt=0), BeforeValidator(_reject_bool), AfterValidator(_require_finite)
]
NonNegFiniteFloat = Annotated[
    float, Field(ge=0), BeforeValidator(_reject_bool), AfterValidator(_require_finite)
]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ComponentBase(_StrictModel):
    """Base model for all 19 catalog components."""

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        json_schema_extra=_require_type_in_schema,
    )

    id: ComponentId


class ThemeSpec(_StrictModel):
    """Surface-wide Spectra 6 ink theme specification."""

    canvas_bg: Literal["white", "black"] = "white"
    accent: Literal["red", "yellow", "blue", "green", "black"] = "blue"
    style: Literal["editorial", "swiss_grid", "poster"] = "editorial"
    border_ink: Literal["black", "white", "blue", "red", "green"] = "black"


class BarItem(_StrictModel):
    """Single labeled bar entry inside a ``bar_chart``."""

    label: str = Field(min_length=1, max_length=8)
    value: NonNegFiniteFloat
    color: ColorToken | None = None


class CheckItem(_StrictModel):
    """Single item entry inside a ``checklist``."""

    text: str = Field(min_length=1, max_length=80)
    state: Literal["todo", "done", "active", "warn"] = "todo"
    meta: str | None = Field(default=None, max_length=20)


class TimelineEvent(_StrictModel):
    """Single chronological event inside a ``timeline``."""

    time: str = Field(min_length=1, max_length=12)
    title: str = Field(min_length=1, max_length=56)
    subtitle: str | None = Field(default=None, max_length=64)
    status: Literal["past", "now", "next", "future"] = "future"
    accent: ColorToken | None = None


class KVItem(_StrictModel):
    """Single key/value pair inside a ``key_value_list``."""

    key: str = Field(min_length=1, max_length=36)
    value: str = Field(min_length=1, max_length=80)
    value_color: ColorToken | None = None


# ---------------------------------------------------------------------------
# Layout Containers (4)
# ---------------------------------------------------------------------------


class ColumnComponent(ComponentBase):
    """Vertical stack layout container."""

    type: Literal["column"] = "column"
    children: list[ComponentId] = Field(min_length=1, max_length=12)
    gap: NonBoolInt = Field(default=8, ge=0, le=32)
    padding: NonBoolInt = Field(default=0, ge=0, le=32)
    weights: list[PositiveFiniteFloat] | None = None
    bg: ColorToken | None = None
    border: NonBoolInt = Field(default=0, ge=0, le=3)
    border_color: ColorToken | None = None

    @model_validator(mode="after")
    def _validate_weights_length(self) -> Self:
        if self.weights is not None and len(self.weights) != len(self.children):
            raise ValueError(
                f"weights length ({len(self.weights)}) must match children length "
                f"({len(self.children)})"
            )
        return self


class RowComponent(ComponentBase):
    """Horizontal split layout container."""

    type: Literal["row"] = "row"
    children: list[ComponentId] = Field(min_length=1, max_length=6)
    gap: NonBoolInt = Field(default=10, ge=0, le=32)
    padding: NonBoolInt = Field(default=0, ge=0, le=32)
    weights: list[PositiveFiniteFloat] | None = None
    bg: ColorToken | None = None
    border: NonBoolInt = Field(default=0, ge=0, le=3)
    border_color: ColorToken | None = None

    @model_validator(mode="after")
    def _validate_weights_length(self) -> Self:
        if self.weights is not None and len(self.weights) != len(self.children):
            raise ValueError(
                f"weights length ({len(self.weights)}) must match children length "
                f"({len(self.children)})"
            )
        return self


class GridComponent(ComponentBase):
    """Multi-column grid container."""

    type: Literal["grid"] = "grid"
    children: list[ComponentId] = Field(min_length=1, max_length=12)
    columns: NonBoolInt = Field(ge=1, le=4)
    gap: NonBoolInt = Field(default=8, ge=0, le=24)
    padding: NonBoolInt = Field(default=0, ge=0, le=24)
    equal_height: bool = True


class CardComponent(ComponentBase):
    """Framed editorial card container with optional header bar."""

    type: Literal["card"] = "card"
    children: list[ComponentId] = Field(min_length=1, max_length=8)
    title: str | None = Field(default=None, max_length=48)
    badge: str | None = Field(default=None, max_length=20)
    accent: ColorToken | None = None
    bg: ColorToken = "white"
    border_width: NonBoolInt = Field(default=2, ge=0, le=3)
    padding: NonBoolInt = Field(default=10, ge=4, le=20)
    header_filled: bool = False


# ---------------------------------------------------------------------------
# Editorial Components (6)
# ---------------------------------------------------------------------------


class HeaderComponent(ComponentBase):
    """Page masthead with title, optional kicker, subtitle, and right-aligned metadata."""

    type: Literal["header"] = "header"
    title: str = Field(min_length=1, max_length=60)
    subtitle: str | None = Field(default=None, max_length=80)
    kicker: str | None = Field(default=None, max_length=32)
    right_text: str | None = Field(default=None, max_length=32)
    accent: ColorToken | None = None
    show_rule: bool = True


class TextComponent(ComponentBase):
    """Wrapped editorial text block."""

    type: Literal["text"] = "text"
    content: str = Field(min_length=1, max_length=600)
    variant: Literal["display", "h1", "h2", "body", "caption", "mono"] = "body"
    color: ColorToken = "black"
    align: Literal["left", "center", "right"] = "left"
    max_lines: NonBoolInt = Field(default=4, ge=1, le=12)


class BadgeComponent(ComponentBase):
    """Compact high-contrast pill tag with optional icon."""

    type: Literal["badge"] = "badge"
    label: str = Field(min_length=1, max_length=28)
    bg: ColorToken = "accent"
    fg: ColorToken | None = None
    icon: IconName | None = None


class BannerComponent(ComponentBase):
    """Full-width alert, status, or callout banner."""

    type: Literal["banner"] = "banner"
    title: str = Field(min_length=1, max_length=80)
    detail: str | None = Field(default=None, max_length=140)
    severity: Literal["info", "success", "warn", "alert"] = "info"
    icon: IconName | None = None


class QuoteComponent(ComponentBase):
    """Editorial pull-quote with accent bar and optional attribution."""

    type: Literal["quote"] = "quote"
    text: str = Field(min_length=1, max_length=240)
    attribution: str | None = Field(default=None, max_length=60)
    accent: ColorToken = "accent"


class DividerComponent(ComponentBase):
    """Crisp horizontal or vertical ink rule."""

    type: Literal["divider"] = "divider"
    orientation: Literal["horizontal", "vertical"] = "horizontal"
    color: ColorToken = "black"
    thickness: NonBoolInt = Field(default=1, ge=1, le=4)
    dashed: bool = False


# ---------------------------------------------------------------------------
# Data / Visualization Components (9)
# ---------------------------------------------------------------------------


class KpiMetricComponent(ComponentBase):
    """Hero key performance indicator figure with optional unit, delta, and icon."""

    type: Literal["kpi_metric"] = "kpi_metric"
    label: str = Field(min_length=1, max_length=32)
    value: str = Field(min_length=1, max_length=24)
    unit: str | None = Field(default=None, max_length=12)
    delta: str | None = Field(default=None, max_length=20)
    delta_tone: Literal["positive", "negative", "neutral"] = "neutral"
    icon: IconName | None = None
    value_color: ColorToken = "black"


class WeatherHeroComponent(ComponentBase):
    """Large current-conditions weather hero with procedural weather icon."""

    type: Literal["weather_hero"] = "weather_hero"
    temp: str = Field(min_length=1, max_length=12)
    condition: str = Field(min_length=1, max_length=36)
    icon: WeatherIconName
    feels_like: str | None = Field(default=None, max_length=24)
    high_low: str | None = Field(default=None, max_length=24)
    location: str | None = Field(default=None, max_length=40)
    accent: ColorToken | None = None


class SparklineComponent(ComponentBase):
    """Compact time-series line chart with optional stipple fill and min/max callouts."""

    type: Literal["sparkline"] = "sparkline"
    label: str = Field(min_length=1, max_length=40)
    values: list[FiniteFloat] = Field(min_length=2, max_length=48)
    x_labels: list[Annotated[str, Field(max_length=24)]] | None = Field(
        default=None, min_length=2, max_length=6
    )
    unit: str | None = Field(default=None, max_length=10)
    color: ColorToken = "blue"
    show_minmax: bool = True
    fill_pattern: Literal["none", "stipple"] = "stipple"


class BarChartComponent(ComponentBase):
    """Vertical labeled bar chart for discrete comparisons."""

    type: Literal["bar_chart"] = "bar_chart"
    label: str = Field(min_length=1, max_length=40)
    bars: list[BarItem] = Field(min_length=1, max_length=12)
    unit: str | None = Field(default=None, max_length=10)
    max_value: PositiveFiniteFloat | None = None
    show_values: bool = True
    default_color: ColorToken = "blue"


class ProgressBarComponent(ComponentBase):
    """Horizontal continuous or segmented progress meter."""

    type: Literal["progress_bar"] = "progress_bar"
    label: str = Field(min_length=1, max_length=48)
    value: NonNegFiniteFloat
    max_value: PositiveFiniteFloat
    value_text: str | None = Field(default=None, max_length=24)
    color: ColorToken = "green"
    segments: NonBoolInt = Field(default=1, ge=1, le=12)


class ChecklistComponent(ComponentBase):
    """Structured task or status checklist."""

    type: Literal["checklist"] = "checklist"
    items: list[CheckItem] = Field(min_length=1, max_length=10)
    title: str | None = Field(default=None, max_length=48)
    compact: bool = False


class TimelineComponent(ComponentBase):
    """Chronological schedule or itinerary timeline."""

    type: Literal["timeline"] = "timeline"
    events: list[TimelineEvent] = Field(min_length=1, max_length=8)
    title: str | None = Field(default=None, max_length=48)


class KeyValueListComponent(ComponentBase):
    """Two-column key/value specification table."""

    type: Literal["key_value_list"] = "key_value_list"
    items: list[KVItem] = Field(min_length=1, max_length=10)
    title: str | None = Field(default=None, max_length=48)
    compact: bool = False
    striped: bool = False


class QrCodeComponent(ComponentBase):
    """Crisp integer-module QR code with optional caption label."""

    type: Literal["qr_code"] = "qr_code"
    data: str = Field(min_length=1, max_length=256)
    label: str | None = Field(default=None, max_length=48)
    fg: ColorToken = "black"
    bg: ColorToken = "white"


# ---------------------------------------------------------------------------
# Unions, Registry & SurfaceDocument Envelope
# ---------------------------------------------------------------------------

ContainerComponent = ColumnComponent | RowComponent | GridComponent | CardComponent

Component = Annotated[
    ColumnComponent
    | RowComponent
    | GridComponent
    | CardComponent
    | HeaderComponent
    | TextComponent
    | BadgeComponent
    | BannerComponent
    | QuoteComponent
    | DividerComponent
    | KpiMetricComponent
    | WeatherHeroComponent
    | SparklineComponent
    | BarChartComponent
    | ProgressBarComponent
    | ChecklistComponent
    | TimelineComponent
    | KeyValueListComponent
    | QrCodeComponent,
    Field(discriminator="type"),
]

COMPONENT_MODELS: tuple[type[ComponentBase], ...] = (
    ColumnComponent,
    RowComponent,
    GridComponent,
    CardComponent,
    HeaderComponent,
    TextComponent,
    BadgeComponent,
    BannerComponent,
    QuoteComponent,
    DividerComponent,
    KpiMetricComponent,
    WeatherHeroComponent,
    SparklineComponent,
    BarChartComponent,
    ProgressBarComponent,
    ChecklistComponent,
    TimelineComponent,
    KeyValueListComponent,
    QrCodeComponent,
)

COMPONENT_REGISTRY: dict[str, type[ComponentBase]] = {
    "column": ColumnComponent,
    "row": RowComponent,
    "grid": GridComponent,
    "card": CardComponent,
    "header": HeaderComponent,
    "text": TextComponent,
    "badge": BadgeComponent,
    "banner": BannerComponent,
    "quote": QuoteComponent,
    "divider": DividerComponent,
    "kpi_metric": KpiMetricComponent,
    "weather_hero": WeatherHeroComponent,
    "sparkline": SparklineComponent,
    "bar_chart": BarChartComponent,
    "progress_bar": ProgressBarComponent,
    "checklist": ChecklistComponent,
    "timeline": TimelineComponent,
    "key_value_list": KeyValueListComponent,
    "qr_code": QrCodeComponent,
}


def is_container(component: Component) -> TypeGuard[ContainerComponent]:
    """Return True if ``component`` is one of the 4 layout container types."""
    return component.type in CONTAINER_TYPES


class SurfaceDocument(_StrictModel):
    """Flat, non-recursive declarative UI AST for Spectra 6 e-ink rendering."""

    schema_version: Literal["1.0"] = "1.0"
    mode: Mode
    title: str = Field(min_length=1, max_length=80)
    theme: ThemeSpec = Field(default_factory=ThemeSpec)
    refresh_hint_minutes: NonBoolInt = Field(default=30, ge=1, le=1440)
    rationale: str = Field(default="", max_length=240)
    root_id: ComponentId
    components: list[Component] = Field(min_length=1, max_length=MAX_COMPONENTS)

    def component_map(self) -> dict[str, Component]:
        """Return an O(N) mapping from component ``id`` to ``Component``."""
        return {comp.id: comp for comp in self.components}

    def get_component(self, component_id: str) -> Component | None:
        """Return the component matching ``component_id``, or ``None`` if absent."""
        for comp in self.components:
            if comp.id == component_id:
                return comp
        return None

    def root_component(self) -> Component:
        """Return the root component referenced by ``root_id``, or raise ``KeyError``."""
        comp = self.get_component(self.root_id)
        if comp is None:
            raise KeyError(f"Root component '{self.root_id}' not found in SurfaceDocument")
        return comp
