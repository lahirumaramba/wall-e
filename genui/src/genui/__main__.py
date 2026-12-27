"""Unified ``genui`` CLI: render, compile, validate, catalog, preview, daemon.

Exit codes: 0 success, 1 runtime/validation failure, 2 invalid usage.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from genui.config import DISPLAY_PROFILES, GenUIConfig, Mode
from genui.context import list_fixtures


class UsageError(Exception):
    """Invalid CLI usage or configuration (exit code 2)."""


def _mode_arg(value: str) -> Mode:
    try:
        return Mode.from_str(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _fixture_arg(value: str) -> str:
    if value not in list_fixtures():
        raise argparse.ArgumentTypeError(
            f"unknown fixture {value!r}; choose from: {', '.join(list_fixtures())}"
        )
    return value


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {value!r}") from None
    if n <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number of seconds, got {n}")
    return n


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"file not found: {value}")
    return path


def _display_arg(value: str) -> str:
    key = value.strip().lower()
    if key not in DISPLAY_PROFILES and key != "auto":
        raise argparse.ArgumentTypeError(
            f"unknown display {value!r}; choose from: {', '.join([*DISPLAY_PROFILES, 'auto'])}"
        )
    return key


def _add_display_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--display",
        type=_display_arg,
        help="Display profile (default: GENUI_DISPLAY_PROFILE or inky-7.3)",
    )
    p.add_argument(
        "--rotation", type=int, choices=(0, 180), help="Rotate output 180° for upside-down mounts"
    )
    p.add_argument(
        "--out", type=Path, help="Output directory (default: GENUI_OUT_DIR or genui_out)"
    )
    p.add_argument(
        "--debug-boxes", action="store_true", help="Also write a wireframe debug overlay"
    )


def _add_context_flags(p: argparse.ArgumentParser, *, default_mode: str = "auto") -> None:
    p.add_argument(
        "--mode",
        type=_mode_arg,
        default=Mode.from_str(default_mode),
        help=f"Screen mode: {', '.join(m.value for m in Mode)}",
    )
    p.add_argument(
        "--fixture",
        type=_fixture_arg,
        help=f"Use a built-in context fixture: {', '.join(list_fixtures())}",
    )
    p.add_argument(
        "--context-file", type=_existing_file, help="Local schedule/focus/commute JSON or .ics file"
    )
    p.add_argument(
        "--offline", action="store_true", help="No network: fixture context + deterministic layout"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="genui",
        description="Wall-E declarative generative UI for Spectra 6 e-ink displays.",
    )
    sub = parser.add_subparsers(
        dest="command", metavar="{render,compile,validate,catalog,preview,daemon}"
    )
    sub.required = True

    r = sub.add_parser("render", help="Gather context, let Gemini design a screen, and render it")
    _add_context_flags(r)
    r.add_argument("--prompt", help="Free-form request (best with --mode prompt)")
    r.add_argument("--audio", type=Path, help="16 kHz mono WAV with a spoken request")
    r.add_argument(
        "--agentic-tools",
        action="store_true",
        help="Let the model choose which context to read first",
    )
    _add_display_flags(r)
    r.add_argument(
        "--push-inky", action="store_true", help="Also refresh the Inky display (skips off-Pi)"
    )
    r.add_argument(
        "--require-inky",
        action="store_true",
        help="Fail (exit 1) if the Inky display can't be driven",
    )
    r.add_argument("--dry-run", action="store_true", help="Render only; never touch the display")
    r.add_argument("--json", action="store_true", help="Print a JSON summary to stdout")

    c = sub.add_parser("compile", help="Render a SurfaceDocument JSON file")
    c.add_argument("input_json", type=Path)
    _add_display_flags(c)
    c.add_argument("--push-inky", action="store_true")
    c.add_argument("--strict", action="store_true", help="Treat orphans and warnings as errors")
    c.add_argument("--json", action="store_true")

    v = sub.add_parser("validate", help="Validate a SurfaceDocument JSON file")
    v.add_argument("input_json", type=Path)
    v.add_argument("--strict", action="store_true")
    v.add_argument("--json", action="store_true")

    k = sub.add_parser("catalog", help="Export the component catalog / wire schema")
    k.add_argument(
        "--format", choices=("json-schema", "compact-schema", "markdown"), default="json-schema"
    )
    k.add_argument("--out", type=Path)

    p = sub.add_parser("preview", help="Interactive local web preview with virtual buttons")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    _add_context_flags(p)
    p.add_argument("--display", type=_display_arg)

    d = sub.add_parser("daemon", help="Autonomous refresh loop with physical buttons")
    _add_context_flags(d)
    d.add_argument(
        "--interval",
        type=_positive_int,
        default=30 * 60,
        help="Seconds between refreshes (min: GENUI_MIN_REFRESH_SECONDS)",
    )
    _add_display_flags(d)
    d.add_argument("--buttons", action="store_true", help="Enable Inky A/B/C/D buttons")
    d.add_argument("--sounds", action="store_true", help="Play Wall-E chimes")
    d.add_argument("--push-inky", action="store_true")
    d.add_argument("--agentic-tools", action="store_true")
    d.add_argument("--once", action="store_true", help="Run a single refresh and exit")
    return parser


def load_config(args: argparse.Namespace) -> GenUIConfig:
    try:
        config = GenUIConfig.from_env()
        updates: dict[str, Any] = {}
        if getattr(args, "display", None):
            updates["display_profile"] = args.display
        if getattr(args, "rotation", None) is not None:
            updates["rotation"] = args.rotation
        if getattr(args, "out", None) is not None:
            updates["out_dir"] = args.out
        if not updates:
            return config
        # Keep only explicitly-set fields so "was this configured?" checks still work.
        explicit = {k: getattr(config, k) for k in config.model_fields_set}
        return GenUIConfig(**{**explicit, **updates})
    except ValueError as exc:
        raise UsageError(f"invalid configuration: {exc}") from None


def _emit(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n")


def _read_json(path: Path) -> str:
    if not path.is_file():
        raise RuntimeError(f"file not found: {path}")
    return path.read_text(encoding="utf-8")


def cmd_render(args: argparse.Namespace) -> int:
    from genui import runtime
    from genui.agent.synthesizer import AudioInputError
    from genui.hardware.inky_driver import InkyHardwareBackend, InkyUnavailableError

    config = load_config(args)
    will_push = args.push_inky and not args.dry_run
    inky = (
        InkyHardwareBackend(
            config.min_refresh_seconds,
            require_inky=args.require_inky,
            partial_refresh=config.partial_refresh,
            full_refresh_every=config.full_refresh_every,
        )
        if will_push
        else None
    )
    hw_res = (
        inky.detect_resolution() if inky is not None and config.display_profile == "auto" else None
    )
    profile = config.resolve_display_profile(hw_resolution=hw_res)
    try:
        outcome = runtime.generate(
            config,
            args.mode,
            profile,
            prompt=args.prompt,
            audio=args.audio,
            fixture=args.fixture,
            context_file=args.context_file,
            offline=args.offline,
            agentic_tools=args.agentic_tools,
            rotation=config.rotation,
            debug_boxes=args.debug_boxes,
        )
    except AudioInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        runtime.publish(
            outcome,
            out_dir=config.out_dir,
            push_inky=will_push,
            require_inky=args.require_inky,
            min_refresh_seconds=config.min_refresh_seconds,
            partial_refresh=config.partial_refresh,
            full_refresh_every=config.full_refresh_every,
            inky=inky,
        )
    except InkyUnavailableError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    summary = outcome.summary(config.out_dir)
    if args.dry_run:
        summary["push"] = {"pushed": False, "backend": "none", "skipped_reason": "dry run"}
    if args.json:
        _emit(summary)
    else:
        print(f"[{summary['source']}] {summary['title']} ({summary['mode']}) -> {config.out_dir}")
        for w in summary["warnings"]:
            print(f"  warning: {w}", file=sys.stderr)
    return 0


def cmd_compile(args: argparse.Namespace) -> int:
    from genui import runtime
    from genui.hardware.inky_driver import InkyHardwareBackend
    from genui.schema.validator import validate_document

    config = load_config(args)
    report = validate_document(_read_json(args.input_json), strict=args.strict)
    if not report.valid or report.document is None:
        for e in report.errors:
            print(f"error: {e.path}: {e.message}", file=sys.stderr)
        return 1
    inky = (
        InkyHardwareBackend(
            config.min_refresh_seconds,
            partial_refresh=config.partial_refresh,
            full_refresh_every=config.full_refresh_every,
        )
        if args.push_inky
        else None
    )
    hw_res = (
        inky.detect_resolution() if inky is not None and config.display_profile == "auto" else None
    )
    profile = config.resolve_display_profile(hw_resolution=hw_res)
    frame = runtime.paint(
        report.document, profile, rotation=config.rotation, debug_boxes=args.debug_boxes
    )
    outcome = runtime.RenderOutcome(document=report.document, frame=frame)
    runtime.publish(
        outcome,
        out_dir=config.out_dir,
        push_inky=args.push_inky,
        min_refresh_seconds=config.min_refresh_seconds,
        partial_refresh=config.partial_refresh,
        full_refresh_every=config.full_refresh_every,
        inky=inky,
    )
    summary = outcome.summary(config.out_dir)
    if args.json:
        _emit(summary)
    else:
        print(f"compiled {args.input_json} -> {config.out_dir}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    from genui.schema.validator import validate_document

    report = validate_document(_read_json(args.input_json), strict=args.strict)
    if args.json:
        _emit(report.model_dump(mode="json", exclude={"document"}))
    else:
        print("valid" if report.valid else "invalid")
        for issue in [*report.errors, *report.warnings]:
            print(f"  {issue.severity}: {issue.path}: {issue.message}")
    return 0 if report.valid else 1


def cmd_catalog(args: argparse.Namespace) -> int:
    from genui.schema.wire_schema import export_catalog_markdown, export_wire_json_schema

    if args.format == "markdown":
        text = export_catalog_markdown()
    else:
        text = json.dumps(
            export_wire_json_schema(compact=args.format == "compact-schema"), indent=2
        )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    from genui.server.preview_server import serve

    config = load_config(args)
    return serve(
        config,
        host=args.host,
        port=args.port,
        mode=args.mode,
        fixture=args.fixture,
        offline=args.offline,
        context_file=args.context_file,
    )


def cmd_daemon(args: argparse.Namespace) -> int:
    from genui.daemon import run_daemon

    config = load_config(args)
    if args.interval < config.min_refresh_seconds:
        print(
            f"warning: --interval {args.interval}s is below the "
            f"{config.min_refresh_seconds}s e-ink "
            "safety floor; using the floor",
            file=sys.stderr,
        )
    return run_daemon(config, args)


COMMANDS = {
    "render": cmd_render,
    "compile": cmd_compile,
    "validate": cmd_validate,
    "catalog": cmd_catalog,
    "preview": cmd_preview,
    "daemon": cmd_daemon,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except UsageError as exc:
        print(f"genui: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # last-resort: clean message, no traceback on the device
        print(f"genui: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
