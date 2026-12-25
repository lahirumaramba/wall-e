"""Tier 2 boundary & corner-case opaque-box E2E tests for Project 1 must-fix patches (F00a-F00c).

Strictly opaque-box and isolated:
- ZERO imports of ``genui`` or ``genui.*``.
- Every execution runs in an isolated ``tmp_path`` workdir via ``project1_shim_factory``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import resolve_python_bin, write_test_wav

pytestmark = pytest.mark.tier2

_DEFAULT_SPEAKER_HW = "plughw:CARD=sndrpigooglevoi,DEV=0"


def _read_aplay_argv_calls(log_path: Path) -> list[list[str]]:
    if not log_path.is_file():
        return []
    lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def _run_gpio_counted(shim: Any, events: list[Any]) -> dict[str, Any]:
    snippet = textwrap.dedent(
        """
        import json
        import brain

        triggers = 0
        direct_fallback_calls = 0

        def _counted_trigger():
            global triggers
            triggers += 1

        def _counted_record_audio(*args, **kwargs):
            global direct_fallback_calls
            direct_fallback_calls += 1
            return False

        def _counted_process_with_gemini(*args, **kwargs):
            global direct_fallback_calls
            direct_fallback_calls += 1

        brain.trigger_brain = _counted_trigger
        brain.record_audio = _counted_record_audio
        brain.process_with_gemini = _counted_process_with_gemini

        eof_msg = None
        try:
            brain.main()
        except KeyboardInterrupt as exc:
            eof_msg = str(exc)

        print(
            "RESULT_JSON="
            + json.dumps(
                {
                    "triggers": triggers,
                    "direct_fallback_calls": direct_fallback_calls,
                    "eof_msg": eof_msg,
                }
            )
        )
        """
    )
    res = shim.run_python(
        snippet,
        env_overrides={"WALL_E_GPIO_EVENTS": json.dumps(events)},
        timeout=15.0,
    ).assert_ok("brain.main GPIO boundary run")
    assert "direct execution" not in res.stdout.lower(), (
        f"Unexpected fallback to direct execution in brain.main() stdout:\n{res.stdout}"
    )
    marker = "RESULT_JSON="
    lines = [line for line in res.stdout.splitlines() if line.startswith(marker)]
    assert lines, f"Missing RESULT_JSON in stdout:\n{res.stdout}\n{res.stderr}"
    payload = json.loads(lines[-1][len(marker) :])
    payload["stdout"] = res.stdout
    return payload


# ---------------------------------------------------------------------------
# F00a: GPIO Bounce, Non-SW_A Offsets & Delimiter Boundaries
# ---------------------------------------------------------------------------


def test_f00a_gpio_heavy_bounce_burst_within_and_across_batches(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """15 SW_A edges in one batch plus 10 queued batches collapse into exactly 1 trigger."""
    shim = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=0)
    events: list[Any] = [[5] * 15] + [[5] for _ in range(10)]
    data = _run_gpio_counted(shim, events)

    assert data["eof_msg"] == "EOF_GPIO_EVENTS"
    assert data["direct_fallback_calls"] == 0
    assert "direct execution" not in data["stdout"].lower()
    assert data["triggers"] == 1


def test_f00a_gpio_non_sw_a_button_offsets_ignored_and_mixed_batches_handled(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Buttons B/C/D and empty batches never trigger; mixed batches with SW_A trigger once."""
    shim_a = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=1)
    data_a = _run_gpio_counted(shim_a, [[6], [16, 24], []])
    assert data_a["eof_msg"] == "EOF_GPIO_EVENTS"
    assert data_a["direct_fallback_calls"] == 0
    assert "direct execution" not in data_a["stdout"].lower()
    assert data_a["triggers"] == 0

    shim_b = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=2)
    mixed_events: list[Any] = [[6], [16, 5, 24], [6], [24], None, [24], [5, 16]]
    data_b = _run_gpio_counted(shim_b, mixed_events)
    assert data_b["eof_msg"] == "EOF_GPIO_EVENTS"
    assert data_b["direct_fallback_calls"] == 0
    assert "direct execution" not in data_b["stdout"].lower()
    assert data_b["triggers"] == 2


