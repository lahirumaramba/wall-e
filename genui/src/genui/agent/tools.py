"""Agentic context selection: the model inspects a context index and requests
only the read-only context sections it needs before designing the screen.

This keeps prompts small on slow links and makes the agent's reasoning visible
(``SynthesisResult.tool_calls``). It reuses structured output so it works with
any model that supports JSON schemas.
"""

from __future__ import annotations

from typing import Any

from genui.config import Mode
from genui.context.models import ContextBundle

CONTEXT_TOOLS: dict[str, str] = {
    "weather": "Current conditions, alerts, hourly and daily forecast.",
    "schedule": "Today's calendar events and free blocks.",
    "focus": "Active focus/pomodoro session, tasks and mantra.",
    "headlines": "Recent RSS/Atom headlines with summaries and URLs.",
    "commute": "Commute plan, legs, delays, advisories, gear checklist.",
    "system": "Device telemetry, local time/date labels, daylight progress.",
    "notes": "Free-form user notes.",
}

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "description": "One sentence: what screen you plan to build and why.",
        },
        "mode": {"type": "string", "enum": [m.value for m in Mode if m is not Mode.AUTO]},
        "sections": {"type": "array", "items": {"type": "string", "enum": list(CONTEXT_TOOLS)}},
    },
    "required": ["intent", "mode", "sections"],
}


def context_index(ctx: ContextBundle) -> str:
    """Return a terse inventory of what each context tool would return."""
    lines = [f"time={ctx.timestamp_iso} location={ctx.location}"]
    sizes = {
        "weather": f"{ctx.weather.condition}, alert={bool(ctx.weather.alert)}"
        if ctx.weather
        else None,
        "schedule": f"{len(ctx.schedule.events)} events" if ctx.schedule else None,
        "focus": f"active={ctx.focus.active}, {len(ctx.focus.tasks)} tasks" if ctx.focus else None,
        "headlines": f"{len(ctx.headlines)} stories" if ctx.headlines else None,
        "commute": f"status={ctx.commute.status}, delay={ctx.commute.delay_minutes}m"
        if ctx.commute
        else None,
        "system": ctx.system.day_period if ctx.system else None,
        "notes": f"{len(ctx.notes)} notes" if ctx.notes else None,
    }
    for name, desc in CONTEXT_TOOLS.items():
        lines.append(f"- {name}: {desc} [{sizes[name] or 'unavailable'}]")
    return "\n".join(lines)


def plan_prompt(ctx: ContextBundle, mode: Mode, user_prompt: str | None) -> str:
    ask = f"\nUSER REQUEST: {user_prompt.strip()[:500]}" if user_prompt else ""
    lock = "" if mode is Mode.AUTO else f"\nThe mode is fixed to '{mode.value}'."
    return (
        "Before designing, decide which read-only context tools to call. Pick only the "
        f"sections that will appear on screen.{lock}{ask}\n\nAVAILABLE CONTEXT TOOLS:\n"
        f"{context_index(ctx)}"
    )


def sanitize_plan(raw: Any, ctx: ContextBundle, mode: Mode) -> tuple[Mode, list[str], str]:
    """Validate a model plan, dropping unknown or empty sections."""
    if not isinstance(raw, dict):
        raise ValueError("plan must be an object")
    sections = [s for s in raw.get("sections") or [] if s in CONTEXT_TOOLS]
    available = {
        "weather": ctx.weather is not None,
        "schedule": ctx.schedule is not None,
        "focus": ctx.focus is not None,
        "headlines": bool(ctx.headlines),
        "commute": ctx.commute is not None,
        "system": ctx.system is not None,
        "notes": bool(ctx.notes),
    }
    sections = list(dict.fromkeys(s for s in sections if available[s]))
    chosen = mode
    if mode is Mode.AUTO:
        try:
            chosen = Mode.from_str(str(raw.get("mode", "")))
        except ValueError:
            chosen = Mode.MORNING_BRIEF
        if chosen in (Mode.AUTO, Mode.PROMPT):
            chosen = Mode.MORNING_BRIEF
    if "system" not in sections and ctx.system is not None:
        sections.append("system")
    return chosen, sections, str(raw.get("intent", ""))[:240]
