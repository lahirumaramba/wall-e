"""Unit tests for Spectra 6 partial refresh, 7-color remapping, env discovery, and daemon fixes."""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from genui import __main__ as cli
from genui import daemon as daemon_mod
from genui.agent.fallback import compose_fallback
from genui.agent.gemini_client import GeminiClient, GeminiError, resolve_api_key
from genui.config import GenUIConfig, Mode, get_display_profile
from genui.context import get_fixture
from genui.hardware import inky_driver
from genui.hardware.inky_driver import (
    InkyHardwareBackend,
    _prepare_image_for_display,
    compute_dirty_region,
)
from genui.renderer.layout import solve_layout
from genui.renderer.painter import RenderedFrame, render_surface
from genui.renderer.palette import Ink, new_hw_canvas


class _FakeSpectra6Display:
    BLACK = 0
    WHITE = 1
    YELLOW = 2
    RED = 3
    BLUE = 4
    GREEN = 5

    def __init__(self, resolution: tuple[int, int] = (800, 480), min_region_w: int = 1) -> None:
        self.resolution = resolution
        self.min_region_w = min_region_w
        self.region: tuple[int, int, int, int] | None = None
        self.images: list[Image.Image] = []
        self.shows: list[tuple[int, int, int, int] | None] = []
        self.reset_calls = 0

    def set_image(self, image: Image.Image) -> None:
        self.images.append(image.copy())

    def set_region(self, x: int, y: int, w: int, h: int) -> None:
        if w < self.min_region_w:
            raise ValueError("region too small for panel")
        self.region = (x, y, w, h)

    def reset_region(self) -> None:
        self.region = None
        self.reset_calls += 1

    def show(self) -> None:
        self.shows.append(self.region)


class _FakeUC8159Display:
    """Simulates Pimoroni 7-color ACeP Inky Impression (5.7" / 4.0") index order."""

    BLACK = 0
    WHITE = 1
    GREEN = 2
    BLUE = 3
    RED = 4
    YELLOW = 5

    def __init__(self, resolution: tuple[int, int] = (600, 448)) -> None:
        self.resolution = resolution
        self.images: list[Image.Image] = []
        self.show_count = 0

    def set_image(self, image: Image.Image) -> None:
        self.images.append(image.copy())

    def show(self) -> None:
        self.show_count += 1


def _make_frame(img: Image.Image) -> RenderedFrame:
    doc = compose_fallback(get_fixture("weather_sunny"), Mode.WEATHER)
    profile = get_display_profile("inky-7.3")
    layout = solve_layout(doc, profile)
    rendered = render_surface(doc, layout, profile)
    return RenderedFrame(
        hw_image=img,
        preview_image=rendered.preview_image,
        debug_image=None,
        trace=rendered.trace,
    )


def _sample_doc() -> Any:
    return compose_fallback(get_fixture("weather_sunny"), Mode.WEATHER)


