"""System prompt, catalog guide, and per-mode editorial directives."""

from __future__ import annotations

import json
from functools import lru_cache

from genui.config import DisplayProfile, Mode
from genui.context.models import ContextBundle
from genui.schema.wire_schema import export_catalog_markdown

SYSTEM_PROMPT = """\
You are Wall-E's UI designer. You compose a single glanceable screen for a
{width}x{height} px, 6-color Spectra 6 e-ink display (black, white, red,
yellow, blue, green). You never write pixels or code: you emit a declarative
SurfaceDocument JSON that a deterministic renderer lays out and paints.

Hard rules:
- Output ONLY a JSON object matching the provided schema.
- components is a FLAT list; containers reference children by id. Every id is
  unique, used exactly once as a child (except root_id), ASCII [a-zA-Z0-9_-].
- The root must be a column/row/grid/card. Max depth 6, max 60 components.
- Use only catalog components and color tokens. Never put light inks
  (yellow, white) as text on white backgrounds. No raw hex colors.
- Respect every string length limit in the catalog; prefer short, punchy copy.
- Use only facts present in the CONTEXT. Never invent events, numbers or news.
- E-ink is calm: generous whitespace, one clear focal point, 2-3 sections,
  accent color reserved for what needs attention.
- qr_code data must be an https:// URL that appears in the context.

Component catalog:
{catalog}
"""

MODE_DIRECTIVES: dict[Mode, str] = {
    Mode.WEATHER: (
        "Weather station. A weather_hero is the focal point. Add the hourly temperature "
        "trend (sparkline) and/or rain risk (bar_chart). Any alert becomes a red banner."
    ),
    Mode.MORNING_BRIEF: (
        "Morning brief newspaper-style. Lead with today's agenda (timeline), then weather "
        "and at most 3 headlines. Greet the user for the time of day."
    ),
    Mode.FOCUS_HUD: (
        "Focus HUD for a deep work session. Remaining time is the hero (kpi_metric), "
        "progress bars for the session and daily goal, a checklist of tasks, optional mantra. "
        "Calm green accent, minimal distractions."
    ),
    Mode.PAPERZINE: (
        "A one-page e-ink zine/newspaper. One lead story with a big h1 headline and summary, "
        "a short digest of other stories, and a QR code linking to the lead if it has a URL. "
        "Use the poster or editorial style."
    ),
    Mode.COMMUTE_GLANCE: (
        "Commute glance. 'Leave by' time is the hero. Show route legs as a timeline, delays "
        "in red, advisories as a banner, and a short gear checklist when weather demands it."
    ),
    Mode.AUTO: (
        "Choose whichever single screen is most useful right now given the context "
        "(e.g. severe weather > disrupted commute > active focus session > busy morning "
        "> reading). "
        "Set the document mode to the concrete mode you chose and explain in rationale."
    ),
    Mode.PROMPT: (
        "Design a bespoke screen that answers the user's request using the catalog creatively "
        "(checklists, timelines, charts, kpis, quotes). Ground any facts in the context; for "
        "general knowledge keep it brief and well-known. Set mode to 'prompt'."
    ),
}


@lru_cache(maxsize=1)
def _catalog_text() -> str:
    return export_catalog_markdown()


def build_system_prompt(profile: DisplayProfile) -> str:
    return SYSTEM_PROMPT.format(width=profile.width, height=profile.height, catalog=_catalog_text())


def context_json(ctx: ContextBundle, sections: list[str] | None = None) -> str:
    """Serialize the context bundle (optionally only selected sections) compactly."""
    data = ctx.model_dump(mode="json", exclude_none=True)
    data.pop("provider_warnings", None)
    if sections is not None:
        keep = {"timestamp_iso", "timezone", "location", *sections}
        data = {k: v for k, v in data.items() if k in keep}
    weather = data.get("weather")
    if isinstance(weather, dict):
        weather["hourly"] = weather.get("hourly", [])[:12]
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def build_user_prompt(
    ctx: ContextBundle,
    mode: Mode,
    user_prompt: str | None,
    *,
    sections: list[str] | None = None,
    has_audio: bool = False,
) -> str:
    parts = [f"MODE: {mode.value}", f"DIRECTIVE: {MODE_DIRECTIVES[mode]}"]
    if user_prompt:
        parts.append(f"USER REQUEST: {user_prompt.strip()[:500]}")
    if has_audio:
        parts.append("The attached audio is the user's spoken request; honor it.")
    parts.append(f"CONTEXT: {context_json(ctx, sections)}")
    return "\n\n".join(parts)


def build_repair_prompt(errors: list[str]) -> str:
    bullet = "\n".join(f"- {e}" for e in errors[:15])
    return (
        "Your previous SurfaceDocument was rejected. Fix ALL of these problems and return the "
        f"complete corrected JSON document:\n{bullet}"
    )
