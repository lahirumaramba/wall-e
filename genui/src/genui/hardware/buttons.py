"""Inky Impression A/B/C/D buttons via gpiod v2 (Pi only; degrades to a no-op)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta

ButtonHandler = Callable[[str], None]


class ButtonController:
    """Watch the four Inky buttons and call ``handler('a'|'b'|'c'|'d')`` on press.

    Presses that arrive while the handler is still running are discarded so a
    slow e-ink refresh never queues a burst of stale actions.
    """

    def __init__(self, pins: dict[str, int], handler: ButtonHandler) -> None:
        self.pins = pins
        self.handler = handler
        self.available = False
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        try:
            import gpiod  # type: ignore[import-not-found]
            import gpiodevice  # type: ignore[import-not-found]
            from gpiod.line import Bias, Direction, Edge  # type: ignore[import-not-found]
        except Exception as exc:
            self.error = f"gpiod unavailable: {exc}"
            return False
        try:
            chip = gpiodevice.find_chip_by_platform()
            offsets = {chip.line_offset_from_id(pin): label for label, pin in self.pins.items()}
            settings = gpiod.LineSettings(
                direction=Direction.INPUT,
                bias=Bias.PULL_UP,
                edge_detection=Edge.FALLING,
                debounce_period=timedelta(milliseconds=20),
            )
            request = chip.request_lines(consumer="wall-e-genui", config={tuple(offsets): settings})
        except Exception as exc:
            self.error = f"button setup failed: {exc}"
            return False

        def _loop() -> None:
            try:
                while not self._stop.is_set():
                    if not request.wait_edge_events(timedelta(milliseconds=250)):
                        continue
                    events = request.read_edge_events()
                    labels = [offsets[e.line_offset] for e in events if e.line_offset in offsets]
                    if labels:
                        try:
                            self.handler(labels[0])
                        except Exception as exc:
                            import sys

                            print(f"[genui-buttons] handler error: {exc}", file=sys.stderr)
                        finally:
                            while request.wait_edge_events(timedelta(0)):
                                request.read_edge_events()
            finally:
                request.release()

        self._thread = threading.Thread(target=_loop, name="genui-buttons", daemon=True)
        self._thread.start()
        self.available = True
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
