"""Tier 1 opaque-box E2E tests for Project 1 surgical must-fix patches (F00a, F00b, F00c).

Strictly opaque-box and isolated:
- ZERO imports of ``genui`` or ``genui.*``.
- NEVER imports ``brain`` or ``labs.brain_mac`` inside the pytest process
  (both create ``images/`` in CWD at import time); every execution runs in an
  isolated ``tmp_path`` workdir via ``project1_shim_factory``.
"""

from __future__ import annotations

import json
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    IMMUTABLE_PROJECT1_FILES,
    IMMUTABLE_PROJECT1_SHA256,
    sha256_file,
)

pytestmark = pytest.mark.tier1

_GA_MODEL_ID = "gemini-3.1-flash-image"
_DEPRECATED_MODEL_ID = "gemini-3.1-flash-image-preview"
_DEFAULT_SPEAKER_HW = "plughw:CARD=sndrpigooglevoi,DEV=0"


def _read_aplay_argv_calls(log_path: Path) -> list[list[str]]:
    if not log_path.is_file():
        return []
    lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def _run_gpio_event_sequence(
    shim: Any,
    events: list[Any],
    *,
    patch_trigger: bool = True,
) -> dict[str, Any]:
    """Run ``brain.main()`` against a scripted ``WALL_E_GPIO_EVENTS`` sequence."""
    if patch_trigger:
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
    else:
        snippet = textwrap.dedent(
            """
            import json
            import brain

            eof_msg = None
            try:
                brain.main()
            except KeyboardInterrupt as exc:
                eof_msg = str(exc)

            print(
                "RESULT_JSON="
                + json.dumps(
                    {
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
    ).assert_ok("brain.main GPIO run")

    assert "direct execution" not in res.stdout.lower(), (
        f"Unexpected fallback to direct execution in brain.main() stdout:\n{res.stdout}"
    )

    marker = "RESULT_JSON="
    payload_lines = [line for line in res.stdout.splitlines() if line.startswith(marker)]
    assert payload_lines, f"Missing RESULT_JSON marker in stdout:\n{res.stdout}\n{res.stderr}"
    payload = json.loads(payload_lines[-1][len(marker) :])
    payload["stdout"] = res.stdout
    payload["stderr"] = res.stderr
    return payload


# ---------------------------------------------------------------------------
# F00a: GPIO Drain / Debounce
# ---------------------------------------------------------------------------


def test_f00a_gpio_single_button_a_press_runs_full_pipeline_once(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Unpatched ``brain.main()`` runs one full Button A -> audio -> Gemini cycle cleanly."""
    shim = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.01, counter=0)
    result = _run_gpio_event_sequence(shim, [[5]], patch_trigger=False)

    assert result["eof_msg"] == "EOF_GPIO_EVENTS"
    stdout = result["stdout"]
    assert "direct execution" not in stdout.lower()
    assert stdout.count("Button A pressed! Activating Wall-E...") == 1
    assert stdout.count(f"Sending audio to Gemini ({_GA_MODEL_ID})") == 1
    assert (shim.workdir / "brain_input.wav").is_file()
    assert (shim.workdir / "images").is_dir()


def test_f00a_gpio_drain_collapses_queued_presses_during_busy_cycle(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Queued Button A presses arriving while busy are drained without phantom cycles."""
    shim = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=1)
    result = _run_gpio_event_sequence(shim, [[5], [5], [5], [5]], patch_trigger=True)

    assert result["eof_msg"] == "EOF_GPIO_EVENTS"
    assert result["direct_fallback_calls"] == 0
    assert "direct execution" not in result["stdout"].lower()
    assert result["triggers"] == 1


def test_f00a_gpio_distinct_presses_separated_by_idle_each_trigger_once(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Distinct presses separated by idle periods trigger once per active burst."""
    shim = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.0, counter=2)
    events: list[Any] = [[5], [5], None, [5], [5], [5], None, [5]]
    result = _run_gpio_event_sequence(shim, events, patch_trigger=True)

    assert result["eof_msg"] == "EOF_GPIO_EVENTS"
    assert result["direct_fallback_calls"] == 0
    assert "direct execution" not in result["stdout"].lower()
    assert result["triggers"] == 3


# ---------------------------------------------------------------------------
# F00b: Deprecated Default Preview Model Replaced With GA Model
# ---------------------------------------------------------------------------


