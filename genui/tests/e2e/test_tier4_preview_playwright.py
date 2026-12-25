"""Tier 4 E2E headless Playwright browser workflows against the live Preview Server.

End-to-end interactive browser scenarios WF7–WF12 verifying bezel preview rendering,
virtual Buttons A/B/C/D, Preview/HW/Debug view switching, Mode/Fixture/Prompt runner,
live JSON AST & LayoutTrace inspector, and multi-resolution responsive preview
(inky-4.0 600×400 and inky-13.3 1600×1200) with zero console/page errors.

Strictly obeys Contract Alignment Rule #7: resilient accessible role/label/text
locators + documented /api/* network synchronization, zero private CSS IDs/classes,
zero sleeps, zero networkidle waits, zero silent skips, and zero internal ``genui.*`` imports.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    AMBIENT_MODES,
    THEME_STYLES,
    assert_valid_debug_png,
    assert_valid_hw_png,
    assert_valid_layout_trace,
    assert_valid_preview_png,
)
from playwright.sync_api import (
    Error as PlaywrightError,
)
from playwright.sync_api import (
    Locator,
    Page,
    Response,
    expect,
)
from playwright.sync_api import (
    TimeoutError as PlaywrightTimeoutError,
)

pytestmark = [pytest.mark.tier4, pytest.mark.playwright]


# ---------------------------------------------------------------------------
# Precision Accessible Locator Patterns (Zero Private CSS IDs/Classes)
# ---------------------------------------------------------------------------

_BUTTON_PATTERNS: dict[str, re.Pattern[str]] = {
    "a": re.compile(
        r"^(?:(?:button|btn|sw)\s*a(?:\b.*)?|"
        r"\[?a\]?(?:\s*(?:[:·•\-–—(|\n]|$).*|\s+(?:mode|cycle|next|gpio)\b.*)|"
        r".*(?:\((?:button\s+|btn\s+)?a\)|\[a\]|\bbutton\s+a\b|\bbtn\s+a\b).*)$",
        re.I | re.S,
    ),
    "b": re.compile(
        r"^(?:(?:button|btn|sw)\s*b(?:\b.*)?|"
        r"\[?b\]?(?:\s*(?:[:·•\-–—(|\n]|$).*|\s+(?:refresh|reload|force|sync|gpio)\b.*)|"
        r".*(?:\((?:button\s+|btn\s+)?b\)|\[b\]|\bbutton\s+b\b|\bbtn\s+b\b).*)$",
        re.I | re.S,
    ),
    "c": re.compile(
        r"^(?:(?:button|btn|sw)\s*c(?:\b.*)?|"
        r"\[?c\]?(?:\s*(?:[:·•\-–—(|\n]|$).*|\s+(?:style|theme|toggle|gpio)\b.*)|"
        r".*(?:\((?:button\s+|btn\s+)?c\)|\[c\]|\bbutton\s+c\b|\bbtn\s+c\b).*)$",
        re.I | re.S,
    ),
    "d": re.compile(
        r"^(?:(?:button|btn|sw)\s*d(?:\b.*)?|"
        r"\[?d\]?(?:\s*(?:[:·•\-–—(|\n]|$).*|\s+(?:voice|mic|prompt|audio|demo|gpio)\b.*)|"
        r".*(?:\((?:button\s+|btn\s+)?d\)|\[d\]|\bbutton\s+d\b|\bbtn\s+d\b).*)$",
        re.I | re.S,
    ),
}

_VIEW_PATTERNS: dict[str, re.Pattern[str]] = {
    "preview": re.compile(
        r"^(?:(?:calibrated\s+|daylight\s+|spectra\s*6?\s*)?"
        r"(?:preview|daylight|calibrated)(?:\s*(?:view|rgb|\(.*\)))?|spectra\s*6)$",
        re.I,
    ),
    "hw": re.compile(
        r"^(?:(?:hw|raw|hardware|inky|6-?color|p-?mode)"
        r"(?:\s+(?:raw|hw|hardware|frame|6-?color|view|preview))?(?:\s*\(.*\))?)$",
        re.I,
    ),
    "debug": re.compile(
        r"^(?:(?:debug|wireframe|boxes|bounding\s+boxes|layout\s+boxes|overlay)"
        r"(?:\s+(?:boxes|wireframe|overlay|view|preview))?(?:\s*\(.*\))?)$",
        re.I,
    ),
}


# ---------------------------------------------------------------------------
# Reusable Page & API Verification Helpers
# ---------------------------------------------------------------------------


def _extract_state_mode(state: Mapping[str, Any]) -> str | None:
    """Defensively extract active mode from /api/state without assuming private keys."""
    for key in ("mode", "active_mode", "current_mode"):
        val = state.get(key)
        if isinstance(val, str) and val:
            return val
    doc = state.get("document")
    if isinstance(doc, Mapping) and isinstance(doc.get("mode"), str):
        return doc["mode"]
    return None


def _save_api_png(srv: Any, endpoint: str, dest: Path) -> Path:
    """Fetch a PNG frame endpoint from PreviewServerHandle, assert 200 image/png, and save."""
    resp = srv.get(endpoint)
    assert resp.status == 200, (
        f"GET {endpoint} returned HTTP {resp.status}: {resp.text()[:300]}\n{srv.logs()}"
    )
    assert "image/png" in resp.header("content-type").lower(), (
        f"GET {endpoint} returned unexpected Content-Type: {resp.header('content-type')!r}"
    )
    dest.write_bytes(resp.body)
    return dest


def _goto_preview(page: Page, srv: Any) -> None:
    """Navigate to Preview Server root with domcontentloaded (never networkidle)."""
    resp = page.goto(srv.base_url, wait_until="domcontentloaded", timeout=15_000)
    assert resp is not None and resp.status == 200, (
        f"GET {srv.base_url} failed: {resp.status if resp else None}\n{srv.logs()}"
    )
    content_type = resp.headers.get("content-type", "")
    assert "text/html" in content_type.lower(), f"Expected HTML page, got {content_type!r}"


def _locate_frame_img(page: Page) -> Locator:
    """Locate the primary e-ink frame <img> using documented /api/frame/ URL or img role."""
    page.locator("img").first.wait_for(state="attached", timeout=10_000)
    by_api_src = page.locator("img[src*='api/frame']")
    by_role = page.get_by_role(
        "img",
        name=re.compile(r"inky|spectra|preview|display|frame|screen|e-?ink", re.I),
    )
    combined = by_api_src.or_(by_role)
    if combined.count() > 0:
        visible = combined.locator("visible=true")
        return visible.first if visible.count() > 0 else combined.first
    any_img = page.locator("img")
    assert any_img.count() > 0, "Preview UI rendered zero <img> elements for e-ink frame"
    return any_img.first


def _assert_frame_img_loaded(
    img: Locator,
    expected_w: int,
    expected_h: int,
    *,
    timeout_ms: int = 10_000,
) -> None:
    """Assert the frame <img> is visible, loaded, matches exact natural size, and has valid box."""
    expect(img).to_be_visible(timeout=timeout_ms)
    expect(img).to_have_js_property("complete", True, timeout=timeout_ms)
    expect(img).to_have_js_property("naturalWidth", expected_w, timeout=timeout_ms)
    expect(img).to_have_js_property("naturalHeight", expected_h, timeout=timeout_ms)
    box = img.bounding_box()
    assert box is not None and box["width"] > 0 and box["height"] > 0, (
        f"Frame image has degenerate rendered bounding box: {box}"
    )


def _locate_virtual_button(page: Page, letter: str) -> Locator:
    """Locate Virtual Button A/B/C/D via accessible button role and precision regex."""
    pat = _BUTTON_PATTERNS[letter.lower()]
    loc = page.get_by_role("button", name=pat)
    if loc.count() == 0:
        visible_btns = page.get_by_role("button").all_inner_texts()
        raise AssertionError(
            f"Virtual Button {letter.upper()} not found via accessible role/name.\n"
            f"Available buttons: {visible_btns!r}"
        )
    expect(loc.first).to_be_visible(timeout=10_000)
    return loc.first


def _switch_frame_view(
    page: Page,
    view_key: str,
    expected_w: int,
    expected_h: int,
    *,
    srv: Any | None = None,
) -> None:
    """Switch between Preview, HW Raw, and Debug views via accessible controls and verify image."""
    pat = _VIEW_PATTERNS[view_key]
    seen_responses: list[Response] = []

    def _on_response(resp: Response) -> None:
        if f"/api/frame/{view_key}" in resp.url:
            seen_responses.append(resp)

    prev_res_count: int = page.evaluate(
        "(vk) => performance.getEntriesByType('resource')"
        ".filter((e) => e.name.includes('/api/frame/' + vk)).length",
        view_key,
    )
    prev_visible_srcs: list[str] = page.evaluate(
        "() => Array.from(document.querySelectorAll('img'))"
        ".filter((i) => {"
        " const r = i.getBoundingClientRect(); return r.width > 0 && r.height > 0;"
        " })"
        ".map((i) => i.currentSrc || i.src || '')"
    )

    page.on("response", _on_response)
    try:
        activated = False
        for role in ("button", "tab", "radio", "checkbox"):
            loc = page.get_by_role(role, name=pat)
            if loc.count() > 0:
                ctrl = loc.first
                expect(ctrl).to_be_visible(timeout=10_000)
                if role == "checkbox":
                    if not ctrl.is_checked():
                        ctrl.check(timeout=10_000)
                else:
                    ctrl.click(timeout=10_000)
                activated = True
                break

        if not activated:
            selects = page.locator("select")
            for idx in range(selects.count()):
                sel = selects.nth(idx)
                options = sel.locator("option")
                for opt_i in range(options.count()):
                    opt = options.nth(opt_i)
                    opt_val = opt.get_attribute("value") or ""
                    opt_txt = (opt.inner_text() or "").strip()
                    if pat.search(opt_txt) or opt_val.lower() == view_key:
                        sel.select_option(value=opt_val if opt_val else None, label=opt_txt)
                        activated = True
                        break
                if activated:
                    break

        if not activated and view_key == "preview":
            debug_cb = page.get_by_role("checkbox", name=_VIEW_PATTERNS["debug"])
            if debug_cb.count() > 0 and debug_cb.first.is_checked():
                debug_cb.first.uncheck(timeout=10_000)
                activated = True

        if not activated:
            btns = page.get_by_role("button").all_inner_texts()
            tabs = page.get_by_role("tab").all_inner_texts()
            raise AssertionError(
                f"View switcher control for {view_key!r} not found.\n"
                f"Buttons: {btns!r}\nTabs: {tabs!r}"
            )

        # Auto-retrying Playwright wait_for_function (zero sleep or arbitrary timeout):
        # verify either a visible <img> directly targeting /api/frame/<view_key> is loaded at
        # exact natural dimensions OR a blob:/data: <img> loaded after /api/frame/<view_key>.
        wait_view_js = r"""
        ({ viewKey, w, h, prevResCount, prevVisibleSrcs }) => {
          const imgs = Array.from(document.querySelectorAll('img'));
          const isReady = (img) => {
            const r = img.getBoundingClientRect();
            return (
              r.width > 0 &&
              r.height > 0 &&
              img.complete === true &&
              img.naturalWidth === w &&
              img.naturalHeight === h
            );
          };
          const hasDirectImg = imgs.some((img) => {
            const s = img.currentSrc || img.getAttribute('src') || img.src || '';
            return s.includes('api/frame/' + viewKey) && isReady(img);
          });
          if (hasDirectImg) {
            return true;
          }
          const resCount = performance
            .getEntriesByType('resource')
            .filter((e) => e.name.includes('/api/frame/' + viewKey)).length;
          return imgs.some((img) => {
            const s = img.currentSrc || img.src || '';
            const isInline = s.startsWith('blob:') || s.startsWith('data:');
            if (!isInline || !isReady(img)) {
              return false;
            }
            return resCount > prevResCount || (resCount > 0 && !prevVisibleSrcs.includes(s));
          });
        }
        """
        try:
            page.wait_for_function(
                wait_view_js,
                arg={
                    "viewKey": view_key,
                    "w": expected_w,
                    "h": expected_h,
                    "prevResCount": prev_res_count,
                    "prevVisibleSrcs": prev_visible_srcs,
                },
                timeout=10_000,
            )
        except PlaywrightTimeoutError as exc:
            visible_imgs = page.evaluate(
                "() => Array.from(document.querySelectorAll('img')).map((i) => ({"
                "src: i.currentSrc || i.getAttribute('src') || '', "
                "w: i.naturalWidth, h: i.naturalHeight, complete: i.complete, "
                "rect: i.getBoundingClientRect().toJSON()}))"
            )
            resp_summary = [(r.url, r.status) for r in seen_responses]
            log_tail = f"\n{srv.logs()}" if srv is not None else ""
            raise AssertionError(
                f"Timed out waiting for view {view_key!r} ({expected_w}x{expected_h}) to load.\n"
                f"Images: {visible_imgs!r}\nResponses: {resp_summary!r}{log_tail}"
            ) from exc

        if seen_responses:
            assert any(r.status == 200 for r in seen_responses), (
                f"Expected HTTP 200 for /api/frame/{view_key}, got "
                f"{[r.status for r in seen_responses]!r}"
                + (f"\n{srv.logs()}" if srv is not None else "")
            )

        targeted_visible = page.locator(f"img[src*='api/frame/{view_key}']:visible")
        img = targeted_visible.first if targeted_visible.count() > 0 else _locate_frame_img(page)
        _assert_frame_img_loaded(img, expected_w, expected_h)
    finally:
        page.remove_listener("response", _on_response)


def _find_select_by_label_or_options(
    page: Page,
    label_pattern: re.Pattern[str],
    expected_tokens: tuple[str, ...],
) -> Locator | None:
    """Find a <select> by accessible label or by documented canonical option tokens."""
    by_label = page.get_by_label(label_pattern)
    if by_label.count() > 0:
        first = by_label.first
        tag = first.evaluate("el => el.tagName.toLowerCase()")
        if tag == "select":
            return first

    selects = page.locator("select")
    for idx in range(selects.count()):
        sel = selects.nth(idx)
        option_vals = sel.locator("option").evaluate_all(
            "opts => opts.map(o => (o.value + ' ' + o.textContent).toLowerCase())"
        )
        joined = " ".join(option_vals)
        if sum(1 for tok in expected_tokens if tok in joined) >= 2:
            return sel
    return None


def _select_canonical_option(sel: Locator, canonical_value: str) -> bool:
    """Select an option matching canonical_value by value or normalized label text."""
    options = sel.locator("option")
    target_norm = canonical_value.lower().replace("_", " ")
    for idx in range(options.count()):
        opt = options.nth(idx)
        val = (opt.get_attribute("value") or "").strip()
        txt = (opt.inner_text() or "").strip()
        if val.lower() == canonical_value.lower():
            sel.select_option(value=val)
            return True
        if txt.lower().replace("_", " ").replace("-", " ") == target_norm:
            sel.select_option(label=txt)
            return True
    return False


def _select_mode_or_fixture_control(
    page: Page,
    *,
    kind: str,
    target_value: str,
) -> None:
    """Select a mode or fixture via <select> or accessible radio/button fallback."""
    if kind == "mode":
        sel = _find_select_by_label_or_options(
            page,
            re.compile(r"\bmode\b", re.I),
            ("weather", "morning_brief", "focus_hud", "paperzine"),
        )
    else:
        sel = _find_select_by_label_or_options(
            page,
            re.compile(r"\bfixture\b", re.I),
            ("morning_busy", "weather_sunny", "focus_deep_work", "weather_storm"),
        )

    if sel is not None:
        expect(sel).to_be_visible(timeout=10_000)
        assert _select_canonical_option(sel, target_value), (
            f"{kind} <select> does not contain option {target_value!r}"
        )
        return

    token_pat = re.compile(re.escape(target_value).replace("_", r"[_\s-]*"), re.I)
    for role in ("radio", "button"):
        loc = page.get_by_role(role, name=token_pat)
        if loc.count() > 0:
            expect(loc.first).to_be_visible(timeout=10_000)
            loc.first.click(timeout=10_000)
            return

    raise AssertionError(f"Could not locate accessible {kind} selector for {target_value!r}")


def _locate_prompt_textbox(page: Page) -> Locator:
    """Locate the freeform prompt input using accessible role/placeholder/input fallbacks."""
    candidates = (
        page.get_by_role(
            "textbox",
            name=re.compile(r"prompt|ask|custom|instruction|query|voice", re.I),
        ),
        page.get_by_placeholder(
            re.compile(r"prompt|ask|describe|custom|screen|brief|weather", re.I)
        ),
        page.locator("textarea, input[type='text'], input[type='search'], input:not([type])"),
    )
    for loc in candidates:
        visible = loc.locator("visible=true")
        if visible.count() > 0:
            return visible.first
    raise AssertionError("Preview UI did not expose a visible freeform prompt textbox")


def _visible_inspector_text(page: Page) -> str:
    """Collect visible text from inspector containers (<pre>, <code>, <textarea>, tabpanel/body)."""
    chunks: list[str] = []
    for selector in ("pre", "code", "textarea", "[role='tabpanel']"):
        loc = page.locator(selector)
        for idx in range(loc.count()):
            el = loc.nth(idx)
            if el.is_visible():
                if selector == "textarea":
                    chunks.append(el.input_value())
                else:
                    chunks.append(el.inner_text())
    chunks.append(page.locator("body").inner_text())
    return "\n".join(chunks)


def _wait_for_inspector_fingerprints(
    page: Page,
    expected_fingerprints: tuple[str, ...],
    *,
    timeout_ms: int = 5_000,
) -> bool:
    """Wait via Playwright wait_for_function until all fingerprints appear in visible inspector."""
    wait_js = r"""
    (fps) => {
      const chunks = [];
      for (const sel of ['pre', 'code', 'textarea', '[role="tabpanel"]']) {
        for (const el of document.querySelectorAll(sel)) {
          const rect = el.getBoundingClientRect();
          const style = window.getComputedStyle(el);
          if (
            rect.width > 0 &&
            rect.height > 0 &&
            style.visibility !== 'hidden' &&
            style.display !== 'none'
          ) {
            chunks.push(sel === 'textarea' ? (el.value || '') : (el.innerText || ''));
          }
        }
      }
      chunks.push(document.body ? (document.body.innerText || '') : '');
      const joined = chunks.join('\n');
      return fps.every((fp) => joined.includes(fp));
    }
    """
    with contextlib.suppress(PlaywrightTimeoutError, PlaywrightError):
        page.wait_for_function(wait_js, arg=list(expected_fingerprints), timeout=timeout_ms)
        return True
    return False


def _reveal_inspector_section(
    page: Page,
    keywords_pattern: re.Pattern[str],
    expected_fingerprints: tuple[str, ...],
) -> str:
    """Ensure a tabbed or collapsible inspector section is revealed and wait for hydration."""

    def _has_all() -> bool:
        txt = _visible_inspector_text(page)
        return all(fp in txt for fp in expected_fingerprints)

    if _has_all():
        return _visible_inspector_text(page)

    # If a matching <details open> is already expanded, wait for async hydration first so we
    # never collapse it or click unrelated fallback controls while it finishes rendering.
    waited = False
    open_details = page.locator("details[open] > summary").filter(has_text=keywords_pattern)
    if open_details.count() > 0:
        waited = True
        if _wait_for_inspector_fingerprints(page, expected_fingerprints, timeout_ms=5_000):
            return _visible_inspector_text(page)

    # Target ONLY collapsed <details:not([open])> summaries so an open panel is never collapsed.
    triggers = (
        page.locator("details:not([open]) > summary").filter(has_text=keywords_pattern),
        page.get_by_role("tab", name=keywords_pattern),
        page.get_by_role("button", name=keywords_pattern),
    )
    for trig in triggers:
        if trig.count() > 0:
            ctrl = trig.first
            if ctrl.is_visible():
                ctrl.click(timeout=10_000)
                waited = True
                if _wait_for_inspector_fingerprints(page, expected_fingerprints, timeout_ms=5_000):
                    return _visible_inspector_text(page)

    if not waited:
        _wait_for_inspector_fingerprints(page, expected_fingerprints, timeout_ms=5_000)
    return _visible_inspector_text(page)


def _find_parsed_json_block(page: Page, required_keys: tuple[str, ...]) -> dict[str, Any] | None:
    """Scan visible <pre>/<code>/<textarea> blocks for valid JSON matching required_keys."""
    for selector in ("pre", "code", "textarea"):
        loc = page.locator(selector)
        for idx in range(loc.count()):
            el = loc.nth(idx)
            if not el.is_visible():
                continue
            raw = el.input_value() if selector == "textarea" else el.inner_text()
            raw = raw.strip()
            if not raw.startswith("{"):
                continue
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and all(k in parsed for k in required_keys):
                return parsed
    return None


# ---------------------------------------------------------------------------
# WF7 — Preview Launch & Calibrated Spectra 6 Bezel Render
# ---------------------------------------------------------------------------


def test_wf7_preview_launch_and_calibrated_spectra6_bezel_render(
    preview_server_factory: Any,
    playwright_page: tuple[Page, list[str]],
    tmp_path: Path,
) -> None:
    """WF7: Launch Preview UI, render calibrated 800×480 Spectra 6 image, verify AST & 0 errors."""
    page, errors = playwright_page
    srv = preview_server_factory(
        extra_args=("--offline", "--fixture", "morning_busy", "--mode", "morning_brief")
    )

    _goto_preview(page, srv)
    img = _locate_frame_img(page)
    _assert_frame_img_loaded(img, 800, 480)

    preview_path = _save_api_png(srv, "/api/frame/preview", tmp_path / "wf7_preview.png")
    assert_valid_preview_png(preview_path, (800, 480))

    doc_resp = srv.get("/api/document")
    trace_resp = srv.get("/api/trace")
    assert doc_resp.status == 200 and trace_resp.status == 200
    doc = doc_resp.json()
    trace = trace_resp.json()
    assert doc["mode"] == "morning_brief"
    assert_valid_layout_trace(trace, "inky-7.3", (800, 480), doc_dict=doc)

    assert errors == [], f"Unexpected browser console/page errors: {errors}\n{srv.logs()}"


# ---------------------------------------------------------------------------
# WF8 — Virtual Button A Mode Cycle & Button B Force Refresh
# ---------------------------------------------------------------------------


def test_wf8_virtual_button_a_mode_cycle_and_button_b_force_refresh(
    preview_server_factory: Any,
    playwright_page: tuple[Page, list[str]],
    tmp_path: Path,
) -> None:
    """WF8: Click Virtual Button A 3x to cycle ambient modes, then Button B to refresh same mode."""
    page, errors = playwright_page
    srv = preview_server_factory(
        extra_args=("--offline", "--fixture", "morning_busy", "--mode", "weather")
    )

    _goto_preview(page, srv)
    img = _locate_frame_img(page)
    _assert_frame_img_loaded(img, 800, 480)

    init_doc = srv.get("/api/document").json()
    assert init_doc["mode"] == "weather"

    btn_a = _locate_virtual_button(page, "a")
    visited_modes: set[str] = {init_doc["mode"]}
    prev_mode = init_doc["mode"]

    for step in range(3):
        with page.expect_response(
            lambda r: "/api/button/a" in r.url and r.request.method == "POST",
            timeout=15_000,
        ) as resp_info:
            btn_a.click(timeout=10_000)
        assert resp_info.value.status == 200, (
            f"WF8 Button A click {step + 1} returned HTTP {resp_info.value.status}\n{srv.logs()}"
        )

        doc = srv.get("/api/document").json()
        state = srv.get("/api/state").json()
        assert isinstance(state, dict) and state
        state_mode = _extract_state_mode(state)
        active_mode = state_mode or doc["mode"]
        assert active_mode in AMBIENT_MODES
        assert active_mode != prev_mode, (
            f"WF8 Button A click {step + 1} did not change mode (stayed {active_mode!r})"
        )
        if state_mode is not None and state_mode != "auto":
            assert state_mode == doc["mode"]
        visited_modes.add(active_mode)
        prev_mode = active_mode

        _assert_frame_img_loaded(_locate_frame_img(page), 800, 480)

    assert len(visited_modes) >= 3, f"WF8 expected >=3 distinct visited modes, got {visited_modes}"

    # Button B force refresh preserves active mode
    mode_before_b = srv.get("/api/document").json()["mode"]
    btn_b = _locate_virtual_button(page, "b")
    with page.expect_response(
        lambda r: "/api/button/b" in r.url and r.request.method == "POST",
        timeout=15_000,
    ) as b_resp:
        btn_b.click(timeout=10_000)
    assert b_resp.value.status == 200, f"WF8 Button B returned {b_resp.value.status}\n{srv.logs()}"

    doc_after_b = srv.get("/api/document").json()
    trace_after_b = srv.get("/api/trace").json()
    assert doc_after_b["mode"] == mode_before_b
    assert_valid_layout_trace(trace_after_b, "inky-7.3", (800, 480), doc_dict=doc_after_b)

    preview_path = _save_api_png(srv, "/api/frame/preview", tmp_path / "wf8_preview.png")
    assert_valid_preview_png(preview_path, (800, 480))
    _assert_frame_img_loaded(_locate_frame_img(page), 800, 480)

    assert errors == [], f"Unexpected browser console/page errors: {errors}\n{srv.logs()}"


# ---------------------------------------------------------------------------
# WF9 — Virtual Button C Style Toggle & View Mode Switcher (HW / Debug / Preview)
# ---------------------------------------------------------------------------


def test_wf9_virtual_button_c_style_toggle_and_view_mode_switcher(
    preview_server_factory: Any,
    playwright_page: tuple[Page, list[str]],
    tmp_path: Path,
) -> None:
    """WF9: Click Button C 3x across all 3 theme styles, then switch HW/Debug/Preview views."""
    page, errors = playwright_page
    srv = preview_server_factory(
        extra_args=("--offline", "--fixture", "weather_sunny", "--mode", "weather")
    )

    _goto_preview(page, srv)
    _assert_frame_img_loaded(_locate_frame_img(page), 800, 480)

    style0 = srv.get("/api/document").json()["theme"]["style"]
    assert style0 in THEME_STYLES

    btn_c = _locate_virtual_button(page, "c")
    styles_seen: list[str] = []
    prev_style = style0

    for step in range(3):
        with page.expect_response(
            lambda r: "/api/button/c" in r.url and r.request.method == "POST",
            timeout=15_000,
        ) as c_resp:
            btn_c.click(timeout=10_000)
        assert c_resp.value.status == 200, (
            f"WF9 Button C click {step + 1} returned {c_resp.value.status}\n{srv.logs()}"
        )
        style = srv.get("/api/document").json()["theme"]["style"]
        assert style in THEME_STYLES
        assert style != prev_style, f"WF9 Button C click {step + 1} did not change theme.style"
        styles_seen.append(style)
        prev_style = style

    assert set(styles_seen) == set(THEME_STYLES), (
        f"WF9 expected all 3 styles {THEME_STYLES!r}, got {styles_seen!r}"
    )
    assert styles_seen[-1] == style0, f"WF9 3rd Button C click did not wrap back to {style0!r}"

    # Switch UI view: HW Raw -> Debug -> Preview
    preview_path = _save_api_png(srv, "/api/frame/preview", tmp_path / "wf9_preview.png")
    hw_path = _save_api_png(srv, "/api/frame/hw", tmp_path / "wf9_hw.png")
    debug_path = _save_api_png(srv, "/api/frame/debug", tmp_path / "wf9_debug.png")

    _switch_frame_view(page, "hw", 800, 480, srv=srv)
    assert_valid_hw_png(hw_path, (800, 480))

    _switch_frame_view(page, "debug", 800, 480, srv=srv)
    assert_valid_debug_png(debug_path, (800, 480), preview_path=preview_path, min_diff_pixels=20)

    _switch_frame_view(page, "preview", 800, 480, srv=srv)
    assert_valid_preview_png(preview_path, (800, 480))

    assert errors == [], f"Unexpected browser console/page errors: {errors}\n{srv.logs()}"


# ---------------------------------------------------------------------------
# WF10 — Mode, Fixture & Freeform Prompt Runner Workflow
# ---------------------------------------------------------------------------


def test_wf10_mode_fixture_and_freeform_prompt_runner_workflow(
    preview_server_factory: Any,
    playwright_page: tuple[Page, list[str]],
    tmp_path: Path,
) -> None:
    """WF10: Switch Mode+Fixture via UI controls, then submit custom freeform prompt via browser."""
    page, errors = playwright_page
    srv = preview_server_factory(
        extra_args=("--offline", "--fixture", "weather_sunny", "--mode", "weather")
    )

    _goto_preview(page, srv)
    _assert_frame_img_loaded(_locate_frame_img(page), 800, 480)

    # Phase 1: Switch Mode -> focus_hud and Fixture -> focus_deep_work
    # Detect whether a non-prompt explicit Apply/Render button exists before changing <select>s.
    apply_btn = page.get_by_role(
        "button",
        name=re.compile(
            r"^(?:render|apply|update|generate|submit|go)"
            r"(?:\s+(?:screen|view|preview|now|all|settings|frame|mode))?$",
            re.I,
        ),
    )
    fallback_btn = page.get_by_role(
        "button",
        name=re.compile(r"^(?:render|apply|run|generate|submit|go|update)(?:\b.*)?$", re.I),
    ).filter(has_not_text=re.compile(r"\b(?:prompt|ask|voice)\b", re.I))
    explicit_btn = apply_btn if apply_btn.count() > 0 else fallback_btn
    has_explicit_btn = explicit_btn.count() > 0 and explicit_btn.first.is_visible()

    if not has_explicit_btn:
        # Pure auto-render <select> UI: synchronize each selection with its POST /api/render.
        with page.expect_response(
            lambda r: "/api/render" in r.url and r.request.method == "POST",
            timeout=15_000,
        ) as mode_resp:
            _select_mode_or_fixture_control(page, kind="mode", target_value="focus_hud")
        assert mode_resp.value.status == 200, (
            f"WF10 auto-render mode switch returned {mode_resp.value.status}\n{srv.logs()}"
        )
        with page.expect_response(
            lambda r: "/api/render" in r.url and r.request.method == "POST",
            timeout=15_000,
        ) as fix_resp:
            _select_mode_or_fixture_control(page, kind="fixture", target_value="focus_deep_work")
        assert fix_resp.value.status == 200, (
            f"WF10 auto-render fixture switch returned {fix_resp.value.status}\n{srv.logs()}"
        )
    else:
        render_responses: list[Response] = []

        def _capture_render(resp: Response) -> None:
            if "/api/render" in resp.url and resp.request.method == "POST":
                render_responses.append(resp)

        page.on("response", _capture_render)
        try:
            _select_mode_or_fixture_control(page, kind="mode", target_value="focus_hud")
            _select_mode_or_fixture_control(page, kind="fixture", target_value="focus_deep_work")

            already_switched = (
                any(r.status == 200 for r in render_responses)
                and srv.get("/api/document").json().get("mode") == "focus_hud"
            )
            if not already_switched:
                with page.expect_response(
                    lambda r: "/api/render" in r.url and r.request.method == "POST",
                    timeout=15_000,
                ) as p1_resp:
                    explicit_btn.first.click(timeout=10_000)
                assert p1_resp.value.status == 200, (
                    f"WF10 Phase 1 POST /api/render returned {p1_resp.value.status}\n{srv.logs()}"
                )
        finally:
            page.remove_listener("response", _capture_render)

    doc_p1 = srv.get("/api/document").json()
    trace_p1 = srv.get("/api/trace").json()
    assert doc_p1["mode"] == "focus_hud", f"WF10 Phase 1 expected focus_hud, got {doc_p1['mode']!r}"
    assert_valid_layout_trace(trace_p1, "inky-7.3", (800, 480), doc_dict=doc_p1)
    _assert_frame_img_loaded(_locate_frame_img(page), 800, 480)

    # Phase 2: Freeform prompt submission
    prompt_text = "Spectra 6 deep focus sprint with telemetry checklist"
    mode_sel = _find_select_by_label_or_options(
        page,
        re.compile(r"\bmode\b", re.I),
        ("weather", "morning_brief", "focus_hud", "paperzine"),
    )

    prompt_responses: list[Response] = []
    observed_p2_payloads: list[str] = []

    def _is_prompt_render(r: Response) -> bool:
        return (
            "/api/render" in r.url
            and r.request.method == "POST"
            and "Spectra 6 deep focus sprint" in (r.request.post_data or "")
        )

    def _on_p2_response(r: Response) -> None:
        if "/api/render" in r.url and r.request.method == "POST":
            observed_p2_payloads.append(r.request.post_data or "")
            if _is_prompt_render(r):
                prompt_responses.append(r)

    page.on("response", _on_p2_response)
    try:
        # Fill the prompt textbox BEFORE selecting "prompt" when already visible so any
        # onchange auto-render on mode_sel already includes the prompt text.
        textbox: Locator | None = None
        with contextlib.suppress(AssertionError):
            textbox = _locate_prompt_textbox(page)
            textbox.fill(prompt_text, timeout=10_000)

        if mode_sel is not None:
            _select_canonical_option(mode_sel, "prompt")

        if textbox is None:
            textbox = _locate_prompt_textbox(page)
            textbox.fill(prompt_text, timeout=10_000)

        # Prefer a submit button inside the same <form> as the prompt textbox; otherwise prefer
        # a prompt-specific button ahead of generic Render/Apply controls.
        form_btn = textbox.locator(
            "xpath=ancestor::form[1]//button | ancestor::form[1]//input[@type='submit']"
        )
        prompt_btn = page.get_by_role(
            "button",
            name=re.compile(r"\b(?:run\s*prompt|send\s*prompt|ask|send)\b", re.I),
        )
        page_btn = page.get_by_role(
            "button",
            name=re.compile(r"\b(?:generate|render|run|submit|go|apply)\b", re.I),
        )

        if prompt_responses:
            p2_response = prompt_responses[-1]
        else:
            try:
                with page.expect_response(_is_prompt_render, timeout=15_000) as p2_resp:
                    if form_btn.count() > 0 and form_btn.first.is_visible():
                        form_btn.first.click(timeout=10_000)
                    elif prompt_btn.count() > 0 and prompt_btn.first.is_visible():
                        prompt_btn.first.click(timeout=10_000)
                    elif page_btn.count() > 0 and page_btn.first.is_visible():
                        page_btn.first.click(timeout=10_000)
                    else:
                        textbox.press("Enter")
                p2_response = p2_resp.value
            except PlaywrightTimeoutError as exc:
                raise AssertionError(
                    "WF10 expected prompt text in POST /api/render payload, "
                    f"observed payloads: {observed_p2_payloads!r}\n{srv.logs()}"
                ) from exc
    finally:
        page.remove_listener("response", _on_p2_response)

    assert p2_response.status == 200, (
        f"WF10 prompt POST /api/render failed with {p2_response.status}\n{srv.logs()}"
    )
    post_data = p2_response.request.post_data or ""
    assert "Spectra 6 deep focus sprint" in post_data, (
        f"WF10 expected prompt text in POST /api/render payload, got: {post_data!r}"
    )

    doc_p2 = srv.get("/api/document").json()
    trace_p2 = srv.get("/api/trace").json()
    assert_valid_layout_trace(trace_p2, "inky-7.3", (800, 480), doc_dict=doc_p2)
    preview_path = _save_api_png(srv, "/api/frame/preview", tmp_path / "wf10_prompt_preview.png")
    assert_valid_preview_png(preview_path, (800, 480))
    _assert_frame_img_loaded(_locate_frame_img(page), 800, 480)

    assert errors == [], f"Unexpected browser console/page errors: {errors}\n{srv.logs()}"


# ---------------------------------------------------------------------------
# WF11 — Live JSON AST & LayoutTrace Inspector
# ---------------------------------------------------------------------------


def test_wf11_live_json_ast_and_layout_trace_inspector(
    preview_server_factory: Any,
    playwright_page: tuple[Page, list[str]],
) -> None:
    """WF11: Inspect live AST & LayoutTrace in UI and confirm live browser update on Button A."""
    page, errors = playwright_page
    srv = preview_server_factory(
        extra_args=("--offline", "--fixture", "morning_busy", "--mode", "morning_brief")
    )

    _goto_preview(page, srv)
    _assert_frame_img_loaded(_locate_frame_img(page), 800, 480)

    doc = srv.get("/api/document").json()
    trace = srv.get("/api/trace").json()
    assert_valid_layout_trace(trace, "inky-7.3", (800, 480), doc_dict=doc)

    # Reveal & verify JSON AST inspector
    ast_fingerprints = (doc["root_id"], doc["mode"], doc["title"], doc["components"][-1]["id"])
    ast_text = _reveal_inspector_section(
        page,
        re.compile(r"\b(?:ast|document|ui_document|surface|json)\b", re.I),
        ast_fingerprints,
    )
    for fp in ast_fingerprints:
        assert fp in ast_text, f"WF11 AST inspector missing fingerprint {fp!r}"

    parsed_ast = _find_parsed_json_block(page, ("root_id", "components"))
    if parsed_ast is not None:
        assert parsed_ast["root_id"] == doc["root_id"]
        assert parsed_ast["mode"] == doc["mode"]
        assert len(parsed_ast["components"]) == len(doc["components"])

    # Reveal & verify LayoutTrace inspector
    trace_fingerprints = (
        trace["profile"],
        str(trace["canvas_width"]),
        str(trace["canvas_height"]),
        trace["nodes"][0]["id"],
    )
    trace_text = _reveal_inspector_section(
        page,
        re.compile(r"\b(?:trace|layout_trace|layout\s+trace|metrics)\b", re.I),
        trace_fingerprints,
    )
    for fp in trace_fingerprints:
        assert fp in trace_text, f"WF11 LayoutTrace inspector missing fingerprint {fp!r}"
    assert any(
        token in trace_text for token in ("utilization_pct", "node_count", str(trace["node_count"]))
    ), "WF11 LayoutTrace inspector missing node/utilization metric"

    parsed_trace = _find_parsed_json_block(page, ("canvas_width", "nodes"))
    if parsed_trace is not None:
        assert parsed_trace["canvas_width"] == trace["canvas_width"]
        assert parsed_trace["node_count"] == trace["node_count"]

    # Live-update proof: click Virtual Button A and confirm inspector updates to new document
    btn_a = _locate_virtual_button(page, "a")
    with page.expect_response(
        lambda r: "/api/button/a" in r.url and r.request.method == "POST",
        timeout=15_000,
    ) as a_resp:
        btn_a.click(timeout=10_000)
    assert a_resp.value.status == 200

    doc2 = srv.get("/api/document").json()
    assert doc2["mode"] != doc["mode"], "WF11 Button A did not switch document mode"

    _reveal_inspector_section(
        page,
        re.compile(r"\b(?:ast|document|ui_document|surface|json)\b", re.I),
        (doc2["mode"], doc2["title"]),
    )
    expect(page.locator("body")).to_contain_text(doc2["mode"], timeout=10_000)
    expect(page.locator("body")).to_contain_text(doc2["title"], timeout=10_000)

    # If the page renders a raw JSON AST block, verify it also updated (not stale behind header).
    if _find_parsed_json_block(page, ("root_id", "components")) is not None:
        wait_ast_js = r"""
        ({ expectedMode, expectedRootId }) => {
          for (const sel of ['pre', 'code', 'textarea']) {
            for (const el of document.querySelectorAll(sel)) {
              const rect = el.getBoundingClientRect();
              const style = window.getComputedStyle(el);
              if (
                rect.width <= 0 ||
                rect.height <= 0 ||
                style.visibility === 'hidden' ||
                style.display === 'none'
              ) {
                continue;
              }
              const raw = (sel === 'textarea' ? (el.value || '') : (el.innerText || '')).trim();
              if (!raw.startsWith('{')) continue;
              try {
                const parsed = JSON.parse(raw);
                if (
                  parsed &&
                  typeof parsed === 'object' &&
                  'root_id' in parsed &&
                  'components' in parsed &&
                  parsed.mode === expectedMode &&
                  parsed.root_id === expectedRootId
                ) {
                  return true;
                }
              } catch (_) {}
            }
          }
          return false;
        }
        """
        with contextlib.suppress(PlaywrightTimeoutError, PlaywrightError):
            page.wait_for_function(
                wait_ast_js,
                arg={"expectedMode": doc2["mode"], "expectedRootId": doc2["root_id"]},
                timeout=5_000,
            )
        ast_json2 = _find_parsed_json_block(page, ("root_id", "components"))
        assert ast_json2 is not None, "WF11 AST JSON block disappeared after Button A"
        assert ast_json2["mode"] == doc2["mode"], (
            f"WF11 AST JSON block is stale after Button A: "
            f"expected mode {doc2['mode']!r}, got {ast_json2['mode']!r}"
        )
        assert ast_json2["root_id"] == doc2["root_id"], (
            f"WF11 AST JSON block root_id mismatch after Button A: "
            f"expected {doc2['root_id']!r}, got {ast_json2['root_id']!r}"
        )

    assert errors == [], f"Unexpected browser console/page errors: {errors}\n{srv.logs()}"


# ---------------------------------------------------------------------------
# WF12 — Multi-Resolution Responsive Preview (4.0" & 13.3") & Button D Resilience
# ---------------------------------------------------------------------------


def test_wf12_multi_resolution_responsive_preview_and_button_d_resilience(
    preview_server_factory: Any,
    playwright_page: tuple[Page, list[str]],
    tmp_path: Path,
) -> None:
    """WF12: Verify inky-4.0 (600×400) & inky-13.3 (1600×1200) responsive preview + Button D."""
    page, errors = playwright_page

    # Part 1: Compact inky-4.0 (600×400)
    srv_small = preview_server_factory(
        extra_args=(
            "--offline",
            "--fixture",
            "commute_rainy",
            "--mode",
            "commute_glance",
            "--display",
            "inky-4.0",
        )
    )
    _goto_preview(page, srv_small)
    _assert_frame_img_loaded(_locate_frame_img(page), 600, 400)

    small_doc = srv_small.get("/api/document").json()
    small_trace = srv_small.get("/api/trace").json()
    assert_valid_layout_trace(small_trace, "inky-4.0", (600, 400), doc_dict=small_doc)
    assert_valid_preview_png(
        _save_api_png(srv_small, "/api/frame/preview", tmp_path / "wf12_small_preview.png"),
        (600, 400),
    )
    assert_valid_hw_png(
        _save_api_png(srv_small, "/api/frame/hw", tmp_path / "wf12_small_hw.png"),
        (600, 400),
    )

    # Part 2: Large inky-13.3 (1600×1200 inside 1280×900 viewport -> verify naturalWidth/Height)
    srv_large = preview_server_factory(
        extra_args=(
            "--offline",
            "--fixture",
            "paperzine_space",
            "--mode",
            "paperzine",
            "--display",
            "inky-13.3",
        )
    )
    _goto_preview(page, srv_large)
    _assert_frame_img_loaded(_locate_frame_img(page), 1600, 1200)

    large_doc = srv_large.get("/api/document").json()
    large_trace = srv_large.get("/api/trace").json()
    assert_valid_layout_trace(large_trace, "inky-13.3", (1600, 1200), doc_dict=large_doc)
    assert_valid_preview_png(
        _save_api_png(srv_large, "/api/frame/preview", tmp_path / "wf12_large_preview.png"),
        (1600, 1200),
    )
    assert_valid_hw_png(
        _save_api_png(srv_large, "/api/frame/hw", tmp_path / "wf12_large_hw.png"),
        (1600, 1200),
    )

    # Part 3: Virtual Button D resilience in offline web simulator
    btn_d = _locate_virtual_button(page, "d")
    with page.expect_response(
        lambda r: "/api/button/d" in r.url and r.request.method == "POST",
        timeout=15_000,
    ) as d_resp:
        btn_d.click(timeout=10_000)
    assert d_resp.value.status == 200, (
        f"WF12 Button D returned HTTP {d_resp.value.status}\n{srv_large.logs()}"
    )
    d_ct = d_resp.value.headers.get("content-type", "")
    assert "application/json" in d_ct.lower(), (
        f"WF12 Button D returned unexpected Content-Type: {d_ct!r}\n{srv_large.logs()}"
    )

    state_after_d = srv_large.get("/api/state")
    doc_after_d = srv_large.get("/api/document")
    assert state_after_d.status == 200 and isinstance(state_after_d.json(), dict)
    assert doc_after_d.status == 200 and isinstance(doc_after_d.json(), dict)
    _assert_frame_img_loaded(_locate_frame_img(page), 1600, 1200)

    assert errors == [], (
        f"Unexpected browser console/page errors: {errors}\n"
        f"Small logs:\n{srv_small.logs()}\nLarge logs:\n{srv_large.logs()}"
    )
