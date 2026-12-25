"""Targeted stdlib-only unit tests for Project 1 surgical must-fix patches (M1).

Covers:
- F00a: GPIO edge-event drain / debounce in brain.py main()
- F00b: GA default MODEL_ID in brain.py, labs/brain_mac.py, and .env.example
- F00c: Safe exit-on-failure positional-arg loop in brain.play_sound(..., loop=True)
- Syntax compilation of brain.py and labs/brain_mac.py without leaving __pycache__
"""

from __future__ import annotations

import collections
import contextlib
import datetime
import importlib.util
import os
import py_compile
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
BRAIN_PATH = REPO_ROOT / "brain.py"
BRAIN_MAC_PATH = REPO_ROOT / "labs" / "brain_mac.py"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"


class _StopLoop(BaseException):
    """Terminates the infinite GPIO wait loop without triggering except Exception."""


class _FakeEvent:
    def __init__(self, line_offset: int) -> None:
        self.line_offset = line_offset


class _FakeLineRequest:
    """Simulates a libgpiod LineRequest with kernel kfifo queued events and future presses."""

    def __init__(
        self,
        queued_batches: list[list[_FakeEvent]] | None = None,
        future_blocking_batches: list[list[_FakeEvent]] | None = None,
    ) -> None:
        self.queued_batches: collections.deque[list[_FakeEvent]] = collections.deque(
            queued_batches or []
        )
        self.future_blocking_batches: collections.deque[list[_FakeEvent]] = collections.deque(
            future_blocking_batches or []
        )
        self.wait_timeouts: list[object] = []
        self.read_calls: int = 0

    def wait_edge_events(self, timeout: object = None) -> bool:
        self.wait_timeouts.append(timeout)
        return bool(self.queued_batches)

    def read_edge_events(self) -> list[_FakeEvent]:
        self.read_calls += 1
        if self.queued_batches:
            return self.queued_batches.popleft()
        if self.future_blocking_batches:
            return self.future_blocking_batches.popleft()
        raise _StopLoop()


def _build_dependency_stubs(include_hw: bool = False) -> dict[str, types.ModuleType]:
    """Create minimal in-memory stub modules for third-party dependencies."""
    dotenv_mod = types.ModuleType("dotenv")
    dotenv_mod.load_dotenv = lambda *args, **kwargs: False  # type: ignore[attr-defined]

    google_mod = types.ModuleType("google")
    google_genai_mod = types.ModuleType("google.genai")
    google_genai_types_mod = types.ModuleType("google.genai.types")
    google_genai_mod.Client = mock.MagicMock()  # type: ignore[attr-defined]
    google_genai_mod.types = google_genai_types_mod  # type: ignore[attr-defined]
    google_mod.genai = google_genai_mod  # type: ignore[attr-defined]

    pil_mod = types.ModuleType("PIL")
    pil_mod.Image = mock.MagicMock()  # type: ignore[attr-defined]

    sd_mod = types.ModuleType("sounddevice")
    np_mod = types.ModuleType("numpy")
    scipy_mod = types.ModuleType("scipy")
    scipy_io_mod = types.ModuleType("scipy.io")
    scipy_wav_mod = types.ModuleType("scipy.io.wavfile")
    scipy_io_mod.wavfile = scipy_wav_mod  # type: ignore[attr-defined]
    scipy_mod.io = scipy_io_mod  # type: ignore[attr-defined]

    stubs: dict[str, types.ModuleType] = {
        "dotenv": dotenv_mod,
        "google": google_mod,
        "google.genai": google_genai_mod,
        "google.genai.types": google_genai_types_mod,
        "PIL": pil_mod,
        "sounddevice": sd_mod,
        "numpy": np_mod,
        "scipy": scipy_mod,
        "scipy.io": scipy_io_mod,
        "scipy.io.wavfile": scipy_wav_mod,
    }

    if include_hw:
        inky_mod = types.ModuleType("inky")
        inky_auto_mod = types.ModuleType("inky.auto")
        inky_auto_mod.auto = mock.MagicMock()  # type: ignore[attr-defined]
        inky_mod.auto = inky_auto_mod  # type: ignore[attr-defined]

        gpiod_mod = types.ModuleType("gpiod")
        gpiod_line_mod = types.ModuleType("gpiod.line")
        gpiod_line_mod.Bias = types.SimpleNamespace(PULL_UP="PULL_UP")  # type: ignore[attr-defined]
        gpiod_line_mod.Direction = types.SimpleNamespace(INPUT="INPUT")  # type: ignore[attr-defined]
        gpiod_line_mod.Edge = types.SimpleNamespace(FALLING="FALLING")  # type: ignore[attr-defined]
        gpiod_mod.LineSettings = mock.MagicMock(  # type: ignore[attr-defined]
            side_effect=lambda **kwargs: types.SimpleNamespace(**kwargs)
        )
        gpiod_mod.line = gpiod_line_mod  # type: ignore[attr-defined]

        gpiodevice_mod = types.ModuleType("gpiodevice")
        gpiodevice_mod.find_chip_by_platform = mock.MagicMock()  # type: ignore[attr-defined]

        stubs.update(
            {
                "inky": inky_mod,
                "inky.auto": inky_auto_mod,
                "gpiod": gpiod_mod,
                "gpiod.line": gpiod_line_mod,
                "gpiodevice": gpiodevice_mod,
            }
        )

    return stubs


