"""Generate -> Validate -> Layout dry-run -> Repair (<=2) -> Deterministic fallback."""

from __future__ import annotations

import json
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from genui.agent import prompts, tools
from genui.agent.fallback import compose_fallback, resolve_auto_mode
from genui.agent.gemini_client import GeminiClient, GeminiError, resolve_api_key
from genui.config import DisplayProfile, GenUIConfig, Mode
from genui.context.models import ContextBundle
from genui.renderer.layout import LayoutResult, solve_layout
from genui.schema.catalog import SurfaceDocument
from genui.schema.validator import validate_document
from genui.schema.wire_schema import export_wire_json_schema

MAX_REPAIRS = 2
MAX_AUDIO_BYTES = 8 * 1024 * 1024


class AudioInputError(ValueError):
    """Raised when ``--audio`` points at a missing, empty, or non-WAV file."""


class SynthesisResult(BaseModel):
    document: SurfaceDocument
    source: Literal["llm", "llm_repaired", "fallback_deterministic"]
    repair_attempts: int = 0
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    model_id: str | None = None
    latency_ms: int = 0
    warnings: list[str] = Field(default_factory=list)


def check_audio(path: Path) -> None:
    """Validate a WAV prompt file up-front so failures are clean, not tracebacks."""
    if not path.is_file():
        raise AudioInputError(f"audio file not found: {path}")
    size = path.stat().st_size
    if size == 0:
        raise AudioInputError(f"audio file is empty: {path}")
    if size > MAX_AUDIO_BYTES:
        raise AudioInputError(f"audio file too large (>{MAX_AUDIO_BYTES // 1_048_576} MiB): {path}")
    try:
        with wave.open(str(path), "rb") as wav:
            if wav.getnframes() <= 0:
                raise AudioInputError(f"audio file has no samples: {path}")
    except (wave.Error, EOFError) as exc:
        raise AudioInputError(f"not a valid WAV file ({exc}): {path}") from None


def _inflate_compact(raw: Any) -> Any:
    """Expand the compact wire form (``props_json`` strings) into full components."""
    if not isinstance(raw, dict) or not isinstance(raw.get("components"), list):
        return raw
    out = dict(raw)
    comps = []
    for comp in raw["components"]:
        if isinstance(comp, dict) and isinstance(comp.get("props_json"), str):
            try:
                props = json.loads(comp["props_json"])
            except json.JSONDecodeError:
                props = {}
            merged = {k: v for k, v in comp.items() if k != "props_json"}
            if isinstance(props, dict):
                merged.update({k: v for k, v in props.items() if k not in ("id", "type")})
            comps.append(merged)
        else:
            comps.append(comp)
    out["components"] = comps
    return out


def _review(
    raw: Any,
    mode: Mode,
    profile: DisplayProfile,
    layout_fn: Callable[[SurfaceDocument, DisplayProfile], LayoutResult],
) -> tuple[SurfaceDocument | None, list[str]]:
    """Validate + lay out a candidate; return (doc, problems)."""
    if isinstance(raw, dict) and mode is not Mode.AUTO:
        raw = {**raw, "mode": mode.value}
    report = validate_document(_inflate_compact(raw), strict=True)
    if not report.valid or report.document is None:
        return None, [
            f"{e.path}: {e.message}" + (f" ({e.hint})" if e.hint else "") for e in report.errors
        ]
    doc = report.document
    try:
        layout = layout_fn(doc, profile)
    except Exception as exc:  # layout must never crash the pipeline
        return None, [f"layout failed: {exc}"]
    problems = [
        f"{w.node_id}: {w.message}"
        for w in layout.trace.warnings
        if w.kind in ("overflow", "collapsed", "too_small")
    ]
    if layout.trace.truncated_count > 3:
        problems.append(
            f"{layout.trace.truncated_count} components had text truncated; "
            "use shorter copy or fewer items"
        )
    return (doc, []) if not problems else (doc, problems)


