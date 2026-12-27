# genui — Declarative Generative UI for the Wall-E e-ink display

Project 2 in the Wall-E repo. Instead of asking Gemini for a *picture*, genui asks it for a
**declarative UI document**: a small JSON tree of components (headline, stat, forecast strip,
agenda, list, QR, divider, …) chosen from a fixed catalog. genui validates that document, lays it
out for the panel, and paints it in the six Spectra 6 inks (black, white, yellow, red, blue, green).

The model designs the screen; the code guarantees it is valid, legible and fits. If the model is
unavailable or its output doesn't pass review, a deterministic composer draws the screen instead,
so the display never goes blank.

It is fully independent of Project 1 (`brain.py`): its own `pyproject.toml`, `.env`, and systemd
unit. The two services conflict, so only one drives the panel at a time.

## Modes

| Mode | What it shows |
| --- | --- |
| `weather` | Current conditions, hourly/daily strip, alerts |
| `morning_brief` | Weather + today's agenda + a few headlines |
| `focus_hud` | Active focus session, next event, a single task |
| `paperzine` | A newspaper-style front page from your feeds |
| `commute_glance` | Departures, delays and the weather at the door |
| `prompt` | Anything you ask for (text or voice) |
| `auto` (default) | Picks the most relevant mode: severe weather → commute delay → focus → busy morning → news → agenda → weather |

## How it works

1. **Context**: Open-Meteo weather, an optional local schedule (`.json`/`.ics`), RSS/Atom feeds,
   or built-in fixtures for offline demos.
2. **Plan** (optional, `--agentic-tools`): the model chooses which context sections matter.
3. **Generate**: Gemini (Interactions API, structured JSON output) returns a document that
   matches the catalog schema.
4. **Review & repair**: strict validation plus a layout dry-run; overflow or errors go back to the
   model for up to 2 repairs, then fall back to the deterministic composer.
5. **Render**: hardware frame (exact inks), a preview PNG and an optional debug wireframe.

## Quickstart

From the repo root (Python 3.12, [uv](https://docs.astral.sh/uv/)):

```bash
uv run --project genui genui render --offline --fixture weather_storm   # no API key needed
uv run --project genui genui render --mode morning_brief --json          # uses Gemini
uv run --project genui genui render --mode prompt --prompt "A haiku about the tide schedule"
```

Without uv: `PYTHONPATH=genui/src python -m genui render --offline`.

On the Pi, install the hardware extras (`inky >= 2.8.0`, with Spectra 6 partial refresh support) and push to the panel:

```bash
uv sync --project genui --extra pi
uv run --project genui --extra pi genui render --push-inky
```

Outputs go to `genui_out/`: `ui_document.json`, `layout_trace.json`, `frame_hw.png`,
`frame_preview.png` (and `frame_debug.png` with `--debug-boxes`).

## CLI

| Command | Purpose |
| --- | --- |
| `render` | Gather context, generate and render (`--mode`, `--fixture`, `--prompt`, `--audio`, `--offline`, `--push-inky`, `--require-inky`, `--json`) |
| `compile FILE` | Render an existing document (`--strict` treats warnings as errors) |
| `validate FILE` | Check a document against the catalog (`--strict`, `--json`) |
| `catalog` | Export the catalog (`json-schema`, `compact-schema`, `markdown`) |
| `preview` | Local web preview with virtual buttons (`--host`, `--port`, default 8765) |
| `daemon` | Refresh loop with physical buttons (`--interval`, `--buttons`, `--sounds`, `--once`) |

Common flags: `--display` (`inky-7.3`, `inky-5.7`, `inky-4.0`, `inky-13.3`, `auto`),
`--rotation 0|180`, `--out DIR`, `--debug-boxes`. Exit codes: 0 ok, 1 runtime failure,
2 usage/config error.

## Buttons

| Button | Action |
| --- | --- |
| A | Next mode |
| B | Full refresh now (returns to ambient mode and clears partial-refresh paleness) |
| C | Next visual style (editorial, swiss grid, poster) |
| D | One-shot voice prompt: records a short request and renders it (Pi only; returns "not available" in the web preview) |

## Configuration

Copy `.env.example` to `genui/.env`. Shell variables win over `.env`.

- `GEMINI_API_KEY`, `GENUI_MODEL_ID` (default `gemini-helium`), `GENUI_THINKING_LEVEL` (`minimal`/`low`/`medium`/`high`, default `low`). No key means deterministic mode.
- `GENUI_LOCATION`, `GENUI_UNITS`, `GENUI_FEEDS`, `GENUI_CONTEXT_FILE`
- `GENUI_DISPLAY_PROFILE`, `GENUI_ROTATION`, `GENUI_OUT_DIR`, `GENUI_CACHE_DIR`, `GENUI_CACHE_TTL_SECONDS`
- `GENUI_BTN_A`–`GENUI_BTN_D`, `GENUI_SOUNDS`, `GENUI_MIN_REFRESH_SECONDS` (≥ 60, protects the panel),
  `GENUI_PARTIAL_REFRESH` (default `true`; uses `inky` `set_region()` on Spectra 6 when only part of the screen changed and skips unchanged frames),
  `GENUI_FULL_REFRESH_EVERY` (default `10`), `GENUI_MIC_HW`, `GENUI_SPEAKER_HW`

## Preview server

```bash
uv run --project genui genui preview --port 8765
```

Open the page to see the hardware, preview and debug frames, press virtual A–D buttons, switch
mode/fixture, toggle offline, or type a prompt. JSON endpoints: `/api/state`, `/api/document`,
`/api/trace`, `POST /api/render`, `POST /api/button/{a-d}`.

## Running on boot

Edit `<YOUR_USERNAME>` and `<YOUR_PROJECT_PATH>` in `genui/wall_e_ui.service`, then install:

```bash
sudo cp genui/wall_e_ui.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wall_e_ui.service
```

The unit declares `Conflicts=wall-e.service wall_e.service`, so starting genui stops Project 1 (and vice versa).

## Tests

```bash
cd genui && uv sync --extra dev
uv run pytest tests -q --ignore=tests/e2e   # unit
uv run pytest tests/e2e -q                  # end-to-end (CLI as a black box)
```