class TestPartialRefreshAndPalette:
    def test_partial_refresh_lifecycle_and_unchanged_skip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inky_driver, "_last_refresh_monotonic", None)
        clock = [100.0]
        monkeypatch.setattr(inky_driver.time, "monotonic", lambda: clock[0])

        display = _FakeSpectra6Display((800, 480))
        backend = InkyHardwareBackend(
            min_refresh_seconds=60, partial_refresh=True, full_refresh_every=2
        )
        backend._display = display
        doc = _sample_doc()

        # 1. First push is always a full refresh.
        base = new_hw_canvas(800, 480, Ink.WHITE)
        r1 = backend.push(_make_frame(base), doc)
        assert r1.pushed is True
        assert r1.refresh_kind == "full"
        assert r1.region is None
        assert display.shows == [None]

        # 2. Identical frame skips refresh without burning cooldown or calling show().
        clock[0] += 10.0
        r2 = backend.push(_make_frame(base.copy()), doc)
        assert r2.pushed is False
        assert r2.refresh_kind == "skipped"
        assert r2.skipped_reason == "no visual changes"
        assert len(display.shows) == 1

        # 3. Localized change after cooldown triggers partial refresh on exact dirty box.
        clock[0] += 60.0
        edited1 = base.copy()
        ImageDraw.Draw(edited1).rectangle((100, 50, 179, 99), fill=int(Ink.RED))
        r3 = backend.push(_make_frame(edited1), doc)
        assert r3.pushed is True
        assert r3.refresh_kind == "partial"
        assert r3.region == (100, 50, 80, 50)
        assert display.shows[-1] == (100, 50, 80, 50)
        assert display.region is None  # reset_region() always cleaned up

        # 4. Second partial still allowed (full_refresh_every=2).
        clock[0] += 65.0
        edited2 = edited1.copy()
        ImageDraw.Draw(edited2).rectangle((300, 200, 339, 239), fill=int(Ink.BLUE))
        r4 = backend.push(_make_frame(edited2), doc)
        assert r4.pushed is True
        assert r4.refresh_kind == "partial"
        assert r4.region == (300, 200, 40, 40)

        # 5. Third change hits periodic full_refresh_every=2 -> forces full refresh.
        clock[0] += 65.0
        edited3 = edited2.copy()
        ImageDraw.Draw(edited3).rectangle((10, 10, 29, 29), fill=int(Ink.GREEN))
        r5 = backend.push(_make_frame(edited3), doc)
        assert r5.pushed is True
        assert r5.refresh_kind == "full"
        assert r5.region is None
        assert display.shows[-1] is None

    def test_large_change_and_force_full_use_full_refresh(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inky_driver, "_last_refresh_monotonic", None)
        clock = [500.0]
        monkeypatch.setattr(inky_driver.time, "monotonic", lambda: clock[0])

        display = _FakeSpectra6Display((800, 480))
        backend = InkyHardwareBackend(min_refresh_seconds=60, partial_refresh=True)
        backend._display = display
        doc = _sample_doc()

        base = new_hw_canvas(800, 480, Ink.WHITE)
        backend.push(_make_frame(base), doc)

        # >65% changed -> full refresh instead of partial
        clock[0] += 70.0
        mostly_dark = new_hw_canvas(800, 480, Ink.BLACK)
        r_big = backend.push(_make_frame(mostly_dark), doc)
        assert r_big.pushed is True
        assert r_big.refresh_kind == "full"

        # force_full=True forces full refresh even on identical image
        clock[0] += 70.0
        r_forced = backend.push(_make_frame(mostly_dark.copy()), doc, force_full=True)
        assert r_forced.pushed is True
        assert r_forced.refresh_kind == "full"

    def test_set_region_value_error_falls_back_to_full_refresh(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inky_driver, "_last_refresh_monotonic", None)
        clock = [900.0]
        monkeypatch.setattr(inky_driver.time, "monotonic", lambda: clock[0])

        display = _FakeSpectra6Display((800, 480), min_region_w=100)
        backend = InkyHardwareBackend(min_refresh_seconds=60, partial_refresh=True)
        backend._display = display
        doc = _sample_doc()

        base = new_hw_canvas(800, 480, Ink.WHITE)
        backend.push(_make_frame(base), doc)

        clock[0] += 70.0
        tiny = base.copy()
        ImageDraw.Draw(tiny).rectangle((20, 20, 30, 30), fill=int(Ink.YELLOW))
        res = backend.push(_make_frame(tiny), doc)
        assert res.pushed is True
        assert res.refresh_kind == "full"
        assert res.region is None
        assert display.shows[-1] is None

    def test_uc8159_palette_remapping_preserves_colors(self) -> None:
        img = new_hw_canvas(6, 1, Ink.WHITE)
        for idx in range(6):
            img.putpixel((idx, 0), idx)

        spectra = _FakeSpectra6Display((6, 1))
        assert _prepare_image_for_display(img, spectra) is img

        uc = _FakeUC8159Display((6, 1))
        remapped = _prepare_image_for_display(img, uc)
        assert remapped.mode == "P"
        # Spectra6 [BLACK=0, WHITE=1, YELLOW=2, RED=3, BLUE=4, GREEN=5]
        # -> UC8159 [BLACK=0, WHITE=1, YELLOW=5, RED=4, BLUE=3, GREEN=2]
        assert [remapped.getpixel((x, 0)) for x in range(6)] == [0, 1, 5, 4, 3, 2]

    def test_compute_dirty_region_none_for_identical_frames(self) -> None:
        a = new_hw_canvas(20, 20, Ink.WHITE)
        b = new_hw_canvas(20, 20, Ink.WHITE)
        assert compute_dirty_region(a, b) is None


