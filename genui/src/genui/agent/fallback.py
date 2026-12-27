"""Deterministic editorial SurfaceDocument composers for every mode.

These composers are the safety net of the agentic pipeline: they run offline,
without an API key, and whenever the model output cannot be validated. They
are pure functions of ``(ContextBundle, Mode, prompt)`` so repeated runs are
byte-identical.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from genui.config import Mode
from genui.context.models import ContextBundle, WeatherContext
from genui.schema.catalog import SurfaceDocument

_SEVERE_WORDS = ("advisory", "warning", "storm", "flood", "tornado", "hurricane", "gale")


def _t(text: object, limit: int) -> str:
    """Collapse whitespace and truncate ``text`` to ``limit`` chars with an ellipsis."""
    clean = re.sub(r"\s+", " ", str(text)).strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


class _Builder:
    """Tiny helper that accumulates flat components and returns their ids."""

    def __init__(self) -> None:
        self.components: list[dict[str, Any]] = []
        self._ids: set[str] = set()

    def add(self, type_: str, id_: str, **props: Any) -> str:
        base, n = id_, 2
        while id_ in self._ids:
            id_ = f"{base}-{n}"
            n += 1
        self._ids.add(id_)
        self.components.append(
            {"id": id_, "type": type_, **{k: v for k, v in props.items() if v is not None}}
        )
        return id_

    def doc(
        self,
        mode: Mode,
        title: str,
        root_id: str,
        *,
        accent: str = "blue",
        style: str = "editorial",
        refresh: int = 30,
        rationale: str = "",
    ) -> SurfaceDocument:
        return SurfaceDocument.model_validate(
            {
                "schema_version": "1.0",
                "mode": mode.value,
                "title": _t(title, 80),
                "theme": {"canvas_bg": "white", "accent": accent, "style": style},
                "refresh_hint_minutes": refresh,
                "rationale": _t(rationale, 240),
                "root_id": root_id,
                "components": self.components,
            }
        )


# ---------------------------------------------------------------------------
# Context helpers
# ---------------------------------------------------------------------------


def _now(ctx: ContextBundle) -> datetime:
    try:
        return datetime.fromisoformat(ctx.timestamp_iso)
    except ValueError:
        return datetime(2026, 1, 1)


def _time_label(ctx: ContextBundle) -> str:
    if ctx.system and ctx.system.local_time_label:
        return _t(ctx.system.local_time_label, 32)
    return _now(ctx).strftime("%H:%M")


def _date_label(ctx: ContextBundle) -> str:
    if ctx.system and ctx.system.local_date_label:
        return _t(ctx.system.local_date_label, 32)
    return _now(ctx).strftime("%a %d %b")


def _units(w: WeatherContext) -> tuple[str, str]:
    return ("°F", "mph") if w.units == "imperial" else ("°C", "km/h")


def _deg(value: float, unit: str) -> str:
    return f"{round(value)}{unit}"


def _is_severe(w: WeatherContext | None) -> bool:
    if w is None:
        return False
    if w.wmo_code >= 95:
        return True
    alert = (w.alert or "").lower()
    return any(word in alert for word in _SEVERE_WORDS)


def _hhmm(iso: str | None) -> str | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso).strftime("%H:%M")
    except ValueError:
        return None


def resolve_auto_mode(ctx: ContextBundle) -> tuple[Mode, str]:
    """Pick the most useful concrete mode for this moment, with a short reason."""
    if _is_severe(ctx.weather):
        return Mode.WEATHER, "Severe weather alert takes priority"
    commute = ctx.commute
    if commute and (
        commute.delay_minutes >= 5 or commute.status in ("major_delay", "disrupted", "cancelled")
    ):
        return Mode.COMMUTE_GLANCE, "Commute disruption detected"
    if ctx.focus and ctx.focus.active:
        return Mode.FOCUS_HUD, "A focus session is running"
    period = ctx.system.day_period if ctx.system else "morning"
    events = len(ctx.schedule.events) if ctx.schedule else 0
    if period == "morning" and events >= 4:
        return Mode.MORNING_BRIEF, "Busy morning ahead"
    if len(ctx.headlines) >= 5:
        return Mode.PAPERZINE, "Plenty of fresh reading"
    if events:
        return Mode.MORNING_BRIEF, "Upcoming schedule"
    return Mode.WEATHER, "Default ambient weather view"


# ---------------------------------------------------------------------------
# Shared fragments
# ---------------------------------------------------------------------------


def _weather_summary_kpi(b: _Builder, w: WeatherContext) -> str:
    unit, _ = _units(w)
    return b.add(
        "kpi_metric",
        "wx-kpi",
        label=_t(f"{w.condition}", 32),
        value=_deg(w.temperature, ""),
        unit=unit,
        delta=_t(f"feels {_deg(w.feels_like, '°')}", 20),
        icon=w.icon,
        value_color="black",
    )


def _headline_texts(b: _Builder, headlines: list[Any], prefix: str) -> list[str]:
    return [
        b.add(
            "text",
            f"{prefix}-{i}",
            content=_t(f"{h.title} — {h.source}", 600),
            variant="body",
            max_lines=2,
        )
        for i, h in enumerate(headlines, 1)
    ]


def _alert_banner(b: _Builder, w: WeatherContext | None) -> str | None:
    if w is None or not w.alert:
        return None
    severity = "alert" if _is_severe(w) else "warn"
    icon = "alert" if severity == "alert" else "umbrella"
    return b.add("banner", "wx-alert", title=_t(w.alert, 80), severity=severity, icon=icon)


# ---------------------------------------------------------------------------
# Mode composers
# ---------------------------------------------------------------------------


def compose_weather(ctx: ContextBundle) -> SurfaceDocument:
    b = _Builder()
    w = ctx.weather
    if w is None:
        return compose_unavailable(ctx, Mode.WEATHER, "Weather data is unavailable right now.")
    unit, speed = _units(w)
    severe = _is_severe(w)

    header = b.add(
        "header",
        "masthead",
        kicker="WEATHER NOW",
        title=_t(w.location, 60),
        subtitle=_t(f"{w.condition} · {_date_label(ctx)}", 80),
        right_text=_time_label(ctx),
        accent="red" if severe else "accent",
    )

    hl = None
    if w.temp_high is not None and w.temp_low is not None:
        hl = f"H {_deg(w.temp_high, '°')}  L {_deg(w.temp_low, '°')}"
    hero = b.add(
        "weather_hero",
        "hero",
        temp=_deg(w.temperature, unit),
        condition=_t(w.condition, 36),
        icon=w.icon,
        feels_like=_t(f"Feels {_deg(w.feels_like, unit)}", 24),
        high_low=hl,
        accent="red" if severe else None,
    )
    left_children = [hero]
    banner = _alert_banner(b, w)
    if banner:
        left_children.append(banner)
    else:
        left_children.append(
            b.add(
                "key_value_list",
                "wx-facts",
                compact=True,
                items=[
                    {
                        "key": "Wind",
                        "value": _t(f"{round(w.wind_speed)} {speed} {w.wind_direction or ''}", 80),
                    },
                    {"key": "Humidity", "value": f"{w.humidity_pct}%"},
                    {"key": "Rain chance", "value": f"{w.precip_probability}%"},
                ],
            )
        )
    left = b.add("column", "left", children=left_children, gap=10, weights=[1.4, 1.0])

    right_children: list[str] = []
    hours = w.hourly[:12]
    if len(hours) >= 2:
        labels = [h.hour_label or (_hhmm(h.time_iso) or "") for h in hours]
        picks = [labels[0], labels[len(labels) // 2], labels[-1]]
        right_children.append(
            b.add(
                "sparkline",
                "temp-trend",
                label=f"Next {len(hours)} hours",
                values=[round(h.temperature, 1) for h in hours],
                x_labels=[_t(p, 24) for p in picks],
                unit=unit,
                color="red" if severe else "blue",
            )
        )
    days = w.daily[:6]
    if days:
        right_children.append(
            b.add(
                "bar_chart",
                "rain-week",
                label="Rain chance by day",
                unit="%",
                max_value=100,
                bars=[
                    {
                        "label": _t(d.day_label or d.date_iso[5:], 8),
                        "value": d.precip_probability,
                        "color": "blue" if d.precip_probability < 60 else "red",
                    }
                    for d in days
                ],
            )
        )
    if not right_children:
        right_children.append(
            b.add(
                "text", "wx-note", content=_t(f"{w.condition} in {w.location}.", 600), variant="h2"
            )
        )
    right = b.add("column", "right", children=right_children, gap=12)
    body = b.add("row", "body", children=[left, right], gap=16, weights=[1.0, 1.15])
    root = b.add("column", "root", children=[header, body], gap=10, padding=16)
    return b.doc(
        Mode.WEATHER,
        f"Weather · {w.location}",
        root,
        accent="red" if severe else "blue",
        refresh=15 if severe else 30,
        rationale="Hero conditions first, then the hourly trend and the week's rain risk."
        + (" Red accents flag the active alert." if severe else ""),
    )


def compose_morning_brief(ctx: ContextBundle) -> SurfaceDocument:
    b = _Builder()
    now = _now(ctx)
    greeting = (
        "Good morning" if now.hour < 12 else ("Good afternoon" if now.hour < 18 else "Good evening")
    )
    header = b.add(
        "header",
        "masthead",
        kicker=_t(greeting.upper(), 32),
        title=_t(f"Your {now.strftime('%A')} brief", 60),
        subtitle=_t(f"{ctx.location} · {_date_label(ctx)}", 80),
        right_text=_time_label(ctx),
    )

    left_children: list[str] = []
    sched = ctx.schedule
    if sched and sched.events:
        upcoming = [e for e in sched.events if e.status != "past"] or sched.events
        events = [
            {
                "time": _t(e.time_label or _hhmm(e.start_iso) or "--", 12),
                "title": _t(e.title, 56),
                "subtitle": _t(e.location, 64) if e.location else None,
                "status": e.status if e.status in ("past", "now", "next", "future") else "future",
            }
            for e in upcoming[:5]
        ]
        events = [{k: v for k, v in ev.items() if v is not None} for ev in events]
        timeline = b.add("timeline", "agenda", events=events)
        left_children.append(b.add("card", "agenda-card", title="Today", children=[timeline]))
    else:
        left_children.append(
            b.add("text", "free-day", content="No meetings on the calendar today.", variant="h2")
        )
    left = b.add("column", "left", children=left_children, gap=10)

    right_children: list[str] = []
    kpis: list[str] = []
    if ctx.weather:
        kpis.append(_weather_summary_kpi(b, ctx.weather))
    if sched and sched.next_event_in_minutes is not None:
        kpis.append(
            b.add(
                "kpi_metric",
                "next-in",
                label="Next meeting",
                value=str(sched.next_event_in_minutes),
                unit="min",
                icon="clock",
            )
        )
    elif sched:
        kpis.append(
            b.add(
                "kpi_metric",
                "busy",
                label="Busy today",
                value=f"{sched.busy_hours_today:g}",
                unit="h",
                icon="calendar",
            )
        )
    if kpis:
        right_children.append(b.add("grid", "kpis", columns=len(kpis), children=kpis))
    banner = _alert_banner(b, ctx.weather)
    if banner:
        right_children.append(banner)
    if ctx.headlines:
        stories = _headline_texts(b, ctx.headlines[:3], "news")
        right_children.append(b.add("card", "news-card", title="Headlines", children=stories))
    elif ctx.notes:
        right_children.append(b.add("quote", "note", text=_t(ctx.notes[0], 240)))
    if not right_children:
        right_children.append(
            b.add("text", "calm", content="A quiet start. Enjoy it.", variant="h2")
        )
    right = b.add("column", "right", children=right_children, gap=10)

    body = b.add("row", "body", children=[left, right], gap=14, weights=[1.1, 1.0])
    root = b.add("column", "root", children=[header, body], gap=10, padding=16)
    return b.doc(
        Mode.MORNING_BRIEF,
        f"Morning brief · {_date_label(ctx)}",
        root,
        rationale=(
            "Agenda on the left as the primary read; weather, countdown, and headlines "
            "as glanceable side rail."
        ),
    )


def compose_focus_hud(ctx: ContextBundle) -> SurfaceDocument:
    b = _Builder()
    f = ctx.focus
    if f is None:
        return compose_unavailable(
            ctx, Mode.FOCUS_HUD, "No focus session data. Add one to your context file."
        )
    header = b.add(
        "header",
        "masthead",
        kicker=_t(f.mode_label.upper(), 32),
        title=_t(f.session_name, 60),
        subtitle=_t(f.objective, 80) if f.objective else None,
        right_text="DO NOT DISTURB" if f.do_not_disturb else _time_label(ctx),
        accent="green",
    )
    remaining = max(0, f.target_minutes - f.elapsed_minutes)
    timer = b.add(
        "kpi_metric",
        "remaining",
        label="Time remaining" if f.active else "Session paused",
        value=str(remaining),
        unit="min",
        icon="flame" if f.active else "clock",
        value_color="green" if f.active else "black",
    )
    bar = b.add(
        "progress_bar",
        "session-bar",
        label="This session",
        value=min(f.elapsed_minutes, f.target_minutes),
        max_value=f.target_minutes,
        value_text=f"{f.elapsed_minutes}/{f.target_minutes} min",
        color="green",
    )
    goal = b.add(
        "progress_bar",
        "daily-goal",
        label="Daily sessions",
        value=min(f.sessions_completed, f.daily_session_goal),
        max_value=f.daily_session_goal,
        value_text=f"{f.sessions_completed} of {f.daily_session_goal}",
        color="blue",
        segments=min(12, max(1, f.daily_session_goal)),
    )
    left_children = [timer, bar, goal]
    if f.streak_days:
        left_children.append(
            b.add(
                "badge",
                "streak",
                label=_t(f"{f.streak_days}-day streak", 28),
                icon="spark",
                bg="accent",
            )
        )
    left = b.add("column", "left", children=left_children, gap=12)

    right_children: list[str] = []
    if f.tasks:
        items = [
            {
                k: v
                for k, v in {
                    "text": _t(t.text, 80),
                    "state": t.state,
                    "meta": _t(t.meta, 20) if t.meta else None,
                }.items()
                if v is not None
            }
            for t in f.tasks[:6]
        ]
        right_children.append(b.add("checklist", "tasks", title="Session tasks", items=items))
    if f.mantra:
        right_children.append(
            b.add(
                "quote",
                "mantra",
                text=_t(f.mantra, 240),
                attribution=_t(f.mantra_attribution, 60) if f.mantra_attribution else None,
                accent="green",
            )
        )
    if not right_children:
        right_children.append(
            b.add("text", "breathe", content="One thing at a time.", variant="h1")
        )
    right = b.add("column", "right", children=right_children, gap=12)

    body = b.add("row", "body", children=[left, right], gap=16, weights=[1.0, 1.25])
    root = b.add("column", "root", children=[header, body], gap=10, padding=16)
    return b.doc(
        Mode.FOCUS_HUD,
        f"Focus · {f.session_name}",
        root,
        accent="green",
        style="swiss_grid",
        refresh=10,
        rationale=(
            "Calm green HUD: remaining time dominates, progress below, "
            "tasks and mantra to the right."
        ),
    )


def compose_paperzine(ctx: ContextBundle) -> SurfaceDocument:
    b = _Builder()
    if not ctx.headlines:
        return compose_unavailable(
            ctx, Mode.PAPERZINE, "No headlines yet. Configure GENUI_FEEDS to fill the paper."
        )
    lead, rest = ctx.headlines[0], ctx.headlines[1:]
    header = b.add(
        "header",
        "masthead",
        kicker="THE WALL-E GAZETTE",
        title=_t(f"{_now(ctx).strftime('%A')} Edition", 60),
        subtitle=_t(f"{ctx.location} · {_date_label(ctx)}", 80),
        right_text=_t(f"{len(ctx.headlines)} stories", 32),
        accent="red",
    )
    lead_children: list[str] = []
    lead_children.append(
        b.add("badge", "lead-tag", label=_t((lead.category or lead.source).upper(), 28), bg="red")
    )
    lead_children.append(
        b.add("text", "lead-title", content=_t(lead.title, 600), variant="h1", max_lines=3)
    )
    if lead.summary:
        lead_children.append(
            b.add(
                "text", "lead-summary", content=_t(lead.summary, 600), variant="body", max_lines=6
            )
        )
    meta = lead.source + (f" · {lead.reading_minutes} min read" if lead.reading_minutes else "")
    lead_children.append(
        b.add("text", "lead-meta", content=_t(meta, 600), variant="caption", color="muted")
    )
    lead_col = b.add("column", "lead", children=lead_children, gap=8)

    side_children: list[str] = []
    if rest:
        stories = _headline_texts(b, rest[:3], "inside")
        side_children.append(b.add("card", "inside-card", title="Also inside", children=stories))
    if lead.url:
        side_children.append(
            b.add("qr_code", "lead-qr", data=lead.url[:256], label="Scan for the lead story")
        )
    if not side_children:
        side_children.append(b.add("quote", "colophon", text="All the news that fits on e-ink."))
    side = b.add("column", "side", children=side_children, gap=10)

    body = b.add("row", "body", children=[lead_col, side], gap=16, weights=[1.5, 1.0])
    root = b.add("column", "root", children=[header, body], gap=10, padding=16)
    return b.doc(
        Mode.PAPERZINE,
        "The Wall-E Gazette",
        root,
        accent="red",
        style="poster",
        refresh=120,
        rationale=(
            "Newspaper hierarchy: one lead story with room to breathe, "
            "a compact digest, and a QR hand-off."
        ),
    )


def compose_commute_glance(ctx: ContextBundle) -> SurfaceDocument:
    b = _Builder()
    c = ctx.commute
    if c is None:
        return compose_unavailable(
            ctx, Mode.COMMUTE_GLANCE, "No commute plan. Add one to your context file."
        )
    delayed = c.delay_minutes > 0 or c.status != "on_time"
    status_text = (
        f"+{c.delay_minutes} min" if c.delay_minutes else c.status.replace("_", " ").upper()
    )
    header = b.add(
        "header",
        "masthead",
        kicker="COMMUTE",
        title=_t(f"{c.origin} → {c.destination}", 60),
        subtitle=_t(f"{c.total_duration_minutes} min door to door · {_date_label(ctx)}", 80),
        right_text=_t(status_text, 32),
        accent="red" if delayed else "accent",
    )
    kpis = [
        b.add(
            "kpi_metric",
            "leave",
            label="Leave by",
            value=_t(c.recommended_departure or _time_label(ctx), 24),
            icon="clock",
            value_color="red" if delayed else "black",
        ),
        b.add(
            "kpi_metric",
            "arrive",
            label="Arrive",
            value=_t(c.estimated_arrival or "--", 24),
            icon="pin",
        ),
    ]
    left_children = [b.add("grid", "times", columns=2, children=kpis)]
    if c.advisory:
        left_children.append(
            b.add(
                "banner",
                "advisory",
                title=_t(c.advisory, 80),
                severity="warn" if delayed else "info",
                icon="train" if c.primary_mode == "transit" else "alert",
            )
        )
    elif ctx.weather:
        left_children.append(_weather_summary_kpi(b, ctx.weather))
    if c.gear_checklist:
        left_children.append(
            b.add(
                "checklist",
                "gear",
                title="Bring",
                compact=True,
                items=[{"text": _t(g, 80)} for g in c.gear_checklist[:4]],
            )
        )
    left = b.add("column", "left", children=left_children, gap=10)

    right_children: list[str] = []
    if c.legs:
        status_map = {"on_time": "future", "delayed": "next", "cancelled": "past"}
        events = []
        for leg in c.legs[:6]:
            sub = f"{leg.duration_minutes} min" + (
                f" · +{leg.delay_minutes} late" if leg.delay_minutes else ""
            )
            if leg.note:
                sub += f" · {leg.note}"
            events.append(
                {
                    "time": _t(leg.departure_time, 12),
                    "title": _t(f"{leg.line}: {leg.from_stop} → {leg.to_stop}", 56),
                    "subtitle": _t(sub, 64),
                    "status": status_map.get(leg.status, "future"),
                    "accent": "red" if leg.delay_minutes else None,
                }
            )
        events = [{k: v for k, v in e.items() if v is not None} for e in events]
        right_children.append(b.add("timeline", "legs", title="Route", events=events))
    else:
        right_children.append(
            b.add("text", "direct", content=f"Direct {c.primary_mode} trip.", variant="h2")
        )
    right = b.add("column", "right", children=right_children, gap=10)

    body = b.add("row", "body", children=[left, right], gap=16, weights=[1.0, 1.2])
    root = b.add("column", "root", children=[header, body], gap=10, padding=16)
    return b.doc(
        Mode.COMMUTE_GLANCE,
        f"Commute · {c.destination}",
        root,
        accent="red" if delayed else "blue",
        refresh=5 if delayed else 15,
        rationale="Departure time is the one number that matters; route legs and gear follow.",
    )


def compose_prompt(
    ctx: ContextBundle, prompt: str | None, *, from_audio: bool = False
) -> SurfaceDocument:
    b = _Builder()
    request = (prompt or "").strip() or (
        "Voice note received" if from_audio else "Show me something useful"
    )
    header = b.add(
        "header",
        "masthead",
        kicker="ASK WALL-E",
        title=_t(request[:1].upper() + request[1:], 60),
        subtitle=_t(f"{ctx.location} · {_date_label(ctx)}", 80),
        right_text=_time_label(ctx),
    )
    quote = b.add(
        "quote",
        "request",
        text=_t(request, 240),
        attribution="Your request" if not from_audio else "Voice note",
    )
    note = b.add(
        "banner",
        "offline-note",
        title="Offline draft",
        detail=(
            "Connect Gemini (GEMINI_API_KEY) and Wall-E will design a custom screen "
            "for this request."
        ),
        severity="info",
        icon="spark",
    )
    left = b.add("column", "left", children=[quote, note], gap=12)

    facts = [{"key": "Time", "value": f"{_time_label(ctx)} · {_date_label(ctx)}"}]
    if ctx.weather:
        unit, _ = _units(ctx.weather)
        facts.append(
            {
                "key": "Weather",
                "value": _t(f"{_deg(ctx.weather.temperature, unit)} {ctx.weather.condition}", 80),
            }
        )
    if ctx.schedule and ctx.schedule.next_event_title:
        facts.append({"key": "Next up", "value": _t(ctx.schedule.next_event_title, 80)})
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]{3,}", request)][:4]
    kv = b.add("key_value_list", "context", title="Right now", items=facts)
    right_children = [kv]
    if words:
        right_children.append(
            b.add(
                "checklist",
                "keywords",
                title="Topics heard",
                compact=True,
                items=[{"text": _t(w.lower(), 80), "state": "active"} for w in words],
            )
        )
    right = b.add("column", "right", children=right_children, gap=12)
    body = b.add("row", "body", children=[left, right], gap=16, weights=[1.2, 1.0])
    root = b.add("column", "root", children=[header, body], gap=10, padding=16)
    return b.doc(
        Mode.PROMPT,
        _t(request, 80),
        root,
        rationale="Deterministic offline draft that echoes the request alongside live context.",
    )


def compose_unavailable(ctx: ContextBundle, mode: Mode, message: str) -> SurfaceDocument:
    b = _Builder()
    header = b.add(
        "header",
        "masthead",
        kicker="WALL-E",
        title=mode.value.replace("_", " ").title(),
        right_text=_time_label(ctx),
    )
    banner = b.add("banner", "missing", title=_t(message, 80), severity="warn", icon="alert")
    root = b.add("column", "root", children=[header, banner], gap=12, padding=16)
    return b.doc(
        mode,
        mode.value.replace("_", " ").title(),
        root,
        rationale="Required context was unavailable.",
    )


def compose_fallback(
    ctx: ContextBundle,
    mode: Mode,
    prompt: str | None = None,
    *,
    from_audio: bool = False,
) -> SurfaceDocument:
    """Return a valid deterministic ``SurfaceDocument`` for ``mode``."""
    if mode is Mode.AUTO:
        mode, _ = resolve_auto_mode(ctx)
    if mode is Mode.PROMPT:
        return compose_prompt(ctx, prompt, from_audio=from_audio)
    composer = {
        Mode.WEATHER: compose_weather,
        Mode.MORNING_BRIEF: compose_morning_brief,
        Mode.FOCUS_HUD: compose_focus_hud,
        Mode.PAPERZINE: compose_paperzine,
        Mode.COMMUTE_GLANCE: compose_commute_glance,
    }[mode]
    return composer(ctx)
