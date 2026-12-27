"""Optional voice capture (arecord) and chimes (aplay) reusing Wall-E's sounds."""

from __future__ import annotations

import contextlib
import shutil
import subprocess
import threading
from pathlib import Path

SOUNDS_DIR = Path(__file__).resolve().parents[4] / "sounds"
_CHIME_LOCK = threading.Lock()
_active_chime: subprocess.Popen[bytes] | None = None


def record_prompt(mic_hw: str, out_path: Path, seconds: int = 5) -> Path | None:
    """Record a 16 kHz mono WAV prompt; return ``None`` if recording is unavailable."""
    if shutil.which("arecord") is None:
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "arecord",
        "-D",
        mic_hw,
        "-f",
        "S16_LE",
        "-r",
        "16000",
        "-c",
        "1",
        "-d",
        str(seconds),
        str(out_path),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=seconds + 5)
    except (subprocess.SubprocessError, OSError):
        return None
    return out_path if out_path.is_file() and out_path.stat().st_size > 44 else None


def play_chime(name: str, speaker_hw: str) -> None:
    """Fire-and-forget a chime from the shared ``sounds/`` folder (read-only)."""
    global _active_chime
    path = SOUNDS_DIR / name
    if shutil.which("aplay") is None or not path.is_file():
        return
    with _CHIME_LOCK:
        if _active_chime is not None and _active_chime.poll() is None:
            with contextlib.suppress(OSError):
                _active_chime.terminate()
                _active_chime.wait(timeout=0.5)
        with contextlib.suppress(OSError):
            _active_chime = subprocess.Popen(
                ["aplay", "-q", "-D", speaker_hw, str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
