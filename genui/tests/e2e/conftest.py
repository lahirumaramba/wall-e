"""Pytest configuration and shared opaque-box E2E fixtures for Wall-E / genui.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
Registers all custom markers programmatically via ``pytest_configure`` so
``--strict-markers`` works cleanly without modifying ``genui/pyproject.toml``.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

# Ensure E2E_DIR is importable before importing sibling helpers
_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from helpers import (  # noqa: E402
    DEFAULT_STRIP_ENV,
    E2E_DIR,
    GENUI_ROOT,
    REPO_ROOT,
    CLIResult,
    PreviewServerHandle,
    allocate_free_port,
    build_isolated_env,
    resolve_python_bin,
    run_genui_cli,
    write_test_wav,
)


def pytest_configure(config: pytest.Config) -> None:
    """Register E2E custom markers programmatically for --strict-markers."""
    if _THIS_DIR not in sys.path:
        sys.path.insert(0, _THIS_DIR)

    markers = [
        "selfcheck: E2E harness self-verification tests (zero dependency on genui/src)",
        "tier1: Tier 1 feature coverage E2E tests",
        "tier2: Tier 2 boundary and corner-case E2E tests",
        "tier3: Tier 3 cross-feature combination E2E tests",
        "tier4: Tier 4 real-world end-user scenario E2E tests",
        "playwright: Headless Chromium Playwright browser E2E tests",
        "live_llm: Opt-in tests hitting live external Gemini/Open-Meteo APIs",
    ]
    for marker in markers:
        config.addinivalue_line("markers", marker)


# ---------------------------------------------------------------------------
# Path & Environment Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def genui_root() -> Path:
    return GENUI_ROOT


@pytest.fixture(scope="session")
def e2e_dir() -> Path:
    return E2E_DIR


@pytest.fixture
def isolated_env(tmp_path: Path) -> dict[str, str]:
    """Return an isolated environment dict with temp GENUI_OUT_DIR/CACHE_DIR and stripped keys."""
    out_dir = tmp_path / "genui_out"
    cache_dir = tmp_path / "genui_cache"
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    return build_isolated_env(
        env_overrides={
            "GENUI_OUT_DIR": str(out_dir),
            "GENUI_CACHE_DIR": str(cache_dir),
        }
    )


@pytest.fixture
def cli_runner(tmp_path: Path) -> Callable[..., CLIResult]:
    """Return a helper callable wrapping ``run_genui_cli`` with temp cache/out dirs."""
    default_out = tmp_path / "cli_out"
    default_cache = tmp_path / "cli_cache"
    default_out.mkdir(parents=True, exist_ok=True)
    default_cache.mkdir(parents=True, exist_ok=True)

    def _run(
        args: Sequence[str | os.PathLike[str]],
        *,
        env_overrides: Mapping[str, str | None] | None = None,
        strip_env: Sequence[str] = DEFAULT_STRIP_ENV,
        cwd: Path | None = None,
        timeout: float = 30.0,
    ) -> CLIResult:
        merged: dict[str, str | None] = {
            "GENUI_OUT_DIR": str(default_out),
            "GENUI_CACHE_DIR": str(default_cache),
        }
        if env_overrides:
            merged.update(env_overrides)
        return run_genui_cli(
            args,
            env_overrides=merged,
            strip_env=strip_env,
            cwd=cwd,
            timeout=timeout,
        )

    return _run


# ---------------------------------------------------------------------------
# Live Preview Server Factory
# ---------------------------------------------------------------------------


@pytest.fixture
def preview_server_factory(
    tmp_path: Path,
) -> Generator[Callable[..., PreviewServerHandle], None, None]:
    """Spawn managed PreviewServerHandle instances and guarantee clean teardown."""
    handles: list[PreviewServerHandle] = []
    log_dir = tmp_path / "preview_logs"
    cache_dir = tmp_path / "preview_cache"
    out_dir = tmp_path / "preview_out"
    log_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    def _spawn(
        *,
        extra_args: Sequence[str] = ("--offline", "--fixture", "morning_busy"),
        env_overrides: Mapping[str, str | None] | None = None,
        startup_timeout: float = 15.0,
    ) -> PreviewServerHandle:
        merged: dict[str, str | None] = {
            "GENUI_OUT_DIR": str(out_dir),
            "GENUI_CACHE_DIR": str(cache_dir),
        }
        if env_overrides:
            merged.update(env_overrides)
        handle = PreviewServerHandle(
            extra_args=extra_args,
            env_overrides=merged,
            log_dir=log_dir,
            startup_timeout=startup_timeout,
        )
        handles.append(handle)
        return handle

    try:
        yield _spawn
    finally:
        for handle in reversed(handles):
            handle.close()


# ---------------------------------------------------------------------------
# In-Process Local RSS / Atom Feed Server (Zero External Network)
# ---------------------------------------------------------------------------


_RSS_20_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Wall-E Local Tech Wire</title>
    <link>http://127.0.0.1/rss.xml</link>
    <description>Deterministic RSS 2.0 test headlines</description>
    <item>
      <title>Spectra 6 E-Ink Hits 600ms Partial Prototype</title>
      <link>http://127.0.0.1/news/1</link>
      <pubDate>Thu, 24 Dec 2026 08:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Raspberry Pi Zero 2W Runs Pure-Python Layout Engine</title>
      <link>http://127.0.0.1/news/2</link>
      <pubDate>Thu, 24 Dec 2026 07:30:00 GMT</pubDate>
    </item>
    <item>
      <title>Open-Meteo Releases High-Resolution Coastal Forecast</title>
      <link>http://127.0.0.1/news/3</link>
      <pubDate>Thu, 24 Dec 2026 07:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Solar Powered Desk Displays Cut Idle Wattage</title>
      <link>http://127.0.0.1/news/4</link>
      <pubDate>Thu, 24 Dec 2026 06:30:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""

_ATOM_10_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Wall-E Science Atom</title>
  <id>urn:uuid:walle-atom-feed</id>
  <updated>2026-12-24T08:00:00Z</updated>
  <entry>
    <title>Europa Clipper Completes Trajectory Check</title>
    <id>urn:uuid:entry-1</id>
    <updated>2026-12-24T08:00:00Z</updated>
    <link href="http://127.0.0.1/atom/1"/>
  </entry>
  <entry>
    <title>Deep-Space Optical Link Sets Throughput Record</title>
    <id>urn:uuid:entry-2</id>
    <updated>2026-12-24T07:15:00Z</updated>
    <link href="http://127.0.0.1/atom/2"/>
  </entry>
  <entry>
    <title>Autonomous Rover Maps Lunar Lava Tube</title>
    <id>urn:uuid:entry-3</id>
    <updated>2026-12-24T06:45:00Z</updated>
    <link href="http://127.0.0.1/atom/3"/>
  </entry>
</feed>
"""

