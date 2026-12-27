"""Shared render pipeline used by the CLI, preview server, and daemon."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from genui.agent.synthesizer import SynthesisResult, synthesize_ui
from genui.config import DisplayProfile, GenUIConfig, Mode
from genui.context import gather_context
from genui.context.models import ContextBundle
from genui.hardware.inky_driver import (
    DisplayPushResult,
    FileSimulatorBackend,
    InkyHardwareBackend,
)
from genui.renderer.layout import solve_layout
from genui.renderer.painter import RenderedFrame, render_surface
from genui.schema.catalog import SurfaceDocument


@dataclass
class RenderOutcome:
    document: SurfaceDocument
    frame: RenderedFrame
    synthesis: SynthesisResult | None = None
    context: ContextBundle | None = None
    pushes: list[DisplayPushResult] = field(default_factory=list)

    def summary(self, out_dir: Path | None) -> dict[str, Any]:
        syn = self.synthesis
        sim = next((p for p in self.pushes if p.backend == "file_simulator"), None)
        inky = next((p for p in self.pushes if p.backend == "inky"), None)
        warnings = list(syn.warnings) if syn else []
        if self.context is not None:
            warnings.extend(self.context.provider_warnings)
        return {
            "mode": self.document.mode.value,
            "title": self.document.title,
            "source": syn.source if syn else "compiled",
            "model_id": syn.model_id if syn else None,
            "repair_attempts": syn.repair_attempts if syn else 0,
            "tool_calls": syn.tool_calls if syn else [],
            "latency_ms": syn.latency_ms if syn else 0,
            "warnings": warnings,
            "out_dir": str(out_dir) if out_dir else None,
            "artifacts": sim.artifacts if sim else {},
            "push": inky.model_dump() if inky else {"pushed": False, "backend": "none"},
            "fixture": self.context.fixture_name if self.context else None,
            "trace": {
                "profile": self.frame.trace.profile,
                "node_count": self.frame.trace.node_count,
                "truncated_count": self.frame.trace.truncated_count,
                "utilization_pct": self.frame.trace.utilization_pct,
            },
        }


def _rotate(frame: RenderedFrame, rotation: int) -> RenderedFrame:
    if rotation != 180:
        return frame
    flip = Image.Transpose.ROTATE_180
    return RenderedFrame(
        hw_image=frame.hw_image.transpose(flip),
        preview_image=frame.preview_image.transpose(flip),
        debug_image=frame.debug_image.transpose(flip) if frame.debug_image is not None else None,
        trace=frame.trace,
    )


def paint(
    doc: SurfaceDocument, profile: DisplayProfile, *, rotation: int = 0, debug_boxes: bool = False
) -> RenderedFrame:
    layout = solve_layout(doc, profile)
    return _rotate(render_surface(doc, layout, profile, debug_boxes=debug_boxes), rotation)


def publish(
    outcome: RenderOutcome,
    *,
    out_dir: Path | None,
    push_inky: bool = False,
    require_inky: bool = False,
    min_refresh_seconds: int = 60,
    partial_refresh: bool = True,
    full_refresh_every: int = 10,
    force_full: bool = False,
    inky: InkyHardwareBackend | None = None,
) -> RenderOutcome:
    if out_dir is not None:
        outcome.pushes.append(FileSimulatorBackend(out_dir).push(outcome.frame, outcome.document))
    if push_inky:
        backend = inky or InkyHardwareBackend(
            min_refresh_seconds,
            require_inky=require_inky,
            partial_refresh=partial_refresh,
            full_refresh_every=full_refresh_every,
        )
        outcome.pushes.append(backend.push(outcome.frame, outcome.document, force_full=force_full))
    return outcome


_TEMP_FIELDS = ("temperature", "feels_like", "temp_high", "temp_low", "temp_max", "temp_min")
_WIND_FIELDS = ("wind_speed", "wind_gusts", "wind_speed_max")


def _convert_units(data: dict[str, Any], to_imperial: bool) -> dict[str, Any]:
    out = dict(data)
    for key in _TEMP_FIELDS:
        if isinstance(out.get(key), (int, float)):
            v = out[key]
            out[key] = round(v * 9 / 5 + 32 if to_imperial else (v - 32) * 5 / 9, 1)
    for key in _WIND_FIELDS:
        if isinstance(out.get(key), (int, float)):
            v = out[key]
            out[key] = round(v / 1.609344 if to_imperial else v * 1.609344, 1)
    return out


def localize_fixture(ctx: Any, config: GenUIConfig) -> Any:
    """Apply an explicitly configured location/units to canned fixture weather."""
    weather = getattr(ctx, "weather", None)
    if weather is None:
        return ctx
    explicit = config.model_fields_set
    data = weather.model_dump()
    changed = False
    if "location" in explicit and config.location and config.location != weather.location:
        data["location"] = config.location
        changed = True
    if "units" in explicit and config.units != weather.units:
        imperial = config.units == "imperial"
        data = _convert_units(data, imperial)
        data["hourly"] = [_convert_units(h, imperial) for h in data.get("hourly", [])]
        data["daily"] = [_convert_units(d, imperial) for d in data.get("daily", [])]
        data["units"] = config.units
        changed = True
    if not changed:
        return ctx
    return ctx.model_copy(update={"weather": type(weather).model_validate(data)})


def generate(
    config: GenUIConfig,
    mode: Mode,
    profile: DisplayProfile,
    *,
    prompt: str | None = None,
    audio: Path | None = None,
    fixture: str | None = None,
    context_file: Path | None = None,
    offline: bool = False,
    agentic_tools: bool = False,
    rotation: int = 0,
    debug_boxes: bool = False,
    style_override: str | None = None,
) -> RenderOutcome:
    """Gather context, synthesize a document, and paint it (no side effects)."""
    ctx = gather_context(mode, config, fixture=fixture, context_file=context_file, offline=offline)
    if fixture is not None or offline:
        ctx = localize_fixture(ctx, config)
    syn = synthesize_ui(
        ctx,
        mode,
        profile,
        config,
        user_prompt=prompt,
        audio_path=audio,
        offline=offline,
        agentic_tools=agentic_tools,
    )
    doc = syn.document
    if style_override and doc.theme.style != style_override:
        doc = doc.model_copy(
            update={"theme": doc.theme.model_copy(update={"style": style_override})}
        )
        syn = syn.model_copy(update={"document": doc})
    frame = paint(doc, profile, rotation=rotation, debug_boxes=debug_boxes)
    return RenderOutcome(document=doc, frame=frame, synthesis=syn, context=ctx)
