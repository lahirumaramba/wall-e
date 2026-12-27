"""Autonomous refresh loop + 4-button coordinator for the Pi."""

from __future__ import annotations

import argparse
import contextlib
import queue
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

from genui import runtime
from genui.config import GenUIConfig, Mode
from genui.hardware.audio import play_chime, record_prompt
from genui.hardware.buttons import ButtonController
from genui.hardware.inky_driver import InkyHardwareBackend
from genui.server.preview_server import AMBIENT_CYCLE, STYLES


def _log(msg: str) -> None:
    print(f"[genui-daemon] {msg}", file=sys.stderr, flush=True)


def run_daemon(config: GenUIConfig, args: argparse.Namespace) -> int:
    interval = max(int(args.interval), config.min_refresh_seconds)
    stop = threading.Event()
    actions: queue.Queue[str] = queue.Queue(maxsize=1)  # drop presses while busy
    sounds = args.sounds or config.sounds
    inky = (
        InkyHardwareBackend(
            config.min_refresh_seconds,
            partial_refresh=config.partial_refresh,
            full_refresh_every=config.full_refresh_every,
        )
        if args.push_inky
        else None
    )

    hw_res = inky.detect_resolution() if inky else None
    profile = config.resolve_display_profile(hw_resolution=hw_res)

    state: dict[str, Any] = {
        "ambient_mode": args.mode,
        "mode": args.mode,
        "style": None,
        "prompt": None,
        "audio": None,
    }

    def _signal(*_: Any) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)

    buttons: ButtonController | None = None
    if args.buttons and not args.once:
        pins = {"a": config.btn_a, "b": config.btn_b, "c": config.btn_c, "d": config.btn_d}

        def _press(label: str) -> None:
            with contextlib.suppress(queue.Full):
                actions.put_nowait(label)

        buttons = ButtonController(pins, _press)
        if not buttons.start():
            _log(f"buttons disabled: {buttons.error}")
    elif args.buttons:
        _log("buttons ignored with --once")

    def _tick(
        reason: str,
        *,
        force_full: bool = False,
        mode_override: Mode | None = None,
        audio_override: Path | None = None,
    ) -> bool:
        if sounds:
            play_chime("processing.wav", config.speaker_hw)
        active_mode = mode_override if mode_override is not None else state["mode"]
        active_audio = audio_override if audio_override is not None else state["audio"]
        try:
            outcome = runtime.generate(
                config,
                active_mode,
                profile,
                prompt=state["prompt"],
                audio=active_audio,
                fixture=args.fixture,
                context_file=args.context_file,
                offline=args.offline,
                agentic_tools=getattr(args, "agentic_tools", False),
                rotation=config.rotation,
                debug_boxes=args.debug_boxes,
                style_override=state["style"],
            )
            runtime.publish(
                outcome,
                out_dir=config.out_dir,
                push_inky=inky is not None,
                min_refresh_seconds=config.min_refresh_seconds,
                partial_refresh=config.partial_refresh,
                full_refresh_every=config.full_refresh_every,
                force_full=force_full,
                inky=inky,
            )
        except Exception as exc:
            _log(f"{reason}: render failed: {exc}")
            if sounds:
                play_chime("fail.wav", config.speaker_hw)
            return False
        summary = outcome.summary(config.out_dir)
        push_info = summary["push"]
        _log(f"{reason}: [{summary['source']}] {summary['title']} push={push_info}")
        if sounds:
            if inky is None or push_info.get("pushed"):
                play_chime("success.wav", config.speaker_hw)
            elif push_info.get("skipped_reason") != "no visual changes":
                play_chime("fail.wav", config.speaker_hw)
        return True

    def _handle(label: str) -> None:
        state["prompt"] = state["audio"] = None
        if label == "a":
            cur_ambient = state["ambient_mode"]
            current = cur_ambient if cur_ambient in AMBIENT_CYCLE else AMBIENT_CYCLE[-1]
            next_mode = AMBIENT_CYCLE[(AMBIENT_CYCLE.index(current) + 1) % len(AMBIENT_CYCLE)]
            state["ambient_mode"] = next_mode
            state["mode"] = next_mode
            state["style"] = None
            _tick("button A")
        elif label == "b":
            state["mode"] = state["ambient_mode"]
            _tick("button B", force_full=True)
        elif label == "c":
            cur = state["style"] or "editorial"
            state["style"] = STYLES[(STYLES.index(cur) + 1) % len(STYLES)]
            _tick("button C")
        elif label == "d":
            if sounds:
                play_chime("activate.wav", config.speaker_hw)
            wav = record_prompt(config.mic_hw, Path(config.cache_dir) / "voice_prompt.wav")
            if wav is None:
                _log("voice capture unavailable")
                if sounds:
                    play_chime("fail.wav", config.speaker_hw)
                return
            _tick("button D", mode_override=Mode.PROMPT, audio_override=wav)
        else:
            _tick(f"button {label.upper()}")

    if not _tick("startup", force_full=True) and args.once:
        return 1
    if args.once:
        return 0

    next_at = time.monotonic() + interval
    while not stop.is_set():
        timeout = max(0.0, next_at - time.monotonic())
        try:
            label = actions.get(timeout=min(timeout, 0.5))
        except queue.Empty:
            if time.monotonic() >= next_at:
                state["mode"] = state["ambient_mode"]
                state["prompt"] = state["audio"] = None
                _tick("scheduled")
                next_at = time.monotonic() + interval
            continue
        _handle(label)
        next_at = time.monotonic() + interval
    if buttons:
        buttons.stop()
    _log("stopped")
    return 0