_DIRTY_TITLE = (
    "&lt;b&gt;Breaking&lt;/b&gt; &lt;script&gt;alert(1)&lt;/script&gt; "
    + ("Long headline segment about e-ink typography and sanitization " * 7)
)[:420]

_DIRTY_RSS_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Dirty Feed</title>
    <item>
      <title>{_DIRTY_TITLE}</title>
      <link>http://127.0.0.1/dirty/1</link>
    </item>
  </channel>
</rss>
""".encode()

_BROKEN_XML = b"<rss><channel><item><title>Unclosed broken XML"


@dataclass(frozen=True)
class LocalFeedServer:
    """Handle to the in-process loopback RSS/Atom feed test server."""

    base_url: str
    port: int

    def url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"


@pytest.fixture(scope="session")
def local_feed_server() -> Generator[LocalFeedServer, None, None]:
    """Session-scoped localhost HTTP server serving RSS/Atom/broken/slow feeds."""
    shutdown_event = threading.Event()

    class _FeedHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(self, status: int, content_type: str, payload: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            with contextlib.suppress(BrokenPipeError):
                self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            route = self.path.split("?", 1)[0]
            if route == "/rss.xml":
                self._send(200, "application/rss+xml; charset=utf-8", _RSS_20_XML)
            elif route == "/atom.xml":
                self._send(200, "application/atom+xml; charset=utf-8", _ATOM_10_XML)
            elif route == "/dirty.xml":
                self._send(200, "application/rss+xml; charset=utf-8", _DIRTY_RSS_XML)
            elif route == "/broken.xml":
                self._send(200, "application/xml; charset=utf-8", _BROKEN_XML)
            elif route == "/error.xml":
                self._send(500, "text/plain; charset=utf-8", b"Internal Server Error")
            elif route == "/slow.xml":
                shutdown_event.wait(8.0)
                if not shutdown_event.is_set():
                    self._send(200, "application/rss+xml; charset=utf-8", _RSS_20_XML)
            else:
                self._send(404, "text/plain; charset=utf-8", b"Not Found")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FeedHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield LocalFeedServer(base_url=f"http://127.0.0.1:{port}", port=port)
    finally:
        shutdown_event.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


@pytest.fixture
def closed_loopback_proxy() -> str:
    """Return an unbound 127.0.0.1 proxy URL that fails with ECONNREFUSED in <5ms."""
    port = allocate_free_port()
    return f"http://127.0.0.1:{port}"


# ---------------------------------------------------------------------------
# WAV & Local Context File Factories
# ---------------------------------------------------------------------------


class WavFactory:
    """Factory for deterministic 16 kHz mono WAV test fixtures."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def tone(
        self,
        name: str = "tone.wav",
        *,
        duration_s: float = 0.5,
        freq_hz: float = 440.0,
        sample_rate: int = 16000,
        amplitude: int = 8000,
    ) -> Path:
        return write_test_wav(
            self.base_dir / name,
            duration_s=duration_s,
            freq_hz=freq_hz,
            sample_rate=sample_rate,
            amplitude=amplitude,
        )

    def silent(
        self,
        name: str = "silent.wav",
        *,
        duration_s: float = 0.5,
        sample_rate: int = 16000,
    ) -> Path:
        return write_test_wav(
            self.base_dir / name,
            duration_s=duration_s,
            freq_hz=440.0,
            sample_rate=sample_rate,
            amplitude=0,
        )

    def corrupt(
        self,
        name: str = "corrupt.wav",
        *,
        content: bytes = b"NOT_A_VALID_RIFF_WAV_HEADER",
    ) -> Path:
        out = self.base_dir / name
        out.write_bytes(content)
        return out

    def empty(self, name: str = "empty.wav") -> Path:
        out = self.base_dir / name
        out.write_bytes(b"")
        return out


