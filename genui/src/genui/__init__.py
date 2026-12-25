"""Wall-E Project 2: Declarative Generative UI (Agentic UI) for Spectra 6 E-Ink."""

from __future__ import annotations

from genui.config import (
    DEFAULT_DISPLAY_PROFILE,
    DISPLAY_PROFILES,
    DisplayProfile,
    GenUIConfig,
    Mode,
    get_display_profile,
    load_dotenv_file,
)
from genui.schema import (
    ColorToken,
    IconName,
    SchemaValidationError,
    SurfaceDocument,
    ThemeSpec,
    ValidationIssue,
    ValidationReport,
    WeatherIconName,
    export_catalog_markdown,
    export_wire_json_schema,
    validate_document,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "DEFAULT_DISPLAY_PROFILE",
    "DISPLAY_PROFILES",
    "DisplayProfile",
    "GenUIConfig",
    "Mode",
    "get_display_profile",
    "load_dotenv_file",
    "ColorToken",
    "IconName",
    "SchemaValidationError",
    "SurfaceDocument",
    "ThemeSpec",
    "ValidationIssue",
    "ValidationReport",
    "WeatherIconName",
    "export_catalog_markdown",
    "export_wire_json_schema",
    "validate_document",
]
