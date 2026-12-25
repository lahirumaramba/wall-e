"""Display backends: on-disk simulator (always) and Pimoroni Inky (on the Pi)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from genui.renderer.painter import RenderedFrame
from genui.schema.catalog import SurfaceDocument


class DisplayPushResult(BaseModel):
    pushed: bool
    backend: str
    artifacts: dict[str, str] = Field(default_factory=dict)
    skipped_reason: str | None = None


class InkyUnavailableError(RuntimeError):
    """Raised when ``require_inky`` is set but no Inky display can be driven."""


class DisplayBackend(Protocol):
    def push(
        self, frame: RenderedFrame, doc: SurfaceDocument, out_dir: Path | None = None
    ) -> DisplayPushResult: ...


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


class FileSimulatorBackend:
    """Write the document, layout trace and PNG frames to ``out_dir``."""

    name = "file_simulator"

    def __init__(self, out_dir: Path) -> None:
        self.out_dir = out_dir

    def push(
        self, frame: RenderedFrame, doc: SurfaceDocument, out_dir: Path | None = None
    ) -> DisplayPushResult:
        out = out_dir or self.out_dir
        out.mkdir(parents=True, exist_ok=True)
        artifacts: dict[str, str] = {}

        def _json(name: str, payload: Any) -> None:
            path = out / name
            _atomic_write_bytes(
                path, (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            )
            artifacts[name.split(".")[0]] = str(path)

        def _png(name: str, image: Any) -> None:
            path = out / name
            tmp = path.with_name(f".{path.name}.tmp")
            image.save(tmp, format="PNG", optimize=False)
            tmp.replace(path)
            artifacts[name.split(".")[0]] = str(path)

        _json("ui_document.json", doc.model_dump(mode="json"))
        _json("layout_trace.json", frame.trace.model_dump(mode="json"))
        _png("frame_hw.png", frame.hw_image)
        _png("frame_preview.png", frame.preview_image)
        if frame.debug_image is not None:
            _png("frame_debug.png", frame.debug_image)
        return DisplayPushResult(pushed=True, backend=self.name, artifacts=artifacts)


_REFRESH_LOCK = threading.Lock()
_last_refresh_monotonic: float | None = None


class InkyHardwareBackend:
    """Push the 6-color ``P``-mode frame to a Pimoroni Inky Impression display."""

    name = "inky"

    def __init__(self, min_refresh_seconds: int = 60, require_inky: bool = False) -> None:
        self.min_refresh_seconds = min_refresh_seconds
        self.require_inky = require_inky
        self._display: Any = None

    def _skip(self, reason: str) -> DisplayPushResult:
        if self.require_inky:
            raise InkyUnavailableError(reason)
        return DisplayPushResult(pushed=False, backend=self.name, skipped_reason=reason)

    def detect_resolution(self) -> tuple[int, int] | None:
        display = self._get_display()
        return tuple(display.resolution) if display is not None else None  # type: ignore[return-value]

    def _get_display(self) -> Any:
        if self._display is None:
            try:
                from inky.auto import auto  # type: ignore[import-not-found]

                self._display = auto(ask_user=False)
            except Exception:
                self._display = None
        return self._display

    def push(
        self, frame: RenderedFrame, doc: SurfaceDocument, out_dir: Path | None = None
    ) -> DisplayPushResult:
        global _last_refresh_monotonic
        display = self._get_display()
        if display is None:
            return self._skip("Inky display not detected (inky library missing or not on a Pi)")
        if tuple(display.resolution) != frame.hw_image.size:
            return self._skip(
                f"frame size {frame.hw_image.size} does not match "
                f"display {tuple(display.resolution)}"
            )
        with _REFRESH_LOCK:
            now = time.monotonic()
            if (
                _last_refresh_monotonic is not None
                and now - _last_refresh_monotonic < self.min_refresh_seconds
            ):
                wait = int(self.min_refresh_seconds - (now - _last_refresh_monotonic))
                return DisplayPushResult(
                    pushed=False,
                    backend=self.name,
                    skipped_reason=f"refresh cooldown ({wait}s left)",
                )
            try:
                display.set_image(frame.hw_image)
                display.show()
            except Exception as exc:
                return self._skip(f"Inky refresh failed: {exc}")
            _last_refresh_monotonic = time.monotonic()
        return DisplayPushResult(pushed=True, backend=self.name)