@pytest.fixture
def wav_factory(tmp_path: Path) -> WavFactory:
    return WavFactory(tmp_path / "wavs")


class ContextFileFactory:
    """Factory for RFC 5545 .ics and local schedule.json context fixtures."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def valid_ics(
        self,
        name: str = "calendar.ics",
        *,
        events: Sequence[Mapping[str, str]] | None = None,
    ) -> Path:
        default_events = events or (
            {
                "uid": "evt-standup@wall-e.local",
                "summary": "Spectra E-Ink Standup",
                "dtstart": "20261224T093000Z",
                "dtend": "20261224T100000Z",
                "location": "Workshop A",
                "description": "Review layout solver metrics.",
            },
            {
                "uid": "evt-design@wall-e.local",
                "summary": "Generative UI Design Review",
                "dtstart": "20261224T140000Z",
                "dtend": "20261224T150000Z",
                "location": "Studio B",
                "description": "Inspect 6-ink typography hierarchy.",
            },
        )
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Wall-E E2E Test//EN",
        ]
        for idx, ev in enumerate(default_events):
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:{ev.get('uid', f'evt-{idx}@wall-e.local')}",
                    f"SUMMARY:{ev['summary']}",
                    f"DTSTART:{ev['dtstart']}",
                    f"DTEND:{ev['dtend']}",
                ]
            )
            if ev.get("location"):
                lines.append(f"LOCATION:{ev['location']}")
            if ev.get("description"):
                lines.append(f"DESCRIPTION:{ev['description']}")
            lines.append("END:VEVENT")
        lines.append("END:VCALENDAR")
        out = self.base_dir / name
        out.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        return out

    def valid_schedule_json(
        self,
        name: str = "schedule.json",
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> Path:
        data = payload or {
            "date": "2026-12-24",
            "events": [
                {
                    "time": "09:30",
                    "title": "Architecture Sync",
                    "location": "Lab 1",
                    "status": "next",
                },
                {
                    "time": "13:00",
                    "title": "Deep Work Sprint",
                    "location": "Desk",
                    "status": "future",
                },
            ],
            "focus": {
                "goal": "Ship Spectra 6 E2E Suite",
                "minutes_remaining": 45,
                "completed_sessions": 2,
            },
            "notes": ["Verify zero-dither 6-color palette."],
        }
        out = self.base_dir / name
        out.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return out

    def malformed_json(self, name: str = "broken.json") -> Path:
        out = self.base_dir / name
        out.write_text('{"events": [{"title": "unterminated', encoding="utf-8")
        return out

    def malformed_ics(self, name: str = "broken.ics") -> Path:
        out = self.base_dir / name
        out.write_text("NOT A VALID ICALENDAR FILE\nBEGIN:VEVENT\n", encoding="utf-8")
        return out


@pytest.fixture
def context_file_factory(tmp_path: Path) -> ContextFileFactory:
    return ContextFileFactory(tmp_path / "context_files")


# ---------------------------------------------------------------------------
# Project 1 (brain.py) Isolated Subprocess Shim Factory (F00a-F00c)
# ---------------------------------------------------------------------------


@dataclass
class Project1ShimEnv:
    """Isolated workdir + Python/PATH shims for opaque-box testing of ``brain.py``."""

    workdir: Path
    shims_dir: Path
    bin_dir: Path
    sounds_dir: Path
    aplay_log: Path
    aplay_argv_log: Path
    env_file: Path

    def run_python(
        self,
        code: str,
        *,
        env_overrides: Mapping[str, str | None] | None = None,
        timeout: float = 15.0,
    ) -> CLIResult:
        """Run a Python snippet inside the isolated Project 1 shim environment."""
        env = dict(os.environ)
        for key in DEFAULT_STRIP_ENV:
            env.pop(key, None)
        env.pop("MODEL_ID", None)
        if env_overrides:
            for key, value in env_overrides.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = str(value)

        env["PYTHONPATH"] = os.pathsep.join([str(self.shims_dir), str(REPO_ROOT)])
        env["PATH"] = os.pathsep.join([str(self.bin_dir), env.get("PATH", "")])
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["PYENV_VERSION"] = "3.12.16"
        env.setdefault("WALL_E_APLAY_LOG", str(self.aplay_log))
        env.setdefault("WALL_E_APLAY_ARGV_LOG", str(self.aplay_argv_log))

        cmd = [resolve_python_bin(), "-c", code]
        start = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self.workdir),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = time.monotonic() - start
            raise AssertionError(
                f"Project 1 shim subprocess timed out after {elapsed:.2f}s"
            ) from exc

        return CLIResult(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            cmd=cmd,
            duration_s=time.monotonic() - start,
        )


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def project1_shim_factory(tmp_path: Path) -> Callable[..., Project1ShimEnv]:
    """Create isolated workdirs with stub dotenv/google.genai/gpiod/inky and aplay/arecord."""

    def _create(
        *,
        aplay_exit_code: int = 0,
        aplay_sleep_s: float = 0.05,
        arecord_exit_code: int = 0,
        create_env_file: bool = True,
        env_file_content: str = "GEMINI_API_KEY=dummy-test-key\n",
        counter: int = 0,
    ) -> Project1ShimEnv:
        workdir = tmp_path / f"p1_shim_{counter}_{int(time.monotonic() * 1e6) % 100000}"
        shims_dir = workdir / "shims"
        bin_dir = workdir / "bin"
        sounds_dir = workdir / "sounds"
        aplay_log = workdir / "aplay.log"
        aplay_argv_log = workdir / "aplay_argv.log"

        for d in (workdir, shims_dir, bin_dir, sounds_dir):
            d.mkdir(parents=True, exist_ok=True)

        # Populate sounds/ with tiny valid WAVs so brain.py never touches repo root
        for wav_name in (
            "activate.wav",
            "fail.wav",
            "processing.wav",
            "success.wav",
            "tada.wav",
        ):
            write_test_wav(sounds_dir / wav_name, duration_s=0.05)

        env_file = workdir / ".env"
        if create_env_file:
            env_file.write_text(env_file_content, encoding="utf-8")

        # Lightweight stdlib dotenv parser for Project 1 .env loading
        (shims_dir / "dotenv.py").write_text(
            "import os\n"
            "from pathlib import Path\n"
            "\n"
            "def load_dotenv(\n"
            "    dotenv_path=None,\n"
            "    stream=None,\n"
            "    verbose=False,\n"
            "    override=False,\n"
            "    interpolate=True,\n"
            "    encoding='utf-8',\n"
            "):\n"
            "    path = Path(dotenv_path) if dotenv_path is not None else Path.cwd() / '.env'\n"
            "    if not path.is_file():\n"
            "        return False\n"
            "    loaded = False\n"
            "    for raw_line in path.read_text(encoding=encoding or 'utf-8').splitlines():\n"
            "        line = raw_line.strip()\n"
            "        if not line or line.startswith('#'):\n"
            "            continue\n"
            "        if line.startswith('export '):\n"
            "            line = line[len('export '):].strip()\n"
            "        if '=' not in line:\n"
            "            continue\n"
            "        key, val = line.split('=', 1)\n"
            "        key = key.strip()\n"
            "        val = val.strip()\n"
            "        if not key:\n"
            "            continue\n"
            "        if len(val) >= 2 and val[0] == val[-1] and val[0] in (\"'\", '\"'):\n"
            "            val = val[1:-1]\n"
            "        if override:\n"
            "            os.environ[key] = val\n"
            "        else:\n"
            "            os.environ.setdefault(key, val)\n"
            "        loaded = True\n"
            "    return loaded\n",
            encoding="utf-8",
        )
        (shims_dir / "google").mkdir(exist_ok=True)
        (shims_dir / "google" / "__init__.py").write_text("", encoding="utf-8")
        (shims_dir / "google" / "genai").mkdir(exist_ok=True)
        (shims_dir / "google" / "genai" / "__init__.py").write_text(
            "from . import types\n"
            "class Client:\n"
            "    def __init__(self, *args, **kwargs):\n"
            "        self.models = self\n"
            "    def generate_content(self, *args, **kwargs):\n"
            "        class _Resp:\n"
            "            parts = []\n"
            "        return _Resp()\n",
            encoding="utf-8",
        )
        (shims_dir / "google" / "genai" / "types.py").write_text(
            "class Part:\n"
            "    @staticmethod\n"
            "    def from_bytes(*args, **kwargs):\n"
            "        return (args, kwargs)\n"
            "class ImageConfig:\n"
            "    def __init__(self, *args, **kwargs):\n"
            "        pass\n"
            "class GenerateContentConfig:\n"
            "    def __init__(self, *args, **kwargs):\n"
            "        pass\n",
            encoding="utf-8",
        )

        # Stub inky.auto
        (shims_dir / "inky").mkdir(exist_ok=True)
        (shims_dir / "inky" / "__init__.py").write_text("", encoding="utf-8")
        (shims_dir / "inky" / "auto.py").write_text(
            "class _FakeInky:\n"
            "    resolution = (800, 480)\n"
            "    def set_image(self, *args, **kwargs):\n"
            "        pass\n"
            "    def show(self):\n"
            "        pass\n"
            "def auto(ask_user=False):\n"
            "    return _FakeInky()\n",
            encoding="utf-8",
        )

        # Stub gpiod & gpiodevice supporting scriptable event queues via WALL_E_GPIO_EVENTS
        (shims_dir / "gpiod").mkdir(exist_ok=True)
        (shims_dir / "gpiod" / "__init__.py").write_text(
            "class LineSettings:\n"
            "    def __init__(self, **kwargs):\n"
            "        self.kwargs = kwargs\n",
            encoding="utf-8",
        )
        (shims_dir / "gpiod" / "line.py").write_text(
            "class Bias:\n    PULL_UP = 'PULL_UP'\n"
            "class Direction:\n    INPUT = 'INPUT'\n"
            "class Edge:\n    FALLING = 'FALLING'\n",
            encoding="utf-8",
        )
        (shims_dir / "gpiodevice.py").write_text(
            "import json, os\n"
            "class _Event:\n"
            "    def __init__(self, line_offset):\n"
            "        self.line_offset = line_offset\n"
            "class _Request:\n"
            "    def __init__(self, batches):\n"
            "        self._batches = list(batches)\n"
            "    def wait_edge_events(self, timeout=0):\n"
            "        return bool(self._batches) and self._batches[0] is not None\n"
            "    def read_edge_events(self):\n"
            "        while self._batches and self._batches[0] is None:\n"
            "            self._batches.pop(0)\n"
            "        if not self._batches:\n"
            "            raise KeyboardInterrupt('EOF_GPIO_EVENTS')\n"
            "        batch = self._batches.pop(0)\n"
            "        return [_Event(int(x)) for x in batch]\n"
            "class _Chip:\n"
            "    def line_offset_from_id(self, pin):\n"
            "        return int(pin)\n"
            "    def request_lines(self, consumer='wall-e', config=None):\n"
            "        raw = os.environ.get('WALL_E_GPIO_EVENTS', '[]')\n"
            "        return _Request(json.loads(raw))\n"
            "def find_chip_by_platform():\n"
            "    return _Chip()\n",
            encoding="utf-8",
        )

        # Executable stub aplay (logs flat string + exact JSON-line argv) / arecord on isolated PATH
        python_bin = resolve_python_bin()
        _write_executable(
            bin_dir / "aplay",
            f"#!{python_bin}\n"
            "import json, os, sys, time\n"
            "args = sys.argv[1:]\n"
            "log_path = os.environ.get('WALL_E_APLAY_LOG')\n"
            "if log_path:\n"
            "    with open(log_path, 'a', encoding='utf-8') as fh:\n"
            "        fh.write(' '.join(args) + '\\n')\n"
            "argv_log_path = os.environ.get('WALL_E_APLAY_ARGV_LOG')\n"
            "if argv_log_path:\n"
            "    with open(argv_log_path, 'a', encoding='utf-8') as fh:\n"
            "        fh.write(json.dumps(args) + '\\n')\n"
            f"if {float(aplay_sleep_s)!r} > 0:\n"
            f"    time.sleep({float(aplay_sleep_s)!r})\n"
            f"sys.exit({int(aplay_exit_code)!r})\n",
        )
        _write_executable(
            bin_dir / "arecord",
            "#!/bin/sh\n"
            'last=""\n'
            'for arg in "$@"; do last="$arg"; done\n'
            'if [ -n "$last" ]; then : > "$last"; fi\n'
            f"exit {arecord_exit_code}\n",
        )

        return Project1ShimEnv(
            workdir=workdir,
            shims_dir=shims_dir,
            bin_dir=bin_dir,
            sounds_dir=sounds_dir,
            aplay_log=aplay_log,
            aplay_argv_log=aplay_argv_log,
            env_file=env_file,
        )

    return _create


# ---------------------------------------------------------------------------
# Headless Playwright Chromium Fixture (Tier 4 Preview UI E2E)
# ---------------------------------------------------------------------------


@pytest.fixture
def playwright_page() -> Generator[tuple[Any, list[str]], None, None]:
    """Launch headless Chromium, capture console/page errors, and guarantee cleanup."""
    from playwright.sync_api import sync_playwright

    errors: list[str] = []
    pw = sync_playwright().start()
    browser = None
    context = None
    try:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.on(
            "console",
            lambda msg: (
                errors.append(f"console.{msg.type}: {msg.text}") if msg.type == "error" else None
            ),
        )
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        yield page, errors
    finally:
        if context is not None:
            with contextlib.suppress(Exception):
                context.close()
        if browser is not None:
            with contextlib.suppress(Exception):
                browser.close()
        with contextlib.suppress(Exception):
            pw.stop()
