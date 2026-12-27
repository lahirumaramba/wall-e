"""Display backends: on-disk simulator (always) and Pimoroni Inky (on the Pi)."""

from __future__ import annotations

import contextlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Literal, Protocol

from PIL import Image, ImageChops
from pydantic import BaseModel, Field

from genui.renderer.painter import RenderedFrame
from genui.schema.catalog import SurfaceDocument

_SPECTRA6_COLOR_NAMES: tuple[str, ...] = ("BLACK", "WHITE", "YELLOW", "RED", "BLUE", "GREEN")


class DisplayPushResult(BaseModel):
    pushed: bool
    backend: str
    artifacts: dict[str, str] = Field(default_factory=dict)
    skipped_reason: str | None = None
    refresh_kind: Literal["full", "partial", "skipped"] | None = None
    region: tuple[int, int, int, int] | None = None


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


def _prepare_image_for_display(hw_image: Image.Image, display: Any) -> Image.Image:
    """Ensure pixel indices match the target Inky driver without introducing dithering.

    Spectra 6 drivers (``inky_e673``, ``inky_e640``, ``inky_el133uf1``) use indices
    ``0..5`` for ``BLACK, WHITE, YELLOW, RED, BLUE, GREEN``. Legacy 7-color ACeP drivers
    (``inky_uc8159``, ``inky_ac073tc1a``) skip palette conversion for ``'P'``-mode images
    and use a different index order, so we remap indices directly via a LUT.
    """
    indices = tuple(getattr(display, name, None) for name in _SPECTRA6_COLOR_NAMES)
    if not all(isinstance(idx, int) and not isinstance(idx, bool) for idx in indices):
        return hw_image
    if indices == (0, 1, 2, 3, 4, 5):
        return hw_image
    lut = list(range(256))
    for src_idx, dst_idx in enumerate(indices):
        lut[src_idx] = int(dst_idx)  # type: ignore[arg-type]
    return hw_image.point(lut)


def compute_dirty_region(prev: Image.Image, cur: Image.Image) -> tuple[int, int, int, int] | None:
    """Return ``(x, y, w, h)`` covering all changed pixels, or ``None`` if identical."""
    if prev.size != cur.size or prev.mode != cur.mode:
        return (0, 0, cur.width, cur.height)
    diff = ImageChops.difference(
        Image.frombytes("L", prev.size, prev.tobytes()),
        Image.frombytes("L", cur.size, cur.tobytes()),
    )
    bbox = diff.getbbox()
    if bbox is None:
        return None
    x0, y0, x1, y1 = bbox
    return (x0, y0, x1 - x0, y1 - y0)


_REFRESH_LOCK = threading.Lock()
_last_refresh_monotonic: float | None = None


class InkyHardwareBackend:
    """Push the 6-color ``P``-mode frame to a Pimoroni Inky Impression display.

    Uses ``set_region()``/``reset_region()`` (``inky >= 2.7.0``) for partial refreshes
    when only part of the screen changed, skips identical frames, and periodically forces
    a full refresh to keep Spectra 6 ink density crisp.
    """

    name = "inky"

    def __init__(
        self,
        min_refresh_seconds: int = 60,
        require_inky: bool = False,
        *,
        partial_refresh: bool = True,
        full_refresh_every: int = 10,
        max_partial_area_ratio: float = 0.65,
    ) -> None:
        self.min_refresh_seconds = min_refresh_seconds
        self.require_inky = require_inky
        self.partial_refresh = partial_refresh
        self.full_refresh_every = max(1, int(full_refresh_every))
        self.max_partial_area_ratio = max_partial_area_ratio
        self._display: Any = None
        self._last_frame: Image.Image | None = None
        self._partials_since_full: int = 0

    def _skip(self, reason: str) -> DisplayPushResult:
        if self.require_inky:
            raise InkyUnavailableError(reason)
        return DisplayPushResult(
            pushed=False, backend=self.name, skipped_reason=reason, refresh_kind="skipped"
        )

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
        self,
        frame: RenderedFrame,
        doc: SurfaceDocument,
        out_dir: Path | None = None,
        *,
        force_full: bool = False,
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
            dirty: tuple[int, int, int, int] | None = None
            if not force_full and self._last_frame is not None:
                dirty = compute_dirty_region(self._last_frame, frame.hw_image)
                if dirty is None:
                    return DisplayPushResult(
                        pushed=False,
                        backend=self.name,
                        skipped_reason="no visual changes",
                        refresh_kind="skipped",
                    )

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
                    refresh_kind="skipped",
                )

            prepared = _prepare_image_for_display(frame.hw_image, display)
            supports_partial = callable(getattr(display, "set_region", None)) and callable(
                getattr(display, "reset_region", None)
            )
            total_pixels = frame.hw_image.width * frame.hw_image.height
            use_partial = (
                self.partial_refresh
                and not force_full
                and supports_partial
                and self._last_frame is not None
                and dirty is not None
                and self._partials_since_full < self.full_refresh_every
                and (dirty[2] * dirty[3]) <= total_pixels * self.max_partial_area_ratio
            )
            used_region: tuple[int, int, int, int] | None = None
            try:
                display.set_image(prepared)
                if use_partial and dirty is not None:
                    try:
                        display.set_region(*dirty)
                        used_region = dirty
                    except ValueError:
                        # Region smaller than panel's minimum block size (e.g. 13.3" Spectra 6).
                        display.reset_region()
                        used_region = None
                elif supports_partial:
                    display.reset_region()
                try:
                    display.show()
                finally:
                    if supports_partial:
                        with contextlib.suppress(Exception):
                            display.reset_region()
            except Exception as exc:
                return self._skip(f"Inky refresh failed: {exc}")
            _last_refresh_monotonic = time.monotonic()
            self._last_frame = frame.hw_image.copy()
            if used_region is not None:
                self._partials_since_full += 1
            else:
                self._partials_since_full = 0
        return DisplayPushResult(
            pushed=True,
            backend=self.name,
            refresh_kind="partial" if used_region is not None else "full",
            region=used_region,
        )