def test_f00b_default_model_id_is_ga_across_all_three_project1_files(
    project1_shim_factory: Callable[..., Any],
    repo_root: Path,
) -> None:
    """Default MODEL_ID is GA gemini-3.1-flash-image in brain.py, .env.example, and brain_mac."""
    # 1. Verify zero occurrences of deprecated -preview model ID in all three Project 1 files
    for rel in ("brain.py", ".env.example", "labs/brain_mac.py"):
        text = (repo_root / rel).read_text(encoding="utf-8")
        assert _DEPRECATED_MODEL_ID not in text, (
            f"Deprecated preview model ID still present in {rel}"
        )

    # 2. Verify .env.example declares GA default MODEL_ID and loads cleanly via brain.py
    env_example_text = (repo_root / ".env.example").read_text(encoding="utf-8")
    env_lines = [
        line.strip()
        for line in env_example_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert f"MODEL_ID={_GA_MODEL_ID}" in env_lines

    shim_env_ex = project1_shim_factory(
        env_file_content=env_example_text,
        counter=3,
    )
    res_ex = shim_env_ex.run_python(
        "import json, brain; print(json.dumps({'model_id': brain.MODEL_ID}))"
    ).assert_ok("brain with .env.example")
    assert res_ex.json_stdout()["model_id"] == _GA_MODEL_ID

    # 3. Verify brain.py code default when MODEL_ID is absent from both .env and process env
    shim_default = project1_shim_factory(
        env_file_content="GEMINI_API_KEY=dummy-key\n",
        counter=4,
    )
    res_brain = shim_default.run_python(
        "import json, brain; print(json.dumps({'model_id': brain.MODEL_ID}))"
    ).assert_ok("brain default MODEL_ID")
    assert res_brain.json_stdout()["model_id"] == _GA_MODEL_ID

    # 4. Verify labs/brain_mac.py code default at runtime with minimal audio stubs
    mac_snippet = textwrap.dedent(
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
    res_mac = shim_default.run_python(
        mac_snippet,
        env_overrides={"DEVICE_INDEX": None},
    ).assert_ok("labs.brain_mac default MODEL_ID")
    assert res_mac.json_stdout()["model_id"] == _GA_MODEL_ID


def test_f00b_model_id_dotenv_and_env_precedence_passed_to_gemini(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Verify .env MODEL_ID is honored, process env overrides .env, and Gemini receives it."""
    # Sub-check A: .env sets MODEL_ID -> brain.MODEL_ID & generate_content(model=...) use it
    shim_a = project1_shim_factory(
        aplay_exit_code=0,
        aplay_sleep_s=0.01,
        env_file_content="GEMINI_API_KEY=dummy-key\nMODEL_ID=dotenv-custom-model\n",
        counter=5,
    )
    snippet_a = textwrap.dedent(
        """
        import json
        from pathlib import Path
        import brain

        captured = []

        class _SpyModels:
            def generate_content(self, *args, **kwargs):
                captured.append(kwargs.get("model"))
                class _Resp:
                    parts = []
                return _Resp()

        class _SpyClient:
            def __init__(self, *args, **kwargs):
                self.models = _SpyModels()

        brain.genai.Client = _SpyClient
        Path(brain.AUDIO_FILENAME).write_bytes(b"RIFF0000WAVE")
        brain.process_with_gemini()
        print("RESULT_JSON=" + json.dumps({"model_id": brain.MODEL_ID, "captured": captured}))
        """
    )
    res_a = shim_a.run_python(snippet_a).assert_ok("dotenv MODEL_ID precedence")
    line_a = [ln for ln in res_a.stdout.splitlines() if ln.startswith("RESULT_JSON=")][-1]
    data_a = json.loads(line_a[len("RESULT_JSON=") :])
    assert data_a["model_id"] == "dotenv-custom-model"
    assert data_a["captured"] == ["dotenv-custom-model"]

    # Sub-check B: explicit process environment MODEL_ID overrides .env
    shim_b = project1_shim_factory(
        env_file_content="GEMINI_API_KEY=dummy-key\nMODEL_ID=dotenv-custom-model\n",
        counter=6,
    )
    res_b = shim_b.run_python(
        "import json, brain; print(json.dumps({'model_id': brain.MODEL_ID}))",
        env_overrides={"MODEL_ID": "env-override-model"},
    ).assert_ok("env override MODEL_ID precedence")
    assert res_b.json_stdout()["model_id"] == "env-override-model"


# ---------------------------------------------------------------------------
# F00c: play_sound Loop Exit-on-Failure & Clean Termination
# ---------------------------------------------------------------------------


def test_f00c_play_sound_loop_exits_promptly_on_aplay_failure(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Looping ``play_sound`` exits promptly after a single failed ``aplay`` invocation."""
    shim = project1_shim_factory(aplay_exit_code=1, aplay_sleep_s=0.0, counter=7)
    snippet = textwrap.dedent(
        """
        import json
        import os
        import signal
        import time
        import brain

        t0 = time.monotonic()
        proc = brain.play_sound("processing.wav", loop=True)
        assert proc is not None, "Expected Popen handle for existing processing.wav"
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
        env_overrides={"SPEAKER_HW": None},
    ).assert_ok("play_sound loop failure exit")
    data = res.json_stdout()
    assert data["rc"] == 0
    assert data["elapsed"] < 2.0

    calls = _read_aplay_argv_calls(shim.aplay_argv_log)
    assert calls == [["-D", _DEFAULT_SPEAKER_HW, "sounds/processing.wav"]]


def test_f00c_play_sound_loop_repeats_while_healthy_and_stops_cleanly_on_sigterm(
    project1_shim_factory: Callable[..., Any],
) -> None:
    """Healthy looping ``play_sound`` repeats and leaves no orphan child after SIGTERM."""
    shim = project1_shim_factory(aplay_exit_code=0, aplay_sleep_s=0.02, counter=8)
    snippet = textwrap.dedent(
        """
        import json
        import os
        import signal
        import time
        from pathlib import Path
        import brain

        argv_log = Path(os.environ["WALL_E_APLAY_ARGV_LOG"])
        proc = brain.play_sound("processing.wav", loop=True)
        assert proc is not None, "Expected Popen handle"
        try:
            deadline = time.monotonic() + 2.0
            count_before_kill = 0
            while time.monotonic() < deadline:
                if argv_log.is_file():
                    lines = [ln for ln in argv_log.read_text(encoding="utf-8").splitlines() if ln]
                    count_before_kill = len(lines)
                    if count_before_kill >= 2:
                        break
                time.sleep(0.02)
            assert count_before_kill >= 2, f"Expected >=2 loop iterations, got {count_before_kill}"
        finally:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            proc.wait(timeout=2.0)

        after_kill_lines = [
            ln for ln in argv_log.read_text(encoding="utf-8").splitlines() if ln
        ]
        count_immediately_after = len(after_kill_lines)
        time.sleep(0.15)
        later_lines = [
            ln for ln in argv_log.read_text(encoding="utf-8").splitlines() if ln
        ]
        count_after_quiet = len(later_lines)
        print(
            json.dumps(
                {
                    "count_before_kill": count_before_kill,
                    "count_immediately_after": count_immediately_after,
                    "count_after_quiet": count_after_quiet,
                }
            )
        )
        """
    )
    res = shim.run_python(
        snippet,
        env_overrides={"SPEAKER_HW": None},
    ).assert_ok("play_sound healthy loop + SIGTERM")
    data = res.json_stdout()
    assert data["count_before_kill"] >= 2
    assert data["count_after_quiet"] == data["count_immediately_after"]


# ---------------------------------------------------------------------------
# Project 1 Isolation & Immutable File Integrity
# ---------------------------------------------------------------------------


def test_project1_immutable_files_sha256_and_zero_repo_root_pollution(
    project1_shim_factory: Callable[..., Any],
    repo_root: Path,
) -> None:
    """All 9 immutable Project 1 files match baseline SHA-256 and repo root stays unpolluted."""
    for rel in IMMUTABLE_PROJECT1_FILES:
        target = repo_root / rel
        assert target.is_file(), f"Immutable Project 1 file missing: {target}"
        actual_sha = sha256_file(target)
        expected_sha = IMMUTABLE_PROJECT1_SHA256[rel]
        assert actual_sha == expected_sha, (
            f"Immutable Project 1 file modified: {rel}\n"
            f"  expected: {expected_sha}\n"
            f"  actual:   {actual_sha}"
        )

    repo_images_before = (repo_root / "images").exists()
    shim = project1_shim_factory(counter=9)
    shim.run_python("import brain; print(brain.IMAGES_DIR)").assert_ok("isolated brain import")

    assert (shim.workdir / "images").is_dir()
    assert (repo_root / "images").exists() == repo_images_before