def synthesize_ui(
    ctx: ContextBundle,
    mode: Mode,
    profile: DisplayProfile,
    config: GenUIConfig,
    user_prompt: str | None = None,
    audio_path: Path | None = None,
    offline: bool = False,
    agentic_tools: bool = False,
    layout_fn: Callable[[SurfaceDocument, DisplayProfile], LayoutResult] | None = None,
    *,
    api_key: str | None = None,
    client: GeminiClient | None = None,
) -> SynthesisResult:
    """Produce a validated ``SurfaceDocument`` for ``mode``; never raises for model errors."""
    started = time.monotonic()
    layout_fn = layout_fn or solve_layout
    if audio_path is not None:
        check_audio(audio_path)
    warnings: list[str] = []
    tool_calls: list[dict[str, Any]] = []

    def _fallback(reason: str | None) -> SynthesisResult:
        if reason:
            warnings.append(reason)
        doc = compose_fallback(ctx, mode, user_prompt, from_audio=audio_path is not None)
        if mode is Mode.AUTO:
            chosen, why = resolve_auto_mode(ctx)
            tool_calls.append({"tool": "auto_mode_heuristic", "mode": chosen.value, "reason": why})
        return SynthesisResult(
            document=doc,
            source="fallback_deterministic",
            tool_calls=tool_calls,
            model_id=None,
            latency_ms=int((time.monotonic() - started) * 1000),
            warnings=warnings,
        )

    if offline:
        return _fallback(None)
    if client is None:
        key = api_key or resolve_api_key()
        if not key:
            return _fallback("GEMINI_API_KEY not set; using deterministic layout")
        client = GeminiClient(
            api_key=key, model_id=config.model_id, thinking_level=config.thinking_level
        )

    target_mode = mode
    sections: list[str] | None = None
    try:
        if agentic_tools:
            plan_raw = client.generate_json(
                prompts.build_system_prompt(profile),
                tools.plan_prompt(ctx, mode, user_prompt),
                tools.PLAN_SCHEMA,
                audio_path=audio_path,
            )
            target_mode, sections, intent = tools.sanitize_plan(plan_raw, ctx, mode)
            tool_calls.append({"tool": "plan", "mode": target_mode.value, "intent": intent})
            tool_calls.extend({"tool": f"get_{s}"} for s in sections)

        system = prompts.build_system_prompt(profile)
        base_prompt = prompts.build_user_prompt(
            ctx, target_mode, user_prompt, sections=sections, has_audio=audio_path is not None
        )
        schema = export_wire_json_schema()
        prompt = base_prompt
        problems: list[str] = []
        for attempt in range(MAX_REPAIRS + 1):
            try:
                raw = client.generate_json(system, prompt, schema, audio_path=audio_path)
            except GeminiError as exc:
                if attempt == 0 and str(exc).startswith("HTTP 400") and schema is not None:
                    schema = export_wire_json_schema(compact=True)  # grammar too complex
                    warnings.append("full schema rejected; retrying with compact schema")
                    raw = client.generate_json(system, prompt, schema, audio_path=audio_path)
                else:
                    raise
            doc, problems = _review(raw, target_mode, profile, layout_fn)
            if doc is not None and not problems:
                return SynthesisResult(
                    document=doc,
                    source="llm" if attempt == 0 else "llm_repaired",
                    repair_attempts=attempt,
                    tool_calls=tool_calls,
                    model_id=config.model_id,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    warnings=warnings,
                )
            previous = json.dumps(raw, ensure_ascii=False)[:6000]
            prompt = (
                f"{base_prompt}\n\nPREVIOUS ATTEMPT:\n{previous}\n\n"
                f"{prompts.build_repair_prompt(problems)}"
            )
        return _fallback(
            f"model output failed validation after {MAX_REPAIRS} repairs: {problems[:3]}"
        )
    except GeminiError as exc:
        return _fallback(f"Gemini unavailable ({exc}); using deterministic layout")
    except Exception as exc:  # defensive: model/plan surprises must not crash the device
        return _fallback(f"synthesis error ({type(exc).__name__}); using deterministic layout")