def test_f00a_gpio_edge_case_empty_and_multiple_null_delimiters(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Empty queue, null-only queues, and consecutive null delimiters behave deterministically."""
    cases: list[tuple[list[Any], int]] = [
        ([], 0),
        ([None, None], 0),
        ([None, None, [5], None, None, [5], None], 2),
    ]
    for idx, (events, expected_triggers) in enumerate(cases):
        shim = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=10 + idx)
        data = _run_gpio_counted(shim, events)
        assert data["eof_msg"] == "EOF_GPIO_EVENTS"
        assert data["direct_fallback_calls"] == 0
        assert "direct execution" not in data["stdout"].lower()
        assert data["triggers"] == expected_triggers


# ---------------------------------------------------------------------------
# F00c: Shell Quoting, Missing Binary & Mid-Loop Failure Boundaries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "speaker_hw",
    [
        "plughw:0,0; touch injected_semi",
        "$(touch injected_cmdsub)",
        "`touch injected_backtick`",
        "plughw:CARD=My Speaker 'single' \"double\" $HOME *",
    ],
    ids=["semicolon", "cmdsub", "backtick", "quotes_glob_env"],
)
def test_f00c_play_sound_loop_shell_injection_payloads_in_speaker_hw_quoted(
    project1_shim_factory: Callable[..., Any],
    speaker_hw: str,
) -> None:
    """Hostile shell metacharacters in SPEAKER_HW are passed literally without shell expansion."""
    shim = project1_shim_factory(aplay_exit_code=1, aplay_sleep_s=0.0, counter=20)
    snippet = textwrap.dedent(
        """
        import json
        import os
        import signal
        import brain

        proc = brain.play_sound("processing.wav", loop=True)
        assert proc is not None
        try:
            rc = proc.wait(timeout=3.0)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass
        print(json.dumps({"rc": rc}))
        """
    )
    res = shim.run_python(
        snippet,
        env_overrides={"SPEAKER_HW": speaker_hw},
    ).assert_ok("hostile SPEAKER_HW quoting")
    assert res.json_stdout()["rc"] == 0
    assert list(shim.workdir.glob("injected_*")) == []

    calls = _read_aplay_argv_calls(shim.aplay_argv_log)
    assert calls == [["-D", speaker_hw, "sounds/processing.wav"]]


def test_f00c_play_sound_loop_filename_with_spaces_and_shell_metachars_quoted(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Sound filenames with spaces and shell command substitution are passed verbatim."""
    shim = project1_shim_factory(aplay_exit_code=1, aplay_sleep_s=0.0, counter=30)
    tricky_name = "my sound; $(touch injected_wav).wav"
    write_test_wav(shim.sounds_dir / tricky_name, duration_s=0.05)

    snippet = textwrap.dedent(
        f"""
        import json
        import os
        import signal
        import brain

        proc = brain.play_sound({tricky_name!r}, loop=True)
        assert proc is not None
        try:
            rc = proc.wait(timeout=3.0)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass
        print(json.dumps({{"rc": rc}}))
        """
    )
    res = shim.run_python(
        snippet,
        env_overrides={"SPEAKER_HW": None},
    ).assert_ok("hostile filename quoting")
    assert res.json_stdout()["rc"] == 0
    assert not (shim.workdir / "injected_wav").exists()

    calls = _read_aplay_argv_calls(shim.aplay_argv_log)
    assert calls == [["-D", _DEFAULT_SPEAKER_HW, f"sounds/{tricky_name}"]]


def test_f00c_play_sound_loop_missing_aplay_binary_exits_promptly_without_spin(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """When ``aplay`` is absent from PATH, the loop shell exits immediately without spinning."""
    shim = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=40)
    (shim.bin_dir / "aplay").unlink()

    sh_path = shutil.which("sh")
    assert sh_path is not None, "POSIX sh binary must exist on test host"
    sh_only = shim.workdir / "sh_only"
    sh_only.mkdir(parents=True, exist_ok=True)
    os.symlink(sh_path, sh_only / "sh")

    snippet = textwrap.dedent(
        """
        import json
        import os
        import signal
        import time
        import brain

        t0 = time.monotonic()
        proc = brain.play_sound("processing.wav", loop=True)
        assert proc is not None
        try:
            rc = proc.wait(timeout=3.0)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass
        elapsed = time.monotonic() - t0
        print(json.dumps({"rc": rc, "elapsed": elapsed}))
        """
    )
    res = shim.run_python(
        snippet,
        env_overrides={"PATH": str(sh_only), "SPEAKER_HW": None},
    ).assert_ok("missing aplay exits promptly")
    data = res.json_stdout()
    assert data["rc"] == 0
    assert data["elapsed"] < 2.0
    assert not shim.aplay_argv_log.exists()


def test_f00c_play_sound_loop_mid_loop_failure_terminates_after_unplug(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Looping ``play_sound`` exits cleanly if ``aplay`` succeeds twice then fails on call 3."""
    shim = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=50)
    counter_file = shim.workdir / "aplay_call_count.txt"
    python_bin = resolve_python_bin()

    stateful_aplay = shim.bin_dir / "aplay"
    stateful_aplay.write_text(
        f"#!{python_bin}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        f"counter_path = Path({str(counter_file)!r})\n"
        "count = int(counter_path.read_text(encoding='utf-8').strip()) "
        "if counter_path.is_file() else 0\n"
        "count += 1\n"
        "counter_path.write_text(str(count), encoding='utf-8')\n"
        "argv_log_path = os.environ.get('WALL_E_APLAY_ARGV_LOG')\n"
        "if argv_log_path:\n"
        "    with open(argv_log_path, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps(args) + '\\n')\n"
        "sys.exit(0 if count <= 2 else 1)\n",
        encoding="utf-8",
    )
    stateful_aplay.chmod(stateful_aplay.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    snippet = textwrap.dedent(
        """
        import json
        import os
        import signal
        import time
        import brain

        t0 = time.monotonic()
        proc = brain.play_sound("processing.wav", loop=True)
        assert proc is not None
        try:
            rc = proc.wait(timeout=4.0)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass
        elapsed = time.monotonic() - t0
        print(json.dumps({"rc": rc, "elapsed": elapsed}))
        """
    )
    res = shim.run_python(
        snippet,
        env_overrides={"SPEAKER_HW": None},
    ).assert_ok("mid-loop aplay failure")
    data = res.json_stdout()
    assert data["rc"] == 0
    assert data["elapsed"] < 3.0

    calls = _read_aplay_argv_calls(shim.aplay_argv_log)
    assert len(calls) == 3
    assert all(call == ["-D", _DEFAULT_SPEAKER_HW, "sounds/processing.wav"] for call in calls)


# ---------------------------------------------------------------------------
# Project 1 Defensive Boundaries (Missing Sound, Missing .env, brain_mac Env)
# ---------------------------------------------------------------------------


def test_p1_boundary_missing_sound_missing_env_and_brain_mac_env_precedence(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Missing WAV returns None safely, missing .env exits cleanly, and brain_mac honors env."""
    # Sub-check A: missing sound file returns None without spawning aplay
    shim_a = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=60)
    res_a = shim_a.run_python(
        "import json, brain; p = brain.play_sound('nonexistent_chime.wav', loop=True); "
        "print('RESULT_JSON=' + json.dumps({'proc_is_none': p is None}))"
    ).assert_ok("missing sound file")
    line_a = [ln for ln in res_a.stdout.splitlines() if ln.startswith("RESULT_JSON=")][-1]
    assert json.loads(line_a[len("RESULT_JSON=") :])["proc_is_none"] is True
    assert "not found" in res_a.stdout.lower()
    assert not shim_a.aplay_argv_log.exists()

    # Sub-check B: brain.main() with no .env prints clear diagnostic and makes 0 aplay calls
    shim_b = project1_shim_factory(create_env_file=False, counter=61)
    res_b = shim_b.run_python("import brain; brain.main()").assert_ok("missing .env")
    assert ".env" in res_b.stdout.lower()
    assert not shim_b.aplay_argv_log.exists()

    # Sub-check C: labs/brain_mac.py honors .env MODEL_ID and lets process env override it
    shim_c = project1_shim_factory(
        env_file_content="GEMINI_API_KEY=dummy-key\nMODEL_ID=mac-dotenv-model\n",
        counter=62,
    )
    mac_code = textwrap.dedent(
        """
        import json
        import sys
        import types

        for mod_name in ("sounddevice", "numpy", "scipy", "scipy.io", "scipy.io.wavfile"):
            sys.modules[mod_name] = types.ModuleType(mod_name)
        sys.modules["scipy"].io = sys.modules["scipy.io"]
        sys.modules["scipy.io"].wavfile = sys.modules["scipy.io.wavfile"]

        import labs.brain_mac as brain_mac
        print(json.dumps({"model_id": brain_mac.MODEL_ID}))
        """
    )
    res_c1 = shim_c.run_python(
        mac_code,
        env_overrides={"DEVICE_INDEX": None},
    ).assert_ok("brain_mac .env MODEL_ID")
    assert res_c1.json_stdout()["model_id"] == "mac-dotenv-model"

    res_c2 = shim_c.run_python(
        mac_code,
        env_overrides={"DEVICE_INDEX": None, "MODEL_ID": "mac-env-override"},
    ).assert_ok("brain_mac env override MODEL_ID")
    assert res_c2.json_stdout()["model_id"] == "mac-env-override"