def _load_module(
    path: Path,
    module_name: str,
    *,
    env_updates: dict[str, str] | None = None,
    env_remove: tuple[str, ...] = (),
    include_hw: bool = False,
) -> types.ModuleType:
    """Dynamically load a Project 1 script in complete isolation without filesystem side effects."""
    patched_env = dict(os.environ)
    for key in env_remove:
        patched_env.pop(key, None)
    if env_updates:
        patched_env.update(env_updates)

    stubs = _build_dependency_stubs(include_hw=include_hw)
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to build module spec for {path}")
    module = importlib.util.module_from_spec(spec)

    with (
        mock.patch.object(sys, "dont_write_bytecode", True),
        mock.patch.dict(sys.modules, stubs),
        mock.patch.dict(os.environ, patched_env, clear=True),
        mock.patch("os.makedirs"),
    ):
        spec.loader.exec_module(module)

    return module


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class TestF00aGpioDrainDebounce(unittest.TestCase):
    """F00a: Verify brain.main() drains bounced and queued GPIO events after trigger_brain()."""

    def _run_main_with_request(
        self,
        request: _FakeLineRequest,
        trigger_side_effect=None,
    ) -> tuple[types.ModuleType, mock.MagicMock, mock.MagicMock, mock.MagicMock, mock.MagicMock]:
        brain = _load_module(
            BRAIN_PATH,
            "brain_f00a_test",
            env_remove=("MODEL_ID",),
            include_hw=True,
        )
        self.assertTrue(brain.GPIO_AVAILABLE)
        self.assertTrue(brain.INKY_AVAILABLE)

        fake_chip = mock.MagicMock()
        fake_chip.line_offset_from_id.return_value = 42
        fake_chip.request_lines.return_value = request
        brain.gpiodevice.find_chip_by_platform.return_value = fake_chip

        real_exists = os.path.exists

        def fake_exists(p: str) -> bool:
            if p == ".env":
                return True
            return real_exists(p)

        with (
            mock.patch.object(brain.os.path, "exists", side_effect=fake_exists),
            mock.patch.object(brain, "play_sound"),
            mock.patch.object(
                brain, "trigger_brain", side_effect=trigger_side_effect
            ) as mock_trigger,
            mock.patch.object(brain, "record_audio") as mock_record,
            mock.patch.object(brain, "process_with_gemini") as mock_process,
            self.assertRaises(_StopLoop),
        ):
            brain.main()

        return brain, fake_chip, mock_trigger, mock_record, mock_process

    def test_batched_bounce_and_queued_events_trigger_once_and_drain_all(self) -> None:
        request = _FakeLineRequest(
            queued_batches=[[_FakeEvent(42), _FakeEvent(42), _FakeEvent(42)]],
        )

        def enqueue_while_busy() -> None:
            request.queued_batches.append([_FakeEvent(42)])
            request.queued_batches.append([_FakeEvent(42), _FakeEvent(42)])

        brain, fake_chip, mock_trigger, mock_record, mock_process = self._run_main_with_request(
            request,
            trigger_side_effect=enqueue_while_busy,
        )

        self.assertEqual(mock_trigger.call_count, 1)
        self.assertEqual(len(request.queued_batches), 0)
        self.assertEqual(len(request.wait_timeouts), 3)
        for timeout in request.wait_timeouts:
            self.assertIn(timeout, (0, 0.0, datetime.timedelta(0)))
        self.assertEqual(mock_record.call_count, 0)
        self.assertEqual(mock_process.call_count, 0)
        fake_chip.line_offset_from_id.assert_called_once_with(brain.SW_A)
        self.assertEqual(fake_chip.request_lines.call_args.kwargs["consumer"], "wall-e")

    def test_subsequent_press_after_drain_triggers_second_cycle(self) -> None:
        request = _FakeLineRequest(
            queued_batches=[[_FakeEvent(42), _FakeEvent(42)]],
            future_blocking_batches=[[_FakeEvent(42)]],
        )
        call_counter = {"n": 0}

        def enqueue_on_first_cycle_only() -> None:
            call_counter["n"] += 1
            if call_counter["n"] == 1:
                request.queued_batches.append([_FakeEvent(42)])

        _brain, _fake_chip, mock_trigger, mock_record, mock_process = self._run_main_with_request(
            request,
            trigger_side_effect=enqueue_on_first_cycle_only,
        )

        self.assertEqual(mock_trigger.call_count, 2)
        self.assertEqual(len(request.queued_batches), 0)
        self.assertEqual(len(request.future_blocking_batches), 0)
        self.assertGreaterEqual(len(request.wait_timeouts), 3)
        for timeout in request.wait_timeouts:
            self.assertIn(timeout, (0, 0.0, datetime.timedelta(0)))
        self.assertEqual(mock_record.call_count, 0)
        self.assertEqual(mock_process.call_count, 0)

    def test_non_sw_a_events_and_empty_batch_do_not_trigger_brain(self) -> None:
        request = _FakeLineRequest(
            queued_batches=[[_FakeEvent(99), _FakeEvent(100)], []],
        )

        _brain, _fake_chip, mock_trigger, mock_record, mock_process = self._run_main_with_request(
            request,
        )

        self.assertEqual(mock_trigger.call_count, 0)
        self.assertEqual(request.wait_timeouts, [])
        self.assertEqual(mock_record.call_count, 0)
        self.assertEqual(mock_process.call_count, 0)


