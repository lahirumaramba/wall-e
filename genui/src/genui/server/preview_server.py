"""Interactive local preview: virtual A/B/C/D buttons, frame views, AST & trace inspector."""

from __future__ import annotations

import io
import json
import signal
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from genui.config import DISPLAY_PROFILES, GenUIConfig, Mode
from genui.context import list_fixtures

AMBIENT_CYCLE: tuple[Mode, ...] = (
    Mode.WEATHER,
    Mode.MORNING_BRIEF,
    Mode.FOCUS_HUD,
    Mode.PAPERZINE,
    Mode.COMMUTE_GLANCE,
    Mode.AUTO,
)
STYLES: tuple[str, ...] = ("editorial", "swiss_grid", "poster")
MAX_BODY = 64 * 1024


class BadRequest(ValueError):
    pass


class PreviewState:
    """Holds the current render; all mutations go through one lock."""

    def __init__(
        self,
        config: GenUIConfig,
        mode: Mode,
        fixture: str | None,
        offline: bool,
        context_file: Path | None,
    ) -> None:
        self.config = config
        self.profile = config.resolve_display_profile()
        self.mode = mode
        self.fixture = fixture
        self.offline = offline
        self.context_file = context_file
        self.prompt: str | None = None
        self.style: str | None = None
        self.lock = threading.Lock()
        self.outcome: Any = None
        self.pngs: dict[str, bytes] = {}

    def render(self) -> dict[str, Any]:
        from genui import runtime

        outcome = runtime.generate(
            self.config,
            self.mode,
            self.profile,
            prompt=self.prompt,
            fixture=self.fixture,
            context_file=self.context_file,
            offline=self.offline,
            rotation=0,
            debug_boxes=True,
            style_override=self.style,
        )
        pngs = {}
        for name, img in (
            ("hw", outcome.frame.hw_image),
            ("preview", outcome.frame.preview_image),
            ("debug", outcome.frame.debug_image),
        ):
            if img is not None:
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                pngs[name] = buf.getvalue()
        self.outcome, self.pngs = outcome, pngs
        if self.style is None:
            self.style = outcome.document.theme.style
        return self.state()

    def state(self) -> dict[str, Any]:
        summary = self.outcome.summary(None) if self.outcome else {}
        return {
            **summary,
            "requested_mode": self.mode.value,
            "fixture": self.fixture,
            "offline": self.offline,
            "prompt": self.prompt,
            "style": self.style,
            "profile": self.profile.name,
            "modes": [m.value for m in Mode],
            "fixtures": list_fixtures(),
        }

    def apply(self, body: dict[str, Any]) -> dict[str, Any]:
        if "mode" in body:
            try:
                self.mode = Mode.from_str(str(body["mode"]))
            except ValueError as exc:
                raise BadRequest(str(exc)) from None
        if "display" in body:
            from genui.config import get_display_profile

            key = str(body["display"]).strip().lower()
            if key not in DISPLAY_PROFILES:
                raise BadRequest(f"unknown display {body['display']!r}")
            self.profile = get_display_profile(key)
        if "fixture" in body:
            fx = body["fixture"]
            if fx not in (None, "") and fx not in list_fixtures():
                raise BadRequest(f"unknown fixture {fx!r}")
            self.fixture = fx or None
        if "offline" in body:
            self.offline = bool(body["offline"])
        if "prompt" in body:
            self.prompt = str(body["prompt"])[:500] or None
        if "style" in body:
            if body["style"] not in STYLES:
                raise BadRequest(f"unknown style {body['style']!r}")
            self.style = body["style"]
        else:
            self.style = None
        return self.render()

    def button(self, name: str) -> tuple[int, dict[str, Any]]:
        if name == "a":
            current = self.mode
            idx = AMBIENT_CYCLE.index(current) if current in AMBIENT_CYCLE else -1
            self.mode = AMBIENT_CYCLE[(idx + 1) % len(AMBIENT_CYCLE)]
            self.style = None
            return 200, {"button": "a", "action": "next_mode", **self.render()}
        if name == "b":
            return 200, {"button": "b", "action": "refresh", **self.render()}
        if name == "c":
            current = self.style or "editorial"
            self.style = STYLES[(STYLES.index(current) + 1) % len(STYLES)]
            return 200, {"button": "c", "action": "next_style", **self.render()}
        if name == "d":
            return 200, {
                "button": "d",
                "action": "voice",
                "available": False,
                "error": "Voice capture needs the Pi microphone; use the prompt box here instead.",
            }
        raise BadRequest(f"unknown button {name!r}; expected a, b, c or d")


def _page() -> bytes:
    return (Path(__file__).with_name("preview.html")).read_bytes()


def make_handler(state: PreviewState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "genui-preview"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(f"[preview] {fmt % args}\n")

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj: Any) -> None:
            self._send(status, json.dumps(obj, default=str).encode("utf-8"), "application/json")

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            with state.lock:
                if path in ("/", "/index.html"):
                    return self._send(200, _page(), "text/html; charset=utf-8")
                if path == "/api/state":
                    return self._json(200, state.state())
                if path.startswith("/api/frame/"):
                    png = state.pngs.get(path.rsplit("/", 1)[-1])
                    if png is None:
                        return self._json(404, {"error": "unknown frame"})
                    return self._send(200, png, "image/png")
                if path == "/api/document":
                    return self._json(200, state.outcome.document.model_dump(mode="json"))
                if path == "/api/trace":
                    return self._json(200, state.outcome.frame.trace.model_dump(mode="json"))
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    raise BadRequest("request body too large")
                raw = self.rfile.read(length) if length else b""
                with state.lock:
                    if path == "/api/render":
                        try:
                            body = json.loads(raw or b"{}")
                        except json.JSONDecodeError:
                            raise BadRequest("malformed JSON body") from None
                        if not isinstance(body, dict):
                            raise BadRequest("JSON body must be an object")
                        return self._json(200, state.apply(body))
                    if path.startswith("/api/button/"):
                        status, payload = state.button(path.rsplit("/", 1)[-1].lower())
                        return self._json(status, payload)
                self._json(404, {"error": "not found"})
            except BadRequest as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._json(
                    HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"}
                )

    return Handler


def serve(
    config: GenUIConfig,
    *,
    host: str,
    port: int,
    mode: Mode,
    fixture: str | None,
    offline: bool,
    context_file: Path | None,
) -> int:
    state = PreviewState(config, mode, fixture, offline, context_file)
    state.render()
    httpd = ThreadingHTTPServer((host, port), make_handler(state))
    httpd.daemon_threads = True

    def _stop(*_: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    print(f"genui preview on http://{host}:{port}", file=sys.stderr, flush=True)
    try:
        httpd.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