class TestEnvDiscoveryAndCliAutoDisplay:
    def test_from_env_and_api_key_load_genui_nested_dotenv_from_repo_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / ".env").write_text("MODEL_ID=gemini-3.1-flash-image\n", encoding="utf-8")
        genui_dir = tmp_path / "genui"
        genui_dir.mkdir()
        (genui_dir / ".env").write_text(
            "GEMINI_API_KEY=from-genui-env\n"
            "GENUI_LOCATION=Ottawa\n"
            "GENUI_THINKING_LEVEL=minimal\n"
            "GENUI_PARTIAL_REFRESH=false\n"
            "GENUI_FULL_REFRESH_EVERY=5\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_RAW_API_KEY", raising=False)
        monkeypatch.delenv("GENUI_LOCATION", raising=False)
        monkeypatch.delenv("GENUI_THINKING_LEVEL", raising=False)
        monkeypatch.delenv("GENUI_PARTIAL_REFRESH", raising=False)
        monkeypatch.delenv("GENUI_FULL_REFRESH_EVERY", raising=False)

        cfg = GenUIConfig.from_env()
        assert cfg.location == "Ottawa"
        assert cfg.thinking_level == "minimal"
        assert cfg.partial_refresh is False
        assert cfg.full_refresh_every == 5
        assert resolve_api_key() == "from-genui-env"

    def test_cmd_render_display_auto_uses_detected_inky_resolution(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(inky_driver, "_last_refresh_monotonic", None)
        fake_display = _FakeUC8159Display((600, 448))
        monkeypatch.setattr(InkyHardwareBackend, "_get_display", lambda self: fake_display)

        out_dir = tmp_path / "auto_out"
        rc = cli.main(
            [
                "render",
                "--offline",
                "--fixture",
                "weather_sunny",
                "--display",
                "auto",
                "--push-inky",
                "--out",
                str(out_dir),
                "--json",
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["trace"]["profile"] == "inky-5.7"
        assert payload["push"]["pushed"] is True
        assert fake_display.show_count == 1
        assert Image.open(out_dir / "frame_hw.png").size == (600, 448)


class TestGeminiThinkingLevelAndDaemonUX:
    def test_gemini_client_sends_thinking_level_and_retries_if_unsupported(self) -> None:
        sent_bodies: list[dict[str, Any]] = []

        client = GeminiClient(api_key="test-key", model_id="gemini-helium", thinking_level="low")

        def _fake_post(body: dict[str, Any]) -> dict[str, Any]:
            sent_bodies.append(dict(body))
            if len(sent_bodies) == 1:
                raise GeminiError("HTTP 400: thinking_level not supported on this model")
            return {
                "status": "completed",
                "steps": [{"type": "model_output", "content": [{"type": "text", "text": "{}"}]}],
            }

        client._post = _fake_post  # type: ignore[method-assign]
        res = client.generate_json("sys", "usr", {"type": "object"})
        assert res == {}
        assert sent_bodies[0]["generation_config"] == {"thinking_level": "low"}
        assert "generation_config" not in sent_bodies[1]

    def test_daemon_button_d_is_one_shot_and_button_b_forces_full_refresh(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        chimes: list[str] = []
        gen_modes: list[tuple[Mode, Path | None]] = []
        publish_flags: list[bool] = []

        voice_wav = tmp_path / "voice.wav"
        voice_wav.write_bytes(b"RIFF" + b"\x00" * 60)

        monkeypatch.setattr(daemon_mod, "play_chime", lambda name, _hw: chimes.append(name))
        monkeypatch.setattr(daemon_mod, "record_prompt", lambda _hw, _out: voice_wav)

        real_generate = daemon_mod.runtime.generate

        def _spy_generate(config: Any, mode: Mode, profile: Any, **kwargs: Any) -> Any:
            gen_modes.append((mode, kwargs.get("audio")))
            kwargs["audio"] = None  # stay offline without real wav parsing
            return real_generate(config, mode, profile, **kwargs)

        def _spy_publish(outcome: Any, **kwargs: Any) -> Any:
            publish_flags.append(bool(kwargs.get("force_full")))
            return outcome

        monkeypatch.setattr(daemon_mod.runtime, "generate", _spy_generate)
        monkeypatch.setattr(daemon_mod.runtime, "publish", _spy_publish)

        captured_handler: list[Any] = []

        class _FakeButtons:
            error = None

            def __init__(self, pins: Any, handler: Any) -> None:
                captured_handler.append(handler)

            def start(self) -> bool:
                return True

            def stop(self) -> None:
                pass

        monkeypatch.setattr(daemon_mod, "ButtonController", _FakeButtons)

        # Trigger Button D, then Button B, then SIGTERM after 2 ticks
        calls = [0]
        orig_get = daemon_mod.queue.Queue.get

        def _scripted_get(self: Any, *a: Any, **kw: Any) -> str:
            calls[0] += 1
            if calls[0] == 1:
                return "d"
            if calls[0] == 2:
                return "b"
            raise KeyboardInterrupt

        monkeypatch.setattr(daemon_mod.queue.Queue, "get", _scripted_get)

        args = types.SimpleNamespace(
            mode=Mode.WEATHER,
            interval=60,
            buttons=True,
            sounds=True,
            push_inky=False,
            once=False,
            fixture="weather_sunny",
            context_file=None,
            offline=True,
            agentic_tools=False,
            debug_boxes=False,
        )
        cfg = GenUIConfig(out_dir=tmp_path / "out", cache_dir=tmp_path / "cache")
        with pytest.raises(KeyboardInterrupt):
            daemon_mod.run_daemon(cfg, args)

        # Startup (WEATHER, full) -> Button D (PROMPT + wav) -> Button B (WEATHER, full)
        assert gen_modes == [
            (Mode.WEATHER, None),
            (Mode.PROMPT, voice_wav),
            (Mode.WEATHER, None),
        ]
        assert publish_flags == [True, False, True]
        assert "activate.wav" in chimes
        monkeypatch.setattr(daemon_mod.queue.Queue, "get", orig_get)