class TestF00bModelIdDefault(unittest.TestCase):
    """F00b: Verify default MODEL_ID uses GA gemini-3.1-flash-image and honors env overrides."""

    def test_brain_default_model_id_when_unset(self) -> None:
        brain = _load_module(BRAIN_PATH, "brain_f00b_default", env_remove=("MODEL_ID",))
        self.assertEqual(brain.MODEL_ID, "gemini-3.1-flash-image")
        self.assertNotIn("preview", brain.MODEL_ID)

    def test_brain_model_id_respects_env_override(self) -> None:
        brain = _load_module(
            BRAIN_PATH,
            "brain_f00b_override",
            env_updates={"MODEL_ID": "custom-test-model"},
        )
        self.assertEqual(brain.MODEL_ID, "custom-test-model")

    def test_brain_mac_default_model_id_when_unset(self) -> None:
        brain_mac = _load_module(
            BRAIN_MAC_PATH,
            "brain_mac_f00b_default",
            env_remove=("MODEL_ID", "DEVICE_INDEX"),
        )
        self.assertEqual(brain_mac.MODEL_ID, "gemini-3.1-flash-image")
        self.assertNotIn("preview", brain_mac.MODEL_ID)

    def test_brain_mac_model_id_respects_env_override(self) -> None:
        brain_mac = _load_module(
            BRAIN_MAC_PATH,
            "brain_mac_f00b_override",
            env_updates={"MODEL_ID": "custom-mac-model"},
            env_remove=("DEVICE_INDEX",),
        )
        self.assertEqual(brain_mac.MODEL_ID, "custom-mac-model")

    def test_env_example_uses_ga_model_id_without_preview(self) -> None:
        text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("gemini-3.1-flash-image-preview", text)

        env_map: dict[str, str] = {}
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env_map[key.strip()] = value.strip()

        self.assertEqual(env_map.get("MODEL_ID"), "gemini-3.1-flash-image")


