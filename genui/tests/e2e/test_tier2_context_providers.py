"""Tier 2 opaque-box E2E boundary & corner-case tests for Context Providers (F05-F08).

Covers fault tolerance, sanitization, isolation, and error-handling edge cases for:
- F05: Blocked network degradation, fresh/corrupt cache resilience, empty/unreachable locations.
- F06: Missing/malformed JSON & .ics context files and unset GENUI_CONTEXT_FILE.
- F07: Dirty HTML/<script> stripping & length capping, broken XML / HTTP 500 / slow feed isolation.
- F08: Unknown fixture exit code 2 + valid list, fixture precedence, and offline zero-network trap.

Strictly opaque-box: ZERO imports of ``genui`` or ``genui.*``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ALL_FIXTURES,
    CLIResult,
    assert_valid_render_artifacts,
    sha256_file,
)

pytestmark = pytest.mark.tier2

_RSS_KEYWORDS: tuple[str, ...] = (
    "spectra 6 e-ink",
    "raspberry pi zero 2w",
    "open-meteo releases",
    "solar powered desk",
)

_ATOM_KEYWORDS: tuple[str, ...] = (
    "europa clipper",
    "deep-space optical",
    "autonomous rover",
)


def _collect_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for val in obj.values():
            out.extend(_collect_strings(val))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_collect_strings(item))
    return out


def _doc_text(doc: dict[str, Any]) -> str:
    return "\n".join(_collect_strings(doc))


def _blocked_all_proxy_env(
    closed_loopback_proxy: str,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = {
        "HTTP_PROXY": closed_loopback_proxy,
        "HTTPS_PROXY": closed_loopback_proxy,
        "http_proxy": closed_loopback_proxy,
        "https_proxy": closed_loopback_proxy,
        "ALL_PROXY": closed_loopback_proxy,
        "all_proxy": closed_loopback_proxy,
        "NO_PROXY": "",
        "no_proxy": "",
    }
    if extra:
        env.update(extra)
    return env


def _local_feed_env(feeds_csv: str, closed_loopback_proxy: str) -> dict[str, str]:
    return {
        "GENUI_FEEDS": feeds_csv,
        "HTTP_PROXY": closed_loopback_proxy,
        "HTTPS_PROXY": closed_loopback_proxy,
        "http_proxy": closed_loopback_proxy,
        "https_proxy": closed_loopback_proxy,
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }


def _assert_no_traceback(res: CLIResult) -> None:
    combined = (res.stdout + "\n" + res.stderr).lower()
    assert "traceback (most recent call last)" not in combined, (
        f"Unexpected Python traceback in CLI output:\n{res.stderr}"
    )


# ---------------------------------------------------------------------------
# F05: Weather Network Outage, Cache & Location Edge Cases
# ---------------------------------------------------------------------------


def test_f05_blocked_network_without_offline_degrades_gracefully(
    cli_runner: Callable[..., CLIResult],
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "blocked_net"
    res = cli_runner(
        ["render", "--mode", "weather", "--out", str(out_dir)],
        env_overrides=_blocked_all_proxy_env(closed_loopback_proxy),
    )
    res.assert_ok("weather render under blocked network without --offline")
    _assert_no_traceback(res)
    doc = assert_valid_render_artifacts(out_dir)["document"]
    assert doc["mode"] == "weather"


def test_f05_isolated_nonexistent_cache_dir_resilience(
    cli_runner: Callable[..., CLIResult],
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    fresh_cache = tmp_path / "fresh" / "nested" / "cache"
    out_dir = tmp_path / "fresh_cache_out"
    res = cli_runner(
        ["render", "--mode", "weather", "--out", str(out_dir)],
        env_overrides=_blocked_all_proxy_env(
            closed_loopback_proxy,
            extra={"GENUI_CACHE_DIR": str(fresh_cache)},
        ),
    )
    res.assert_ok("weather render with nonexistent nested GENUI_CACHE_DIR")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


def test_f05_corrupt_cache_file_resilience(
    cli_runner: Callable[..., CLIResult],
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "corrupt_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    # Seed multiple corrupt cache JSON artifacts so any cache filename scheme encounters corruption
    for fname in ("weather_corrupt.json", "weather.json", "open_meteo.json", "geocode.json"):
        (cache_dir / fname).write_text("{not valid json!!!", encoding="utf-8")

    out_dir = tmp_path / "corrupt_cache_out"
    res = cli_runner(
        ["render", "--mode", "weather", "--out", str(out_dir)],
        env_overrides=_blocked_all_proxy_env(
            closed_loopback_proxy,
            extra={"GENUI_CACHE_DIR": str(cache_dir)},
        ),
    )
    res.assert_ok("weather render with corrupt cache files")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


def test_f05_empty_genui_location_non_crash(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "empty_location"
    res = cli_runner(
        ["render", "--mode", "weather", "--offline", "--out", str(out_dir)],
        env_overrides={"GENUI_LOCATION": ""},
    )
    res.assert_ok("weather render with empty GENUI_LOCATION")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


def test_f05_unreachable_genui_location_non_crash(
    cli_runner: Callable[..., CLIResult],
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "unreachable_location"
    res = cli_runner(
        ["render", "--mode", "weather", "--out", str(out_dir)],
        env_overrides=_blocked_all_proxy_env(
            closed_loopback_proxy,
            extra={"GENUI_LOCATION": "NonexistentCityZZZ99999"},
        ),
    )
    res.assert_ok("weather render with unreachable GENUI_LOCATION")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


# ---------------------------------------------------------------------------
# F06: Local Schedule / Context File Edge Cases
# ---------------------------------------------------------------------------


def test_f06_missing_explicit_context_file_clean_error(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    missing_path = tmp_path / "does_not_exist_schedule.ics"
    out_dir = tmp_path / "missing_ctx_out"
    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--offline",
            "--context-file",
            str(missing_path),
            "--out",
            str(out_dir),
        ]
    )
    res.assert_exit((1, 2), "missing explicit --context-file")
    _assert_no_traceback(res)
    assert (res.stderr + res.stdout).strip(), "Expected diagnostic output for missing context file"


def test_f06_malformed_json_context_file_no_traceback(
    cli_runner: Callable[..., CLIResult],
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    bad_json = context_file_factory.malformed_json()
    out_dir = tmp_path / "malformed_json_out"
    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--offline",
            "--context-file",
            str(bad_json),
            "--out",
            str(out_dir),
        ]
    )
    res.assert_exit((0, 1), "malformed JSON --context-file")
    _assert_no_traceback(res)
    if res.returncode == 1:
        assert (res.stderr + res.stdout).strip(), "Expected error diagnostic on exit 1"
    else:
        assert_valid_render_artifacts(out_dir)


def test_f06_malformed_ics_context_file_no_traceback(
    cli_runner: Callable[..., CLIResult],
    context_file_factory: Any,
    tmp_path: Path,
) -> None:
    bad_ics = context_file_factory.malformed_ics()
    out_dir = tmp_path / "malformed_ics_out"
    res = cli_runner(
        [
            "render",
            "--mode",
            "morning_brief",
            "--offline",
            "--context-file",
            str(bad_ics),
            "--out",
            str(out_dir),
        ]
    )
    res.assert_exit((0, 1), "malformed .ics --context-file")
    _assert_no_traceback(res)
    if res.returncode == 1:
        assert (res.stderr + res.stdout).strip(), "Expected error diagnostic on exit 1"
    else:
        assert_valid_render_artifacts(out_dir)


def test_f06_unset_optional_context_file_renders_cleanly(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "unset_ctx_file"
    res = cli_runner(
        ["render", "--mode", "morning_brief", "--offline", "--out", str(out_dir)],
        env_overrides={"GENUI_CONTEXT_FILE": ""},
    )
    res.assert_ok("morning_brief with empty optional GENUI_CONTEXT_FILE")
    _assert_no_traceback(res)
    assert_valid_render_artifacts(out_dir)


# ---------------------------------------------------------------------------
# F07: Feed Sanitization, Length Capping, Fault & Timeout Isolation
# ---------------------------------------------------------------------------


def test_f07_dirty_xml_strips_html_script_and_caps_length(
    cli_runner: Callable[..., CLIResult],
    local_feed_server: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "dirty_xml"
    res = cli_runner(
        ["render", "--mode", "paperzine", "--out", str(out_dir)],
        env_overrides=_local_feed_env(local_feed_server.url("/dirty.xml"), closed_loopback_proxy),
    )
    res.assert_ok("paperzine with dirty HTML/script RSS feed")
    _assert_no_traceback(res)
    doc = assert_valid_render_artifacts(out_dir)["document"]

    raw_doc_lower = json.dumps(doc).lower()
    for forbidden_tag in ("<script", "</script>", "<b>", "</b>"):
        assert forbidden_tag not in raw_doc_lower, (
            f"Raw HTML/script markup {forbidden_tag!r} leaked into ui_document.json"
        )

    strings = _collect_strings(doc)
    lower_joined = "\n".join(strings).lower()
    assert any(tok in lower_joined for tok in ("breaking", "long headline", "e-ink typography")), (
        "Expected sanitized text from /dirty.xml to be preserved rather than dropped"
    )

    matching_headlines = [
        s
        for s in strings
        if any(tok in s.lower() for tok in ("breaking", "long headline", "sanitization"))
    ]
    assert matching_headlines, "Expected at least one sanitized headline string from /dirty.xml"
    for headline in matching_headlines:
        assert len(headline) <= 200, (
            f"Expected dirty feed headline length <= 200 chars, got {len(headline)}: {headline!r}"
        )


def test_f07_fault_isolation_broken_xml_with_valid_rss(
    cli_runner: Callable[..., CLIResult],
    local_feed_server: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "broken_plus_rss"
    feeds_csv = f"{local_feed_server.url('/broken.xml')},{local_feed_server.url('/rss.xml')}"
    res = cli_runner(
        ["render", "--mode", "paperzine", "--out", str(out_dir)],
        env_overrides=_local_feed_env(feeds_csv, closed_loopback_proxy),
    )
    res.assert_ok("paperzine with /broken.xml + /rss.xml")
    _assert_no_traceback(res)
    doc = assert_valid_render_artifacts(out_dir)["document"]
    text_lower = _doc_text(doc).lower()
    assert any(kw in text_lower for kw in _RSS_KEYWORDS), (
        "Expected healthy /rss.xml feed items to survive broken sibling /broken.xml"
    )


def test_f07_fault_isolation_http_500_with_valid_atom(
    cli_runner: Callable[..., CLIResult],
    local_feed_server: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "error_plus_atom"
    feeds_csv = f"{local_feed_server.url('/error.xml')},{local_feed_server.url('/atom.xml')}"
    res = cli_runner(
        ["render", "--mode", "paperzine", "--out", str(out_dir)],
        env_overrides=_local_feed_env(feeds_csv, closed_loopback_proxy),
    )
    res.assert_ok("paperzine with HTTP 500 /error.xml + /atom.xml")
    _assert_no_traceback(res)
    doc = assert_valid_render_artifacts(out_dir)["document"]
    text_lower = _doc_text(doc).lower()
    assert any(kw in text_lower for kw in _ATOM_KEYWORDS), (
        "Expected healthy /atom.xml entries to survive HTTP 500 sibling /error.xml"
    )


def test_f07_slow_xml_timeout_isolation_does_not_hang(
    cli_runner: Callable[..., CLIResult],
    local_feed_server: Any,
    closed_loopback_proxy: str,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "slow_plus_atom"
    feeds_csv = f"{local_feed_server.url('/slow.xml')},{local_feed_server.url('/atom.xml')}"
    res = cli_runner(
        ["render", "--mode", "paperzine", "--out", str(out_dir)],
        env_overrides=_local_feed_env(feeds_csv, closed_loopback_proxy),
        timeout=15.0,
    )
    res.assert_ok("paperzine with /slow.xml (8s delay) + /atom.xml")
    _assert_no_traceback(res)
    assert res.duration_s < 8.0, (
        f"Feed timeout did not trigger before 8.0s stall (duration={res.duration_s:.2f}s)"
    )
    doc = assert_valid_render_artifacts(out_dir)["document"]
    text_lower = _doc_text(doc).lower()
    assert any(kw in text_lower for kw in _ATOM_KEYWORDS), (
        "Expected /atom.xml entries to survive stalled /slow.xml sibling"
    )


# ---------------------------------------------------------------------------
# F08: Unknown Fixture, Fixture Precedence & Zero-Connection Offline Trap
# ---------------------------------------------------------------------------


def test_f08_unknown_fixture_exits_2_listing_valid_fixtures(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "unknown_fixture"
    res = cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "nonexistent_xyz",
            "--offline",
            "--out",
            str(out_dir),
        ]
    )
    res.assert_exit(2, "unknown --fixture nonexistent_xyz")
    _assert_no_traceback(res)
    combined_lower = (res.stdout + "\n" + res.stderr).lower()
    missing = [name for name in ALL_FIXTURES if name not in combined_lower]
    assert not missing, (
        f"Expected error output to list all 6 valid fixtures; missing {missing} "
        f"in:\n{res.stderr}\n{res.stdout}"
    )


def test_f08_fixture_precedence_over_default_context(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    out_default = tmp_path / "default_ctx"
    out_fixture = tmp_path / "fixture_ctx"

    cli_runner(
        ["render", "--mode", "weather", "--offline", "--out", str(out_default)],
        env_overrides={"GENUI_LOCATION": "Reykjavik"},
    ).assert_ok("default offline weather with GENUI_LOCATION=Reykjavik")
    cli_runner(
        [
            "render",
            "--mode",
            "weather",
            "--fixture",
            "weather_storm",
            "--offline",
            "--out",
            str(out_fixture),
        ],
        env_overrides={"GENUI_LOCATION": "Reykjavik"},
    ).assert_ok("weather_storm fixture overriding default context")

    art_default = assert_valid_render_artifacts(out_default)
    art_fixture = assert_valid_render_artifacts(out_fixture)

    assert art_fixture["document"] != art_default["document"], (
        "Explicit --fixture weather_storm must take precedence over default context"
    )
    assert sha256_file(out_fixture / "frame_hw.png") != sha256_file(out_default / "frame_hw.png")


def test_f08_offline_never_attempts_network_connections(
    cli_runner: Callable[..., CLIResult],
    tmp_path: Path,
) -> None:
    hits: list[str] = []
    hits_lock = threading.Lock()

    class _TrapHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _record(self, method: str) -> None:
            with hits_lock:
                hits.append(f"{method} {self.path}")
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            self._record("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._record("POST")

        def do_CONNECT(self) -> None:  # noqa: N802
            self._record("CONNECT")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TrapHandler)
    port = int(server.server_address[1])
    trap_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        trap_env = {
            "GENUI_FEEDS": f"{trap_url}/rss.xml",
            "HTTP_PROXY": trap_url,
            "HTTPS_PROXY": trap_url,
            "http_proxy": trap_url,
            "https_proxy": trap_url,
            "ALL_PROXY": trap_url,
            "all_proxy": trap_url,
            "NO_PROXY": "",
            "no_proxy": "",
        }
        out_paper = tmp_path / "offline_trap_paperzine"
        out_weather = tmp_path / "offline_trap_weather"

        res_paper = cli_runner(
            ["render", "--mode", "paperzine", "--offline", "--out", str(out_paper)],
            env_overrides=trap_env,
        )
        res_paper.assert_ok("paperzine --offline against trap server")
        _assert_no_traceback(res_paper)
        assert_valid_render_artifacts(out_paper)

        res_weather = cli_runner(
            [
                "render",
                "--mode",
                "weather",
                "--fixture",
                "weather_sunny",
                "--offline",
                "--out",
                str(out_weather),
            ],
            env_overrides=trap_env,
        )
        res_weather.assert_ok("weather --fixture --offline against trap server")
        _assert_no_traceback(res_weather)
        assert_valid_render_artifacts(out_weather)

        with hits_lock:
            recorded = list(hits)
        assert recorded == [], (
            f"--offline MUST make zero network requests, but trap server received: {recorded}"
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)