class TestF00cPlaySoundLoopSafety(unittest.TestCase):
    """F00c: play_sound(loop=True) uses positional args, exits on failure, blocks injection."""

    def _wait_or_kill(self, proc: subprocess.Popen, timeout: float = 3.0) -> int:
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            proc.wait(timeout=2)
            self.fail(
                "play_sound(loop=True) subprocess did not exit within timeout (spin loop detected)"
            )

    def test_play_sound_loop_popen_command_uses_positional_args(self) -> None:
        brain = _load_module(BRAIN_PATH, "brain_f00c_popen", env_remove=("MODEL_ID",))
        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = Path(tmpdir) / "processing.wav"
            wav_path.write_bytes(b"RIFF")
            brain.SOUNDS_DIR = tmpdir
            brain.SPEAKER_HW = "plughw:0,0"

            with mock.patch.object(brain.subprocess, "Popen") as mock_popen:
                brain.play_sound("processing.wav", loop=True)

            mock_popen.assert_called_once()
            cmd = mock_popen.call_args.args[0]
            kwargs = mock_popen.call_args.kwargs

            self.assertEqual(
                cmd,
                [
                    "sh",
                    "-c",
                    'while aplay -D "$1" "$2"; do :; done',
                    "_",
                    "plughw:0,0",
                    str(wav_path),
                ],
            )
            self.assertNotIn("plughw:0,0", cmd[2])
            self.assertNotIn("processing.wav", cmd[2])
            self.assertIs(kwargs["preexec_fn"], os.setsid)
            self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
            self.assertIs(kwargs["stderr"], subprocess.DEVNULL)

    def test_play_sound_loop_exits_immediately_on_failing_aplay_no_spin(self) -> None:
        brain = _load_module(BRAIN_PATH, "brain_f00c_fail", env_remove=("MODEL_ID",))
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            stub_bin = tmp / "bin"
            stub_bin.mkdir()
            count_file = tmp / "calls.log"
            _write_executable(
                stub_bin / "aplay",
                f'#!/bin/sh\nprintf "call\\n" >> "{count_file}"\nexit 1\n',
            )
            (tmp / "processing.wav").write_bytes(b"RIFF")
            brain.SOUNDS_DIR = str(tmp)
            brain.SPEAKER_HW = "plughw:0,0"

            with mock.patch.dict(os.environ, {"PATH": f"{stub_bin}:/usr/bin:/bin"}):
                proc = brain.play_sound("processing.wav", loop=True)
                self.assertIsNotNone(proc)
                rc = self._wait_or_kill(proc)

            self.assertEqual(rc, 0)
            calls = count_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(calls), 1)

    def test_play_sound_loop_restarts_while_aplay_succeeds_then_stops_on_failure(self) -> None:
        brain = _load_module(BRAIN_PATH, "brain_f00c_loop3", env_remove=("MODEL_ID",))
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            stub_bin = tmp / "bin"
            stub_bin.mkdir()
            count_file = tmp / "calls.log"
            _write_executable(
                stub_bin / "aplay",
                (
                    "#!/bin/sh\n"
                    f'printf "call\\n" >> "{count_file}"\n'
                    f'n=$(wc -l < "{count_file}")\n'
                    'if [ "$n" -le 2 ]; then exit 0; else exit 1; fi\n'
                ),
            )
            (tmp / "processing.wav").write_bytes(b"RIFF")
            brain.SOUNDS_DIR = str(tmp)
            brain.SPEAKER_HW = "plughw:0,0"

            with mock.patch.dict(os.environ, {"PATH": f"{stub_bin}:/usr/bin:/bin"}):
                proc = brain.play_sound("processing.wav", loop=True)
                self.assertIsNotNone(proc)
                rc = self._wait_or_kill(proc)

            self.assertEqual(rc, 0)
            calls = count_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(calls), 3)

    def test_play_sound_loop_exits_immediately_when_aplay_missing(self) -> None:
        brain = _load_module(BRAIN_PATH, "brain_f00c_missing", env_remove=("MODEL_ID",))
        sh_path = shutil.which("sh")
        self.assertIsNotNone(sh_path)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            sh_only_bin = tmp / "sh_only_bin"
            sh_only_bin.mkdir()
            os.symlink(sh_path, sh_only_bin / "sh")
            (tmp / "processing.wav").write_bytes(b"RIFF")
            brain.SOUNDS_DIR = str(tmp)
            brain.SPEAKER_HW = "plughw:0,0"

            with mock.patch.dict(os.environ, {"PATH": str(sh_only_bin)}):
                proc = brain.play_sound("processing.wav", loop=True)
                self.assertIsNotNone(proc)
                rc = self._wait_or_kill(proc)

            self.assertEqual(rc, 0)

    def test_play_sound_loop_prevents_shell_injection_and_preserves_spaces(self) -> None:
        brain = _load_module(BRAIN_PATH, "brain_f00c_inject", env_remove=("MODEL_ID",))
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            stub_bin = tmp / "bin"
            stub_bin.mkdir()
            argv_log = tmp / "argv.log"
            marker_hw = tmp / "injected_hw"
            marker_wav = tmp / "injected_wav"
            _write_executable(
                stub_bin / "aplay",
                (
                    "#!/bin/sh\n"
                    "{\n"
                    '  printf "%s\\n" "$#"\n'
                    '  for arg in "$@"; do\n'
                    '    printf "%s\\n" "$arg"\n'
                    "  done\n"
                    f'}} > "{argv_log}"\n'
                    "exit 1\n"
                ),
            )
            evil_hw = f"plughw:0,0; touch {marker_hw} $(touch {marker_hw})"
            evil_wav = 'my sound; touch "$INJECT_MARKER" $(touch "$INJECT_MARKER").wav'
            (tmp / evil_wav).write_bytes(b"RIFF")
            brain.SOUNDS_DIR = str(tmp)
            brain.SPEAKER_HW = evil_hw

            with mock.patch.dict(
                os.environ,
                {
                    "PATH": f"{stub_bin}:/usr/bin:/bin",
                    "INJECT_MARKER": str(marker_wav),
                },
            ):
                proc = brain.play_sound(evil_wav, loop=True)
                self.assertIsNotNone(proc)
                rc = self._wait_or_kill(proc)

            self.assertEqual(rc, 0)
            self.assertFalse(marker_hw.exists(), "Shell injection via SPEAKER_HW executed!")
            self.assertFalse(marker_wav.exists(), "Shell injection via filename executed!")
            logged = argv_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(logged, ["3", "-D", evil_hw, os.path.join(str(tmp), evil_wav)])


class TestProject1SyntaxCompile(unittest.TestCase):
    """Verify patched Project 1 scripts compile cleanly with Python 3.12."""

    def test_py_compile_brain_and_brain_mac(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            for idx, src in enumerate((BRAIN_PATH, BRAIN_MAC_PATH)):
                cfile = os.path.join(tmpdir, f"compiled_{idx}.pyc")
                out = py_compile.compile(str(src), cfile=cfile, doraise=True)
                self.assertEqual(out, cfile)
                self.assertTrue(os.path.isfile(cfile))


if __name__ == "__main__":
    unittest.main()
