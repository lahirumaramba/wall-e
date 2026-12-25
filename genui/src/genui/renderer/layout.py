"""Two-pass deterministic constraint layout solver for Spectra 6 e-ink surfaces."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from genui.config import DisplayProfile
from genui.renderer.fonts import (
    FontLike,
    font_for_variant,
    get_font,
    line_height,
    measure_text,
    scale_font_size,
    scale_px,
    truncate_line,
    wrap_text,
)
from genui.renderer.qr import qr_min_pixel_size, select_qr_version
from genui.schema.catalog import (
    CONTAINER_TYPES,
    BadgeComponent,
    BannerComponent,
    BarChartComponent,
    CardComponent,
    ChecklistComponent,
    ColumnComponent,
    Component,
    DividerComponent,
    GridComponent,
    HeaderComponent,
    KeyValueListComponent,
    KpiMetricComponent,
    ProgressBarComponent,
    QrCodeComponent,
    QuoteComponent,
    RowComponent,
    SparklineComponent,
    SurfaceDocument,
    TextComponent,
    ThemeSpec,
    TimelineComponent,
    TimelineEvent,
    WeatherHeroComponent,
)

MAX_LAYOUT_DEPTH: int = 16


class Rect(BaseModel):
    """Non-negative integer bounding box in canvas pixel coordinates."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    w: int = Field(ge=0)
    h: int = Field(ge=0)

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def area(self) -> int:
        return self.w * self.h

    @property
    def is_empty(self) -> bool:
        return self.w <= 0 or self.h <= 0

    def contains(self, other: Rect) -> bool:
        """Return True iff ``other`` lies completely within ``self``."""
        return (
            other.x >= self.x
            and other.y >= self.y
            and other.right <= self.right
            and other.bottom <= self.bottom
        )

    def intersects(self, other: Rect) -> bool:
        """Return True iff ``self`` and ``other`` have positive overlapping area."""
        if self.is_empty or other.is_empty:
            return False
        return (
            self.x < other.right
            and other.x < self.right
            and self.y < other.bottom
            and other.y < self.bottom
        )

    def inset(
        self,
        left: int,
        top: int | None = None,
        right: int | None = None,
        bottom: int | None = None,
    ) -> Rect:
        """Return a safely clamped inset Rect (never negative dimensions)."""
        t = left if top is None else top
        r = left if right is None else right
        b = t if bottom is None else bottom
        nx = min(self.right, self.x + max(0, left))
        ny = min(self.bottom, self.y + max(0, t))
        nw = max(0, self.right - max(0, r) - nx)
        nh = max(0, self.bottom - max(0, b) - ny)
        return Rect(x=nx, y=ny, w=nw, h=nh)


class LayoutWarning(BaseModel):
    """Structured diagnostic emitted during layout solving."""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    kind: str
    message: str


class NodeTrace(BaseModel):
    """Per-node placement and typography trace."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: str
    rect: Rect
    truncated: bool = False
    font_size: int | None = None


class LayoutTrace(BaseModel):
    """Machine-readable trace of an entire solved frame."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    profile: str
    canvas_width: int = Field(gt=0)
    canvas_height: int = Field(gt=0)
    node_count: int = Field(ge=0)
    truncated_count: int = Field(ge=0)
    utilization_pct: float = Field(ge=0.0, le=100.0)
    nodes: list[NodeTrace] = Field(default_factory=list)
    warnings: list[LayoutWarning] = Field(default_factory=list)


class LayoutResult(BaseModel):
    """Solved bounding boxes and structured layout trace."""

    model_config = ConfigDict(extra="forbid")

    boxes: dict[str, Rect] = Field(default_factory=dict)
    trace: LayoutTrace


# ---------------------------------------------------------------------------
# Shared Chrome & Typography Metric Helpers (1:1 parity with painter.py)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CardChrome:
    """Exact pixel geometry for a CardComponent's border, header bar, and body rect."""

    border_px: int
    header_h: int
    desired_header_h: int
    pad_x: int
    pad_y: int
    framed_rect: Rect
    header_rect: Rect
    content_rect: Rect
    compacted: bool


def card_title_font(theme: ThemeSpec, scale: float) -> tuple[FontLike, int, int]:
    """Return ``(font, px_size, line_height)`` for CardComponent header titles."""
    family = "serif" if theme.style == "editorial" else "sans"
    px = scale_font_size(15, scale, min_px=9)
    font = get_font(family, "bold", px)
    return (font, px, line_height(font, 1.18))


def card_badge_font(scale: float) -> tuple[FontLike, int, int]:
    """Return ``(font, px_size, line_height)`` for CardComponent header badges."""
    px = scale_font_size(10, scale, min_px=8)
    font = get_font("sans", "bold", px)
    return (font, px, line_height(font, 1.12))


def compute_card_header_height(comp: CardComponent, theme: ThemeSpec, scale: float) -> int:
    """Compute exact desired CardComponent header height shared by layout & painter."""
    if comp.title is None and comp.badge is None:
        return 0
    _, _, title_lh = card_title_font(theme, scale)
    _, _, badge_lh = card_badge_font(scale)
    badge_pill_h = badge_lh + scale_px(4, scale)
    return max(title_lh, badge_pill_h) + scale_px(8, scale)


def card_border_width(comp: CardComponent, theme: ThemeSpec, scale: float) -> int:
    """Return desired CardComponent outer border thickness shared by layout and painter."""
    if comp.border_width <= 0:
        return 0
    raw = scale_px(comp.border_width, scale, min_px=1)
    if theme.style == "poster":
        return max(raw, scale_px(2, scale))
    return raw


def compute_card_chrome(
    comp: CardComponent, rect: Rect, theme: ThemeSpec, scale: float
) -> CardChrome:
    """Compute clamped border, header, and content rects for a CardComponent."""
    raw_border = card_border_width(comp, theme, scale)
    max_border = min(rect.w // 2, rect.h // 2)
    border_px = min(raw_border, max_border)
    compacted = border_px < raw_border

    framed = rect.inset(border_px)
    desired_header_h = compute_card_header_height(comp, theme, scale)
    header_h = min(desired_header_h, framed.h) if desired_header_h > 0 else 0
    if header_h < desired_header_h:
        compacted = True

    header_rect = Rect(x=framed.x, y=framed.y, w=framed.w, h=header_h)
    body_rect = Rect(
        x=framed.x,
        y=framed.y + header_h,
        w=framed.w,
        h=max(0, framed.h - header_h),
    )

    desired_pad = scale_px(comp.padding, scale, min_px=2)
    pad_x = min(desired_pad, body_rect.w // 2)
    pad_y = min(desired_pad, body_rect.h // 2)
    if pad_x < desired_pad or pad_y < desired_pad:
        compacted = True

    content_rect = body_rect.inset(pad_x, pad_y, pad_x, pad_y)
    return CardChrome(
        border_px=border_px,
        header_h=header_h,
        desired_header_h=desired_header_h,
        pad_x=pad_x,
        pad_y=pad_y,
        framed_rect=framed,
        header_rect=header_rect,
        content_rect=content_rect,
        compacted=compacted,
    )


def checklist_metrics(compact: bool, scale: float) -> tuple[FontLike, int, int, int]:
    """Return ``(item_font, item_px, item_lh, row_pitch)`` for ChecklistComponent."""
    base_px = 12 if compact else 13
    px = scale_font_size(base_px, scale, min_px=8)
    font = get_font("sans", "regular", px)
    lh = line_height(font, 1.18 if compact else 1.24)
    gap = scale_px(3 if compact else 6, scale)
    return (font, px, lh, lh + gap)


def kv_metrics(compact: bool, scale: float) -> tuple[FontLike, int, int, int]:
    """Return ``(row_font, row_px, row_lh, row_pitch)`` for KeyValueListComponent."""
    base_px = 12 if compact else 13
    px = scale_font_size(base_px, scale, min_px=8)
    font = get_font("sans", "regular", px)
    lh = line_height(font, 1.18 if compact else 1.24)
    pad = scale_px(4 if compact else 8, scale)
    return (font, px, lh, lh + pad)


def timeline_event_height(ev: TimelineEvent, scale: float) -> int:
    """Compute exact vertical pitch for a single TimelineEvent."""
    ev_font = get_font("sans", "bold", scale_font_size(13, scale, min_px=8))
    sub_font = get_font("sans", "regular", scale_font_size(11, scale, min_px=8))
    h = line_height(ev_font, 1.2)
    if ev.subtitle:
        h += line_height(sub_font, 1.15)
    return h + scale_px(6, scale)


def list_title_height(title: str | None, scale: float) -> int:
    """Compute exact optional section title height for checklist/timeline/key_value_list."""
    if not title:
        return 0
    font = get_font("sans", "bold", scale_font_size(13, scale, min_px=9))
    return line_height(font, 1.2) + scale_px(5, scale)


# ---------------------------------------------------------------------------
# Internal Intrinsic Metrics & 1D Distribution Math
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _IntrinsicMetrics:
    min_w: int
    min_h: int
    pref_w: int
    pref_h: int
    flex_w: bool
    flex_h: bool
    font_size: int | None = None


def _proportional_ints(budget: int, weights: Sequence[float]) -> list[int]:
    """Divide integer ``budget >= 0`` across ``weights`` via deterministic largest-remainder."""
    n = len(weights)
    if n == 0:
        return []
    if budget <= 0:
        return [0] * n

    clean_weights = [w if (math.isfinite(w) and w > 0.0) else 0.0 for w in weights]
    max_w = max(clean_weights, default=0.0)
    if max_w <= 0.0:
        scaled = [1.0] * n
        total_w = float(n)
    else:
        scaled = [w / max_w for w in clean_weights]
        total_w = sum(scaled)

    raw = [budget * (w / total_w) for w in scaled]
    floors = [int(math.floor(v)) for v in raw]
    rem = budget - sum(floors)
    if rem > 0:
        order = sorted(range(n), key=lambda i: (-(raw[i] - floors[i]), i))
        for i in order[:rem]:
            floors[i] += 1
    return floors


def _distribute_1d(
    origin: int,
    total: int,
    mins: Sequence[int],
    prefs: Sequence[int],
    flex: Sequence[bool],
    gap: int,
    weights: Sequence[float] | None,
    *,
    expand_flex: bool = True,
) -> tuple[list[tuple[int, int]], bool, bool]:
    """Allocate non-overlapping 1D ``(pos, span)`` intervals inside ``[origin, origin+total]``.

    Returns ``(intervals, compacted_flag, overflow_flag)``.
    """
    k = len(mins)
    if k == 0:
        return ([], False, False)

    total = max(0, total)
    eff_gap = max(0, gap)
    compacted = False
    overflow = False

    sum_mins = sum(max(0, m) for m in mins)
    if k > 1 and eff_gap > 0:
        if total - eff_gap * (k - 1) < sum_mins:
            max_gap_for_min = max(0, (total - sum_mins) // (k - 1))
            if max_gap_for_min < eff_gap:
                eff_gap = max_gap_for_min
                compacted = True
        if eff_gap * (k - 1) > total:
            eff_gap = total // (k - 1)
            compacted = True

    avail = max(0, total - eff_gap * max(0, k - 1))
    clean_mins = [max(0, m) for m in mins]
    clean_prefs = [max(clean_mins[i], prefs[i]) for i in range(k)]

    if weights is not None and len(weights) == k:
        alloc = _proportional_ints(avail, weights)
        if avail < sum_mins:
            overflow = True
    elif sum(clean_prefs) <= avail:
        alloc = list(clean_prefs)
        surplus = avail - sum(alloc)
        if surplus > 0 and expand_flex:
            flex_idx = [i for i, f in enumerate(flex) if f]
            if flex_idx:
                extra = _proportional_ints(surplus, [max(1, alloc[i]) for i in flex_idx])
                for idx, add in zip(flex_idx, extra, strict=True):
                    alloc[idx] += add
    elif sum_mins <= avail:
        deltas = [max(0, clean_prefs[i] - clean_mins[i]) for i in range(k)]
        extra = _proportional_ints(avail - sum_mins, deltas)
        alloc = [clean_mins[i] + extra[i] for i in range(k)]
    else:
        overflow = True
        alloc = _proportional_ints(avail, [max(1, m) for m in clean_mins])

    # Sequential clamped placement guaranteeing zero overlap & strict containment.
    intervals: list[tuple[int, int]] = []
    cursor = origin
    limit = origin + total
    for span in alloc:
        pos = min(cursor, limit)
        clamped = max(0, min(span, limit - pos))
        intervals.append((pos, clamped))
        cursor = pos + clamped + eff_gap
    return (intervals, compacted, overflow)


def _sanitize_weights(
    node_id: str,
    raw_weights: object,
    raw_child_count: int,
    kept_indices: list[int],
    warnings: list[LayoutWarning],
) -> list[float] | None:
    """Align container weights to surviving child indices, rejecting malformed/mismatched specs."""
    if raw_weights is None:
        return None
    if not isinstance(raw_weights, (list, tuple)):
        warnings.append(
            LayoutWarning(
                node_id=node_id,
                kind="invalid_weights",
                message=(
                    f"Container '{node_id}' has non-sequence weights ({type(raw_weights).__name__})"
                ),
            )
        )
        return None
    if len(raw_weights) != raw_child_count:
        warnings.append(
            LayoutWarning(
                node_id=node_id,
                kind="invalid_weights",
                message=(
                    f"Container '{node_id}' weights length ({len(raw_weights)}) "
                    f"does not match children length ({raw_child_count})"
                ),
            )
        )
        return None
    if not kept_indices:
        return None
    aligned: list[float] = []
    for idx in kept_indices:
        w = raw_weights[idx]
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not math.isfinite(w) or w <= 0:
            warnings.append(
                LayoutWarning(
                    node_id=node_id,
                    kind="invalid_weights",
                    message=f"Container '{node_id}' contains invalid weight at index {idx}",
                )
            )
            return None
        aligned.append(float(w))
    return aligned


@dataclass(frozen=True, slots=True)
class SanitizedTree:
    """Clean, acyclic, single-parent tree shared identically by layout and painter."""

    comp_map: dict[str, Component]
    preorder: list[str]
    children: dict[str, list[str]]
    weights: dict[str, list[float] | None]
    warnings: list[LayoutWarning]


def sanitize_document_tree(doc: SurfaceDocument) -> SanitizedTree:
    """Build a clean, acyclic, single-parent tree from ``doc.root_id`` in iterative pre-order."""
    warnings: list[LayoutWarning] = []
    comp_map: dict[str, Component] = {}
    tree_children: dict[str, list[str]] = {}
    tree_weights: dict[str, list[float] | None] = {}

    raw_components = doc.components if isinstance(doc.components, (list, tuple)) else ()
    for comp in raw_components:
        cid = getattr(comp, "id", None)
        if not isinstance(cid, str):
            continue
        if cid in comp_map:
            warnings.append(
                LayoutWarning(
                    node_id=cid,
                    kind="duplicate_id",
                    message=f"Duplicate component id '{cid}' ignored",
                )
            )
            continue
        comp_map[cid] = comp

    root_id = doc.root_id
    if not isinstance(root_id, str) or root_id not in comp_map:
        warnings.append(
            LayoutWarning(
                node_id=str(root_id),
                kind="invalid_root",
                message=f"Root component '{root_id}' is missing",
            )
        )
        return SanitizedTree(
            comp_map=comp_map,
            preorder=[],
            children=tree_children,
            weights=tree_weights,
            warnings=warnings,
        )

    root_comp = comp_map[root_id]
    if root_comp.type not in CONTAINER_TYPES:
        warnings.append(
            LayoutWarning(
                node_id=root_id,
                kind="invalid_root",
                message=(
                    f"Root component '{root_id}' has leaf type '{root_comp.type}'; laying out solo"
                ),
            )
        )

    visited: set[str] = {root_id}
    preorder: list[str] = []
    # Explicit iterative DFS stack: (node_id, depth, ancestors_frozenset)
    stack: list[tuple[str, int, frozenset[str]]] = [(root_id, 1, frozenset({root_id}))]

    while stack:
        nid, depth, ancestors = stack.pop()
        preorder.append(nid)
        comp = comp_map[nid]
        if comp.type not in CONTAINER_TYPES:
            tree_children[nid] = []
            tree_weights[nid] = None
            continue

        raw_children_obj = getattr(comp, "children", None)
        if raw_children_obj is None:
            raw_children: Sequence[object] = ()
        elif isinstance(raw_children_obj, (list, tuple)):
            raw_children = raw_children_obj
        else:
            warnings.append(
                LayoutWarning(
                    node_id=nid,
                    kind="invalid_children",
                    message=(
                        f"Container '{nid}' has non-sequence children "
                        f"({type(raw_children_obj).__name__})"
                    ),
                )
            )
            raw_children = ()

        kept: list[str] = []
        kept_indices: list[int] = []
        for idx, cid_obj in enumerate(raw_children):
            if not isinstance(cid_obj, str):
                warnings.append(
                    LayoutWarning(
                        node_id=nid,
                        kind="dangling_child",
                        message=f"Skipped non-string child reference '{cid_obj}'",
                    )
                )
                continue
            cid = cid_obj
            if cid == nid or cid in ancestors:
                warnings.append(
                    LayoutWarning(
                        node_id=nid,
                        kind="cycle_broken",
                        message=f"Skipped cyclic child reference '{cid}'",
                    )
                )
                continue
            if cid not in comp_map:
                warnings.append(
                    LayoutWarning(
                        node_id=nid,
                        kind="dangling_child",
                        message=f"Skipped missing child '{cid}'",
                    )
                )
                continue
            if cid in visited:
                warnings.append(
                    LayoutWarning(
                        node_id=nid,
                        kind="shared_child",
                        message=f"Skipped shared/duplicate child '{cid}'",
                    )
                )
                continue
            if depth >= MAX_LAYOUT_DEPTH:
                warnings.append(
                    LayoutWarning(
                        node_id=cid,
                        kind="depth_limit",
                        message=(
                            f"Skipped child '{cid}' exceeding max layout depth {MAX_LAYOUT_DEPTH}"
                        ),
                    )
                )
                continue
            visited.add(cid)
            kept.append(cid)
            kept_indices.append(idx)

        tree_children[nid] = kept
        raw_weights = getattr(comp, "weights", None)
        tree_weights[nid] = _sanitize_weights(
            nid, raw_weights, len(raw_children), kept_indices, warnings
        )

        # Push in reverse order so DFS pops children left-to-right.
        next_ancestors = ancestors | {nid}
        for cid in reversed(kept):
            stack.append((cid, depth + 1, next_ancestors | {cid}))

    for cid in comp_map:
        if cid not in visited:
            warnings.append(
                LayoutWarning(
                    node_id=cid,
                    kind="orphan_node",
                    message=f"Component '{cid}' is unreachable from root",
                )
            )

    return SanitizedTree(
        comp_map=comp_map,
        preorder=preorder,
        children=tree_children,
        weights=tree_weights,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Two-Pass Constraint Solver
# ---------------------------------------------------------------------------


class _LayoutSolver:
    """Stateful single-run two-pass layout solver."""

    def __init__(self, doc: SurfaceDocument, profile: DisplayProfile) -> None:
        self.doc = doc
        self.profile = profile
        self.theme = doc.theme
        self.scale = profile.scale
        self.warnings: list[LayoutWarning] = []
        self.comp_map: dict[str, Component] = {}
        self.tree_children: dict[str, list[str]] = {}
        self.tree_weights: dict[str, list[float] | None] = {}
        self.metrics_cache: dict[tuple[str, int], _IntrinsicMetrics] = {}
        self.boxes: dict[str, Rect] = {}
        self.node_traces: list[NodeTrace] = []

    def _warn(self, node_id: str, kind: str, message: str) -> None:
        self.warnings.append(LayoutWarning(node_id=node_id, kind=kind, message=message))

    def _sc(self, base_px: int, *, min_px: int = 1) -> int:
        return scale_px(base_px, self.scale, min_px=min_px)

    def _sc0(self, base_px: int) -> int:
        return scale_px(base_px, self.scale, min_px=1) if base_px > 0 else 0

    def _sf(self, base_px: int, *, min_px: int = 8) -> int:
        return scale_font_size(base_px, self.scale, min_px=min_px)

    # ------------------------------------------------------------------
    # Pre-Pass: Defensive Tree Sanitization
    # ------------------------------------------------------------------

    def _sanitize_tree(self) -> list[str]:
        """Populate solver tree state via the shared ``sanitize_document_tree`` pre-pass."""
        sanitized = sanitize_document_tree(self.doc)
        self.comp_map = sanitized.comp_map
        self.tree_children = sanitized.children
        self.tree_weights = sanitized.weights
        self.warnings.extend(sanitized.warnings)
        return sanitized.preorder

    # ------------------------------------------------------------------
    # Pass 1: Bottom-Up Intrinsic Measurement
    # ------------------------------------------------------------------

    def _measure(self, node_id: str, avail_w: int) -> _IntrinsicMetrics:
        clamped_w = max(0, avail_w)
        key = (node_id, clamped_w)
        cached = self.metrics_cache.get(key)
        if cached is not None:
            return cached

        comp = self.comp_map[node_id]
        metrics = self._measure_uncached(comp, clamped_w)
        self.metrics_cache[key] = metrics
        return metrics

    def _measure_uncached(self, comp: Component, avail_w: int) -> _IntrinsicMetrics:
        if isinstance(comp, ColumnComponent):
            return self._measure_column(comp, avail_w)
        if isinstance(comp, RowComponent):
            return self._measure_row(comp, avail_w)
        if isinstance(comp, GridComponent):
            return self._measure_grid(comp, avail_w)
        if isinstance(comp, CardComponent):
            return self._measure_card(comp, avail_w)
        if isinstance(comp, HeaderComponent):
            return self._measure_header(comp, avail_w)
        if isinstance(comp, TextComponent):
            return self._measure_text(comp, avail_w)
        if isinstance(comp, BadgeComponent):
            return self._measure_badge(comp)
        if isinstance(comp, BannerComponent):
            return self._measure_banner(comp, avail_w)
        if isinstance(comp, QuoteComponent):
            return self._measure_quote(comp, avail_w)
        if isinstance(comp, DividerComponent):
            return self._measure_divider(comp, avail_w)
        if isinstance(comp, KpiMetricComponent):
            return self._measure_kpi(comp)
        if isinstance(comp, WeatherHeroComponent):
            return self._measure_weather_hero(comp)
        if isinstance(comp, SparklineComponent):
            return self._measure_sparkline(comp, avail_w)
        if isinstance(comp, BarChartComponent):
            return self._measure_bar_chart(comp)
        if isinstance(comp, ProgressBarComponent):
            return self._measure_progress_bar(comp)
        if isinstance(comp, ChecklistComponent):
            return self._measure_checklist(comp, avail_w)
        if isinstance(comp, TimelineComponent):
            return self._measure_timeline(comp, avail_w)
        if isinstance(comp, KeyValueListComponent):
            return self._measure_kv_list(comp, avail_w)
        if isinstance(comp, QrCodeComponent):
            return self._measure_qr(comp)
        return _IntrinsicMetrics(0, 0, 0, 0, True, True, None)

    def _measure_column(self, comp: ColumnComponent, avail_w: int) -> _IntrinsicMetrics:
        inset = self._sc0(comp.border) + self._sc0(comp.padding)
        inner_w = max(0, avail_w - 2 * inset)
        children = self.tree_children.get(comp.id, [])
        if not children:
            return _IntrinsicMetrics(2 * inset, 2 * inset, 2 * inset, 2 * inset, True, True)

        child_ms = [self._measure(cid, inner_w) for cid in children]
        gap = self._sc0(comp.gap)
        n_gaps = max(0, len(children) - 1)
        min_w = 2 * inset + max(m.min_w for m in child_ms)
        pref_w = 2 * inset + max(m.pref_w for m in child_ms)
        min_h = 2 * inset + sum(m.min_h for m in child_ms)
        pref_h = 2 * inset + sum(m.pref_h for m in child_ms) + gap * n_gaps
        flex_h = any(m.flex_h for m in child_ms) or self.tree_weights.get(comp.id) is not None
        return _IntrinsicMetrics(min_w, min_h, max(min_w, pref_w), max(min_h, pref_h), True, flex_h)

    def _measure_row(self, comp: RowComponent, avail_w: int) -> _IntrinsicMetrics:
        inset = self._sc0(comp.border) + self._sc0(comp.padding)
        inner_w = max(0, avail_w - 2 * inset)
        children = self.tree_children.get(comp.id, [])
        if not children:
            return _IntrinsicMetrics(2 * inset, 2 * inset, 2 * inset, 2 * inset, True, True)

        gap = self._sc0(comp.gap)
        k = len(children)
        avail_for_children = max(0, inner_w - gap * max(0, k - 1))
        weights = self.tree_weights.get(comp.id)
        if weights is not None:
            est_ws = _proportional_ints(avail_for_children, weights)
        else:
            est_ws = _proportional_ints(avail_for_children, [1.0] * k)

        child_ms = [
            self._measure(cid, max(1, est_w)) for cid, est_w in zip(children, est_ws, strict=True)
        ]
        min_w = 2 * inset + sum(m.min_w for m in child_ms)
        pref_w = 2 * inset + sum(m.pref_w for m in child_ms) + gap * max(0, k - 1)
        min_h = 2 * inset + max(m.min_h for m in child_ms)
        pref_h = 2 * inset + max(m.pref_h for m in child_ms)
        flex_h = any(m.flex_h for m in child_ms)
        return _IntrinsicMetrics(min_w, min_h, max(min_w, pref_w), max(min_h, pref_h), True, flex_h)

    def _measure_grid(self, comp: GridComponent, avail_w: int) -> _IntrinsicMetrics:
        pad = self._sc0(comp.padding)
        gap = self._sc0(comp.gap)
        cols = max(1, comp.columns)
        children = self.tree_children.get(comp.id, [])
        if not children:
            return _IntrinsicMetrics(2 * pad, 2 * pad, 2 * pad, 2 * pad, True, True)

        inner_w = max(0, avail_w - 2 * pad)
        est_gap = gap
        if cols > 1 and inner_w - est_gap * (cols - 1) < cols:
            est_gap = max(0, (inner_w - cols) // (cols - 1))
        col_ws = _proportional_ints(max(0, inner_w - est_gap * (cols - 1)), [1.0] * cols)
        rows = math.ceil(len(children) / cols)
        row_min_hs: list[int] = []
        row_pref_hs: list[int] = []
        max_cell_min_w = 0
        any_flex_h = False

        for r in range(rows):
            r_min = 0
            r_pref = 0
            for c in range(cols):
                idx = r * cols + c
                if idx >= len(children):
                    break
                m = self._measure(children[idx], col_ws[c])
                max_cell_min_w = max(max_cell_min_w, m.min_w)
                r_min = max(r_min, m.min_h)
                r_pref = max(r_pref, m.pref_h)
                any_flex_h = any_flex_h or m.flex_h
            row_min_hs.append(r_min)
            row_pref_hs.append(r_pref)

        if comp.equal_height and row_pref_hs:
            eq_min = max(row_min_hs)
            eq_pref = max(row_pref_hs)
            total_min_h = 2 * pad + rows * eq_min
            total_pref_h = 2 * pad + rows * eq_pref + gap * max(0, rows - 1)
        else:
            total_min_h = 2 * pad + sum(row_min_hs)
            total_pref_h = 2 * pad + sum(row_pref_hs) + gap * max(0, rows - 1)

        min_w = 2 * pad + cols * max_cell_min_w
        pref_w = max(min_w, avail_w)
        return _IntrinsicMetrics(
            min_w, total_min_h, pref_w, max(total_min_h, total_pref_h), True, any_flex_h
        )

    def _measure_card(self, comp: CardComponent, avail_w: int) -> _IntrinsicMetrics:
        border_px = card_border_width(comp, self.theme, self.scale)
        pad = self._sc(comp.padding, min_px=2)
        header_h = compute_card_header_height(comp, self.theme, self.scale)
        t_font, t_px, _ = card_title_font(self.theme, self.scale)
        b_font, _, _ = card_badge_font(self.scale)

        header_pref_w = 0
        if comp.title:
            header_pref_w += measure_text(comp.title, t_font)[0]
        if comp.badge:
            header_pref_w += measure_text(comp.badge, b_font)[0] + self._sc(14)
        header_min_w = min(header_pref_w, self._sc(80)) if header_pref_w > 0 else 0

        inset_x = border_px + pad
        inner_w = max(0, avail_w - 2 * inset_x)
        children = self.tree_children.get(comp.id, [])
        child_gap = self._sc(6)

        if children:
            child_ms = [self._measure(cid, inner_w) for cid in children]
            c_min_w = max(m.min_w for m in child_ms)
            c_pref_w = max(m.pref_w for m in child_ms)
            c_min_h = sum(m.min_h for m in child_ms)
            c_pref_h = sum(m.pref_h for m in child_ms) + child_gap * max(0, len(children) - 1)
        else:
            c_min_w = c_pref_w = c_min_h = c_pref_h = 0

        min_w = 2 * inset_x + max(header_min_w, c_min_w)
        pref_w = 2 * inset_x + max(header_pref_w, c_pref_w)
        min_h = 2 * border_px + header_h + 2 * pad + c_min_h
        pref_h = 2 * border_px + header_h + 2 * pad + c_pref_h
        return _IntrinsicMetrics(
            min_w=min_w,
            min_h=min_h,
            pref_w=max(min_w, pref_w),
            pref_h=max(min_h, pref_h),
            flex_w=True,
            flex_h=True,
            font_size=t_px if comp.title else None,
        )

    def _measure_header(self, comp: HeaderComponent, avail_w: int) -> _IntrinsicMetrics:
        title_font, title_px, title_lh = font_for_variant("h1", self.theme, self.scale)
        kicker_font = get_font("sans", "bold", self._sf(10, min_px=8))
        kicker_lh = line_height(kicker_font, 1.15)
        sub_font, _, sub_lh = font_for_variant("caption", self.theme, self.scale)
        right_font = get_font("mono", "regular", self._sf(11, min_px=8))

        right_w = (
            (measure_text(comp.right_text, right_font)[0] + self._sc(10)) if comp.right_text else 0
        )
        title_avail = max(self._sc(60), avail_w - (right_w if not comp.kicker else 0))
        title_lines, _ = wrap_text(comp.title, title_font, title_avail, max_lines=2)
        n_title = max(1, len(title_lines))

        rule_h = self._sc(6) if comp.show_rule else 0
        kicker_h = (kicker_lh + self._sc(2)) if comp.kicker else 0
        sub_h = 0
        if comp.subtitle:
            sub_lines, _ = wrap_text(
                comp.subtitle, sub_font, max(self._sc(60), avail_w), max_lines=2
            )
            sub_h = max(1, len(sub_lines)) * sub_lh + self._sc(2)

        min_h = title_lh + rule_h
        pref_h = kicker_h + n_title * title_lh + sub_h + rule_h + self._sc(3)
        min_w = self._sc(100)
        pref_w = max(min_w, avail_w)
        return _IntrinsicMetrics(min_w, min_h, pref_w, max(min_h, pref_h), True, False, title_px)

    def _measure_text(self, comp: TextComponent, avail_w: int) -> _IntrinsicMetrics:
        font, px, lh = font_for_variant(comp.variant, self.theme, self.scale)
        unwrapped_w = measure_text(comp.content, font)[0]
        words = comp.content.split()
        first_word = words[0] if words else ""
        first_w = measure_text(first_word, font)[0]
        min_w = min(max(self._sc(24), avail_w), max(self._sc(24), min(first_w, self._sc(120))))
        pref_w = min(avail_w, unwrapped_w) if avail_w > 0 else unwrapped_w
        wrap_w = max(1, avail_w if avail_w > 0 else max(min_w, unwrapped_w))
        lines, _ = wrap_text(comp.content, font, wrap_w, max_lines=comp.max_lines)
        n_lines = max(1, len(lines))
        min_h = lh
        pref_h = n_lines * lh
        return _IntrinsicMetrics(
            min_w, min_h, max(min_w, pref_w), max(min_h, pref_h), True, False, px
        )

    def _measure_badge(self, comp: BadgeComponent) -> _IntrinsicMetrics:
        px = self._sf(11, min_px=8)
        font = get_font("sans", "bold", px)
        tw, _ = measure_text(comp.label, font)
        lh = line_height(font, 1.12)
        icon_w = (self._sc(14) + self._sc(4)) if comp.icon else 0
        pref_w = 2 * self._sc(8) + icon_w + tw
        pref_h = 2 * self._sc(4) + max(lh, self._sc(14) if comp.icon else lh)
        min_w = min(pref_w, self._sc(40))
        return _IntrinsicMetrics(min_w, pref_h, pref_w, pref_h, False, False, px)

    def _measure_banner(self, comp: BannerComponent, avail_w: int) -> _IntrinsicMetrics:
        title_px = self._sf(15, min_px=9)
        title_font = get_font("sans", "bold", title_px)
        title_lh = line_height(title_font, 1.2)
        detail_font = get_font("sans", "regular", self._sf(12, min_px=8))
        detail_lh = line_height(detail_font, 1.2)

        pad_x = self._sc(10)
        pad_y = self._sc(7)
        icon_reserve = (self._sc(22) + self._sc(8)) if comp.icon else 0
        text_w = max(self._sc(40), avail_w - 2 * pad_x - icon_reserve)
        t_lines, _ = wrap_text(comp.title, title_font, text_w, max_lines=2)
        t_h = max(1, len(t_lines)) * title_lh
        d_h = 0
        if comp.detail:
            d_lines, _ = wrap_text(comp.detail, detail_font, text_w, max_lines=2)
            d_h = self._sc(2) + max(1, len(d_lines)) * detail_lh

        min_h = 2 * self._sc(5) + title_lh
        pref_h = 2 * pad_y + max(t_h + d_h, self._sc(20) if comp.icon else 0)
        min_w = self._sc(96)
        return _IntrinsicMetrics(
            min_w, min_h, max(min_w, avail_w), max(min_h, pref_h), True, False, title_px
        )

    def _measure_quote(self, comp: QuoteComponent, avail_w: int) -> _IntrinsicMetrics:
        q_family = "serif" if self.theme.style == "editorial" else "sans"
        q_px = self._sf(15, min_px=9)
        q_font = get_font(q_family, "regular", q_px)
        q_lh = line_height(q_font, 1.26)
        attr_font = get_font("sans", "bold", self._sf(11, min_px=8))
        attr_lh = line_height(attr_font, 1.2)

        indent = self._sc(4) + self._sc(10)
        text_w = max(self._sc(40), avail_w - indent)
        q_lines, _ = wrap_text(comp.text, q_font, text_w, max_lines=6)
        q_h = max(1, len(q_lines)) * q_lh
        attr_h = (self._sc(4) + attr_lh) if comp.attribution else 0
        pad_y = self._sc(4)

        min_h = 2 * pad_y + q_lh
        pref_h = 2 * pad_y + q_h + attr_h
        min_w = self._sc(80)
        return _IntrinsicMetrics(
            min_w, min_h, max(min_w, avail_w), max(min_h, pref_h), True, False, q_px
        )

    def _measure_divider(self, comp: DividerComponent, avail_w: int) -> _IntrinsicMetrics:
        t = self._sc(comp.thickness, min_px=1)
        if comp.orientation == "vertical":
            w = t + self._sc(2)
            return _IntrinsicMetrics(t, self._sc(8), w, self._sc(24), False, True, None)
        h = max(t, self._sc(2))
        return _IntrinsicMetrics(self._sc(8), t, max(self._sc(8), avail_w), h, True, False, None)

    def _measure_kpi(self, comp: KpiMetricComponent) -> _IntrinsicMetrics:
        label_font = get_font("sans", "bold", self._sf(11, min_px=8))
        label_lh = line_height(label_font, 1.15)
        val_px = self._sf(28, min_px=14)
        val_font = get_font("sans", "bold", val_px)
        val_lh = line_height(val_font, 1.12)
        unit_font = get_font("sans", "regular", self._sf(13, min_px=9))
        delta_font = get_font("sans", "bold", self._sf(11, min_px=8))
        delta_lh = line_height(delta_font, 1.15)

        icon_w = (self._sc(14) + self._sc(4)) if comp.icon else 0
        label_w = measure_text(comp.label.upper(), label_font)[0] + icon_w
        val_w = measure_text(comp.value, val_font)[0]
        unit_w = (measure_text(comp.unit, unit_font)[0] + self._sc(4)) if comp.unit else 0
        delta_w = measure_text(comp.delta, delta_font)[0] if comp.delta else 0

        min_w = max(self._sc(56), min(label_w, self._sc(90)))
        pref_w = max(min_w, label_w, val_w + unit_w, delta_w) + self._sc(6)
        min_h = label_lh + val_lh
        pref_h = (
            label_lh
            + self._sc(2)
            + val_lh
            + (self._sc(2) + delta_lh if comp.delta else 0)
            + self._sc(4)
        )
        return _IntrinsicMetrics(min_w, min_h, pref_w, max(min_h, pref_h), True, False, val_px)

    def _measure_weather_hero(self, comp: WeatherHeroComponent) -> _IntrinsicMetrics:
        temp_px = self._sf(38, min_px=18)
        temp_font = get_font("sans", "bold", temp_px)
        temp_lh = line_height(temp_font, 1.1)
        cond_font = get_font("sans", "bold", self._sf(15, min_px=10))
        cond_lh = line_height(cond_font, 1.18)
        meta_font = get_font("sans", "regular", self._sf(12, min_px=8))
        meta_lh = line_height(meta_font, 1.18)

        icon_min = self._sc(44)
        icon_pref = self._sc(68)
        temp_w = measure_text(comp.temp, temp_font)[0]
        cond_w = measure_text(comp.condition, cond_font)[0]
        meta_parts = [p for p in (comp.feels_like, comp.high_low) if p]
        meta_str = "  •  ".join(meta_parts)
        meta_w = measure_text(meta_str, meta_font)[0] if meta_str else 0
        loc_w = measure_text(comp.location.upper(), meta_font)[0] if comp.location else 0

        text_col_w = max(temp_w, cond_w, meta_w, loc_w, self._sc(80))
        min_w = icon_min + self._sc(8) + max(self._sc(64), min(temp_w, self._sc(110)))
        pref_w = icon_pref + self._sc(12) + text_col_w + self._sc(8)

        loc_h = (meta_lh + self._sc(2)) if comp.location else 0
        meta_h = (meta_lh + self._sc(2)) if meta_parts else 0
        min_h = max(icon_min, temp_lh + cond_lh + self._sc(4))
        pref_h = max(icon_pref, loc_h + temp_lh + cond_lh + meta_h) + self._sc(6)
        return _IntrinsicMetrics(
            min_w, min_h, max(min_w, pref_w), max(min_h, pref_h), True, False, temp_px
        )

    def _measure_sparkline(self, comp: SparklineComponent, avail_w: int) -> _IntrinsicMetrics:
        label_px = self._sf(12, min_px=8)
        label_font = get_font("sans", "bold", label_px)
        label_lh = line_height(label_font, 1.15)
        x_font = get_font("mono", "regular", self._sf(10, min_px=8))
        x_h = (line_height(x_font, 1.15) + self._sc(2)) if comp.x_labels else 0

        min_w = self._sc(80)
        pref_w = max(self._sc(160), avail_w)
        min_h = label_lh + self._sc(24) + x_h
        pref_h = label_lh + self._sc(4) + self._sc(62) + x_h + self._sc(4)
        return _IntrinsicMetrics(min_w, min_h, pref_w, max(min_h, pref_h), True, True, label_px)

    def _measure_bar_chart(self, comp: BarChartComponent) -> _IntrinsicMetrics:
        label_px = self._sf(12, min_px=8)
        label_font = get_font("sans", "bold", label_px)
        label_lh = line_height(label_font, 1.15)
        tick_font = get_font("sans", "regular", self._sf(10, min_px=8))
        tick_lh = line_height(tick_font, 1.15)

        n_bars = max(1, len(comp.bars))
        label_w = measure_text(comp.label, label_font)[0]
        min_w = max(self._sc(64), n_bars * self._sc(14))
        pref_w = max(min_w, label_w, n_bars * self._sc(32))
        val_h = tick_lh if comp.show_values else 0
        min_h = label_lh + self._sc(28) + tick_lh
        pref_h = label_lh + self._sc(4) + val_h + self._sc(68) + self._sc(3) + tick_lh + self._sc(4)
        return _IntrinsicMetrics(min_w, min_h, pref_w, max(min_h, pref_h), True, True, label_px)

    def _measure_progress_bar(self, comp: ProgressBarComponent) -> _IntrinsicMetrics:
        label_px = self._sf(12, min_px=8)
        label_font = get_font("sans", "bold", label_px)
        label_lh = line_height(label_font, 1.15)
        val_font = get_font("mono", "regular", self._sf(11, min_px=8))

        label_w = measure_text(comp.label, label_font)[0]
        val_txt = comp.value_text if comp.value_text is not None else "100%"
        val_w = measure_text(val_txt, val_font)[0]
        min_w = self._sc(80)
        pref_w = max(self._sc(140), label_w + val_w + self._sc(12))
        min_h = label_lh + self._sc(3) + self._sc(8)
        pref_h = label_lh + self._sc(5) + self._sc(14) + self._sc(4)
        return _IntrinsicMetrics(
            min_w, min_h, max(min_w, pref_w), max(min_h, pref_h), True, False, label_px
        )

    def _measure_checklist(self, comp: ChecklistComponent, avail_w: int) -> _IntrinsicMetrics:
        _, item_px, _, row_pitch = checklist_metrics(comp.compact, self.scale)
        title_h = list_title_height(comp.title, self.scale)
        n = max(1, len(comp.items))
        min_h = title_h + row_pitch
        pref_h = title_h + n * row_pitch
        min_w = self._sc(90)
        return _IntrinsicMetrics(
            min_w, min_h, max(min_w, avail_w), max(min_h, pref_h), True, True, item_px
        )

    def _measure_timeline(self, comp: TimelineComponent, avail_w: int) -> _IntrinsicMetrics:
        ev_px = self._sf(13, min_px=8)
        title_h = list_title_height(comp.title, self.scale)
        heights = [timeline_event_height(ev, self.scale) for ev in comp.events]
        first_h = heights[0] if heights else self._sc(20)
        min_h = title_h + first_h
        pref_h = title_h + sum(heights)
        min_w = self._sc(120)
        return _IntrinsicMetrics(
            min_w, min_h, max(min_w, avail_w), max(min_h, pref_h), True, True, ev_px
        )

    def _measure_kv_list(self, comp: KeyValueListComponent, avail_w: int) -> _IntrinsicMetrics:
        _, row_px, _, row_pitch = kv_metrics(comp.compact, self.scale)
        title_h = list_title_height(comp.title, self.scale)
        n = max(1, len(comp.items))
        min_h = title_h + row_pitch
        pref_h = title_h + n * row_pitch
        min_w = self._sc(100)
        return _IntrinsicMetrics(
            min_w, min_h, max(min_w, avail_w), max(min_h, pref_h), True, True, row_px
        )

    def _measure_qr(self, comp: QrCodeComponent) -> _IntrinsicMetrics:
        label_px = self._sf(11, min_px=8)
        label_font = get_font("sans", "regular", label_px)
        label_w = measure_text(comp.label, label_font)[0] if comp.label else 0
        label_h = (line_height(label_font, 1.18) + self._sc(4)) if comp.label else 0

        try:
            total_modules = qr_min_pixel_size(comp.data, module_px=1, quiet_modules=4)
        except ValueError:
            total_modules = 29  # V1 fallback if unvalidated empty/oversized payload

        mod_px = max(2, int(round(3 * self.scale)))
        max_qr_px = self._sc(160)
        pref_qr_px = total_modules * mod_px
        if pref_qr_px > max_qr_px and max_qr_px >= total_modules:
            step = max(1, max_qr_px // total_modules)
            pref_qr_px = total_modules * step

        min_w = total_modules
        pref_w = max(pref_qr_px, label_w)
        min_h = total_modules + label_h
        pref_h = pref_qr_px + label_h
        return _IntrinsicMetrics(
            min_w=min_w,
            min_h=min_h,
            pref_w=max(min_w, pref_w),
            pref_h=max(min_h, pref_h),
            flex_w=False,
            flex_h=False,
            font_size=label_px if comp.label else None,
        )

    # ------------------------------------------------------------------
    # Pass 2: Top-Down Non-Overlapping Rect Allocation
    # ------------------------------------------------------------------

    def _layout_node(self, node_id: str, rect: Rect) -> None:
        self.boxes[node_id] = rect
        comp = self.comp_map[node_id]

        # Record trace placeholder (updated after checking truncation on this node)
        m_at_rect = self._measure(node_id, rect.w)
        truncated = self._evaluate_truncation(comp, rect, m_at_rect)
        self.node_traces.append(
            NodeTrace(
                id=comp.id,
                type=comp.type,
                rect=rect,
                truncated=truncated,
                font_size=m_at_rect.font_size,
            )
        )

        if comp.type not in CONTAINER_TYPES:
            return

        if isinstance(comp, ColumnComponent):
            self._layout_column(comp, rect)
        elif isinstance(comp, RowComponent):
            self._layout_row(comp, rect)
        elif isinstance(comp, GridComponent):
            self._layout_grid(comp, rect)
        elif isinstance(comp, CardComponent):
            self._layout_card(comp, rect)

    def _compact_box_insets(self, node_id: str, rect: Rect, border_px: int, pad_px: int) -> Rect:
        raw_total = border_px + pad_px
        max_x = rect.w // 2
        max_y = rect.h // 2
        eff_x = min(raw_total, max_x)
        eff_y = min(raw_total, max_y)
        if eff_x < raw_total or eff_y < raw_total:
            self._warn(
                node_id,
                "compacted",
                f"Container insets compacted from {raw_total}px to ({eff_x}px, {eff_y}px)",
            )
        return rect.inset(eff_x, eff_y, eff_x, eff_y)

    def _layout_column(self, comp: ColumnComponent, rect: Rect) -> None:
        children = self.tree_children.get(comp.id, [])
        if not children:
            return

        inner = self._compact_box_insets(
            comp.id, rect, self._sc0(comp.border), self._sc0(comp.padding)
        )
        child_ms = [self._measure(cid, inner.w) for cid in children]
        intervals, compacted, overflow = _distribute_1d(
            origin=inner.y,
            total=inner.h,
            mins=[m.min_h for m in child_ms],
            prefs=[m.pref_h for m in child_ms],
            flex=[m.flex_h for m in child_ms],
            gap=self._sc0(comp.gap),
            weights=self.tree_weights.get(comp.id),
            expand_flex=True,
        )
        if compacted:
            self._warn(comp.id, "compacted", "Column gap compacted to fit vertical bounds")
        if overflow:
            self._warn(
                comp.id, "overflow", "Column children minimum heights exceed available height"
            )

        for cid, m, (cy, ch) in zip(children, child_ms, intervals, strict=True):
            cw = inner.w if m.flex_w else min(inner.w, m.pref_w)
            self._layout_node(cid, Rect(x=inner.x, y=cy, w=max(0, cw), h=max(0, ch)))

    def _layout_row(self, comp: RowComponent, rect: Rect) -> None:
        children = self.tree_children.get(comp.id, [])
        if not children:
            return

        inner = self._compact_box_insets(
            comp.id, rect, self._sc0(comp.border), self._sc0(comp.padding)
        )
        k = len(children)
        gap = self._sc0(comp.gap)
        weights = self.tree_weights.get(comp.id)

        # Measure children at fair initial width so flex_w siblings share horizontal space
        # evenly instead of each asking for full inner.w and triggering false shrink.
        avail_w = max(0, inner.w - gap * max(0, k - 1))
        initial_ms = [self._measure(cid, inner.w) for cid in children]
        if weights is None:
            fixed_w = sum(m.pref_w for m in initial_ms if not m.flex_w)
            flex_count = sum(1 for m in initial_ms if m.flex_w)
            if flex_count > 0:
                if avail_w > fixed_w:
                    fair_flex_w = max(1, (avail_w - fixed_w) // flex_count)
                else:
                    fixed_min_w = sum(m.min_w for m in initial_ms if not m.flex_w)
                    if avail_w > fixed_min_w:
                        fair_flex_w = max(1, (avail_w - fixed_min_w) // flex_count)
                    else:
                        fair_flex_w = max(1, avail_w // k)
            else:
                fair_flex_w = avail_w
            refined_ms: list[_IntrinsicMetrics] = []
            prefs: list[int] = []
            for cid, m in zip(children, initial_ms, strict=True):
                if m.flex_w:
                    rm = self._measure(cid, fair_flex_w)
                    refined_ms.append(rm)
                    prefs.append(max(rm.min_w, fair_flex_w))
                else:
                    refined_ms.append(m)
                    prefs.append(m.pref_w)
            child_ms = refined_ms
        else:
            child_ms = initial_ms
            prefs = [m.pref_w for m in child_ms]

        intervals, compacted, overflow = _distribute_1d(
            origin=inner.x,
            total=inner.w,
            mins=[m.min_w for m in child_ms],
            prefs=prefs,
            flex=[m.flex_w for m in child_ms],
            gap=gap,
            weights=weights,
            expand_flex=True,
        )
        if compacted:
            self._warn(comp.id, "compacted", "Row gap compacted to fit horizontal bounds")
        if overflow:
            self._warn(comp.id, "overflow", "Row children minimum widths exceed available width")

        for cid, (cx, cw) in zip(children, intervals, strict=True):
            m_final = self._measure(cid, cw)
            ch = inner.h if m_final.flex_h else min(inner.h, m_final.pref_h)
            self._layout_node(cid, Rect(x=cx, y=inner.y, w=max(0, cw), h=max(0, ch)))

    def _layout_grid(self, comp: GridComponent, rect: Rect) -> None:
        children = self.tree_children.get(comp.id, [])
        if not children:
            return

        inner = self._compact_box_insets(comp.id, rect, 0, self._sc0(comp.padding))
        cols = max(1, comp.columns)
        rows = math.ceil(len(children) / cols)
        raw_gap = self._sc0(comp.gap)

        # Horizontal column distribution: compact col_gap against column min widths first.
        est_col_w = max(1, inner.w // cols)
        col_mins = [1] * cols
        for idx, cid in enumerate(children):
            c = idx % cols
            m_init = self._measure(cid, est_col_w)
            col_mins[c] = max(col_mins[c], m_init.min_w)
        sum_col_mins = sum(col_mins)

        col_gap = raw_gap
        if cols > 1 and col_gap > 0:
            if inner.w - col_gap * (cols - 1) < sum_col_mins:
                max_gap_for_min = max(0, (inner.w - sum_col_mins) // (cols - 1))
                if max_gap_for_min < col_gap:
                    col_gap = max_gap_for_min
            if col_gap * (cols - 1) > inner.w:
                col_gap = inner.w // (cols - 1)
            if col_gap < raw_gap:
                self._warn(comp.id, "compacted", "Grid column gap compacted to fit width")
        col_avail_w = max(0, inner.w - col_gap * max(0, cols - 1))
        col_ws = _proportional_ints(col_avail_w, [1.0] * cols)
        col_xs: list[int] = []
        cursor_x = inner.x
        for cw in col_ws:
            col_xs.append(min(cursor_x, inner.right))
            cursor_x += cw + col_gap

        # Measure each row's cells at exact assigned column widths
        row_min_hs: list[int] = []
        row_pref_hs: list[int] = []
        row_flex: list[bool] = []
        cell_metrics: dict[int, _IntrinsicMetrics] = {}
        for r in range(rows):
            r_min = 0
            r_pref = 0
            r_flex = False
            for c in range(cols):
                idx = r * cols + c
                if idx >= len(children):
                    break
                m = self._measure(children[idx], col_ws[c])
                cell_metrics[idx] = m
                r_min = max(r_min, m.min_h)
                r_pref = max(r_pref, m.pref_h)
                r_flex = r_flex or m.flex_h
            row_min_hs.append(r_min)
            row_pref_hs.append(r_pref)
            row_flex.append(r_flex)

        # Vertical row distribution
        if comp.equal_height:
            eq_min = max(row_min_hs) if row_min_hs else 0
            eq_pref = max(row_pref_hs) if row_pref_hs else 0
            row_intervals, compacted, overflow = _distribute_1d(
                origin=inner.y,
                total=inner.h,
                mins=[eq_min] * rows,
                prefs=[eq_pref] * rows,
                flex=[True] * rows if any(row_flex) else [False] * rows,
                gap=raw_gap,
                weights=[1.0] * rows if (any(row_flex) or rows * eq_pref > inner.h) else None,
                expand_flex=True,
            )
        else:
            row_intervals, compacted, overflow = _distribute_1d(
                origin=inner.y,
                total=inner.h,
                mins=row_min_hs,
                prefs=row_pref_hs,
                flex=row_flex,
                gap=raw_gap,
                weights=None,
                expand_flex=True,
            )

        if compacted:
            self._warn(comp.id, "compacted", "Grid row gap compacted to fit height")
        if overflow:
            self._warn(comp.id, "overflow", "Grid rows minimum heights exceed available height")

        for r in range(rows):
            ry, rh = row_intervals[r]
            for c in range(cols):
                idx = r * cols + c
                if idx >= len(children):
                    break
                cid = children[idx]
                cm = cell_metrics[idx]
                cw = min(col_ws[c], max(0, inner.right - col_xs[c]))
                ch = rh if (comp.equal_height or cm.flex_h) else min(rh, cm.pref_h)
                self._layout_node(cid, Rect(x=col_xs[c], y=ry, w=max(0, cw), h=max(0, ch)))

    def _layout_card(self, comp: CardComponent, rect: Rect) -> None:
        chrome = compute_card_chrome(comp, rect, self.theme, self.scale)
        if chrome.compacted:
            self._warn(comp.id, "compacted", "Card chrome/padding compacted to fit rect")

        children = self.tree_children.get(comp.id, [])
        if not children:
            return

        content = chrome.content_rect
        child_ms = [self._measure(cid, content.w) for cid in children]
        intervals, compacted, overflow = _distribute_1d(
            origin=content.y,
            total=content.h,
            mins=[m.min_h for m in child_ms],
            prefs=[m.pref_h for m in child_ms],
            flex=[m.flex_h for m in child_ms],
            gap=self._sc(6),
            weights=None,
            expand_flex=True,
        )
        if compacted:
            self._warn(comp.id, "compacted", "Card internal child gap compacted")
        if overflow:
            self._warn(comp.id, "overflow", "Card children minimum heights exceed body height")

        for cid, m, (cy, ch) in zip(children, child_ms, intervals, strict=True):
            cw = content.w if m.flex_w else min(content.w, m.pref_w)
            self._layout_node(cid, Rect(x=content.x, y=cy, w=max(0, cw), h=max(0, ch)))

    # ------------------------------------------------------------------
    # Truncation Evaluation
    # ------------------------------------------------------------------

    def _evaluate_truncation(self, comp: Component, rect: Rect, metrics: _IntrinsicMetrics) -> bool:
        if rect.is_empty:
            self._warn(
                comp.id, "zero_size", f"Node '{comp.id}' received empty rect {rect.w}x{rect.h}"
            )
            return True

        if isinstance(comp, CardComponent):
            chrome = compute_card_chrome(comp, rect, self.theme, self.scale)
            if chrome.header_h < chrome.desired_header_h:
                self._warn(comp.id, "truncation", "Card header truncated due to tight height")
                return True
            hr = chrome.header_rect
            if chrome.header_h > 0 and hr.w > 0:
                t_font, _, _ = card_title_font(self.theme, self.scale)
                b_font, _, b_lh = card_badge_font(self.scale)
                badge_reserve = 0
                if comp.badge:
                    b_pad_x = self._sc(6)
                    b_pad_y = self._sc(2)
                    bw_text, _ = measure_text(comp.badge, b_font)
                    pill_w = min(hr.w // 2, bw_text + 2 * b_pad_x)
                    pill_h = min(hr.h - 2, b_lh + 2 * b_pad_y)
                    if pill_w <= 4 or pill_h <= 4:
                        self._warn(comp.id, "truncation", "Card badge dropped due to tight header")
                        return True
                    _, badge_trunc = truncate_line(comp.badge, b_font, max(0, pill_w - 2 * b_pad_x))
                    if badge_trunc:
                        self._warn(comp.id, "truncation", "Card badge truncated to fit width")
                        return True
                    badge_reserve = pill_w + self._sc(6)
                if comp.title:
                    avail_title_w = max(0, hr.w - 2 * chrome.pad_x - badge_reserve)
                    _, title_trunc = truncate_line(comp.title, t_font, avail_title_w)
                    if title_trunc:
                        self._warn(comp.id, "truncation", "Card title truncated to fit width")
                        return True
            return False

        if comp.type in CONTAINER_TYPES:
            return False

        if isinstance(comp, TextComponent):
            font, _, lh = font_for_variant(comp.variant, self.theme, self.scale)
            fit_lines = rect.h // max(1, lh)
            if fit_lines <= 0:
                self._warn(comp.id, "truncation", "Text rect shorter than one line height")
                return True
            _, was_trunc = wrap_text(
                comp.content, font, rect.w, max_lines=min(comp.max_lines, fit_lines)
            )
            if was_trunc:
                self._warn(comp.id, "truncation", "Text content truncated or ellipsized")
            return was_trunc

        if isinstance(comp, HeaderComponent):
            title_font, _, title_lh = font_for_variant("h1", self.theme, self.scale)
            kicker_font = get_font("sans", "bold", self._sf(10, min_px=8))
            kicker_lh = line_height(kicker_font, 1.15)
            sub_font, _, sub_lh = font_for_variant("caption", self.theme, self.scale)
            right_font = get_font("mono", "regular", self._sf(11, min_px=8))

            rule_h = self._sc(5) if comp.show_rule else 0
            content_bottom = max(0, rect.h - rule_h)
            y = 0
            truncated = False

            right_w = 0
            if comp.right_text:
                rt_txt, rt_trunc = truncate_line(comp.right_text, right_font, max(0, rect.w // 2))
                if rt_trunc:
                    truncated = True
                rw, _ = measure_text(rt_txt, right_font)
                right_w = rw + self._sc(8)

            kicker_drawn = False
            if comp.kicker:
                if y + kicker_lh <= content_bottom:
                    kicker_drawn = True
                    _, k_trunc = truncate_line(
                        comp.kicker.upper(), kicker_font, max(0, rect.w - right_w)
                    )
                    if k_trunc:
                        truncated = True
                    y += kicker_lh + self._sc(2)
                else:
                    truncated = True

            title_avail_w = max(0, rect.w - (right_w if not kicker_drawn else 0))
            fit_title_lines = max(0, content_bottom - y) // max(1, title_lh)
            if fit_title_lines <= 0:
                truncated = True
            else:
                t_lines, t_trunc = wrap_text(
                    comp.title, title_font, title_avail_w, max_lines=min(2, fit_title_lines)
                )
                if t_trunc:
                    truncated = True
                y += len(t_lines) * title_lh

            if comp.subtitle:
                if y + sub_lh <= content_bottom:
                    sub_max = min(2, (content_bottom - y) // max(1, sub_lh))
                    _, s_trunc = wrap_text(comp.subtitle, sub_font, rect.w, max_lines=sub_max)
                    if s_trunc:
                        truncated = True
                else:
                    truncated = True

            if truncated:
                self._warn(comp.id, "truncation", "Header text truncated within allocated rect")
                return True
            return False

        if isinstance(comp, BadgeComponent):
            font = get_font("sans", "bold", self._sf(11, min_px=8))
            icon_w = (self._sc(14) + self._sc(4)) if comp.icon else 0
            avail_text_w = max(0, rect.w - 2 * self._sc(6) - icon_w)
            _, lbl_trunc = truncate_line(comp.label, font, avail_text_w)
            if lbl_trunc or rect.h < metrics.min_h:
                self._warn(comp.id, "truncation", "Badge label truncated within rect")
                return True
            return False

        if isinstance(comp, BannerComponent):
            pad_x = min(self._sc(10), max(2, rect.w // 10))
            pad_y = min(self._sc(6), max(1, rect.h // 6))
            tx = pad_x
            if comp.icon:
                icon_sz = min(rect.h - 2 * pad_y, self._sc(22))
                if icon_sz >= 8 and tx + icon_sz < rect.w:
                    tx += icon_sz + self._sc(8)
            text_w = max(0, rect.w - tx - pad_x)
            title_font = get_font("sans", "bold", self._sf(15, min_px=9))
            title_lh = line_height(title_font, 1.18)
            detail_font = get_font("sans", "regular", self._sf(12, min_px=8))
            detail_lh = line_height(detail_font, 1.18)

            truncated = False
            y = pad_y
            fit_t_lines = max(0, rect.h - 2 * pad_y) // max(1, title_lh)
            if fit_t_lines <= 0:
                truncated = True
            else:
                t_lines, t_trunc = wrap_text(
                    comp.title, title_font, text_w, max_lines=min(2, fit_t_lines)
                )
                if t_trunc:
                    truncated = True
                y += len(t_lines) * title_lh

            if comp.detail:
                detail_y = y + self._sc(2)
                fit_d_lines = max(0, rect.h - detail_y) // max(1, detail_lh)
                if fit_d_lines <= 0:
                    truncated = True
                else:
                    _, d_trunc = wrap_text(
                        comp.detail, detail_font, text_w, max_lines=min(2, fit_d_lines)
                    )
                    if d_trunc:
                        truncated = True

            if truncated:
                self._warn(comp.id, "truncation", "Banner content truncated within rect")
                return True
            return False

        if isinstance(comp, QuoteComponent):
            q_family = "serif" if self.theme.style == "editorial" else "sans"
            q_font = get_font(q_family, "regular", self._sf(15, min_px=9))
            q_lh = line_height(q_font, 1.26)
            attr_font = get_font("sans", "bold", self._sf(11, min_px=8))
            attr_h = (self._sc(4) + line_height(attr_font, 1.2)) if comp.attribution else 0
            text_w = max(0, rect.w - (self._sc(4) + self._sc(10)))
            fit_lines = max(0, (rect.h - 2 * self._sc(4) - attr_h) // max(1, q_lh))
            _, q_trunc = wrap_text(comp.text, q_font, text_w, max_lines=fit_lines)
            if q_trunc or fit_lines == 0:
                self._warn(comp.id, "truncation", "Quote text truncated within rect")
                return True
            return False

        if isinstance(comp, DividerComponent):
            return False

        if isinstance(comp, KpiMetricComponent):
            if rect.w < metrics.min_w or rect.h < metrics.min_h:
                self._warn(
                    comp.id, "truncation", "KPI metric compressed below minimum readable size"
                )
                return True
            return False

        if isinstance(comp, WeatherHeroComponent):
            if rect.w < metrics.min_w or rect.h < metrics.min_h:
                self._warn(
                    comp.id, "truncation", "Weather hero compressed below minimum readable size"
                )
                return True
            return False

        if isinstance(comp, (SparklineComponent, BarChartComponent, ProgressBarComponent)):
            if rect.w < metrics.min_w or rect.h < metrics.min_h:
                self._warn(
                    comp.id, "truncation", f"{comp.type} compressed below minimum chart size"
                )
                return True
            return False

        if isinstance(comp, ChecklistComponent):
            item_font, _, item_lh, row_pitch = checklist_metrics(comp.compact, self.scale)
            title_h = list_title_height(comp.title, self.scale)
            if comp.title:
                sec_font = get_font("sans", "bold", self._sf(13, min_px=9))
                if truncate_line(comp.title, sec_font, rect.w)[1]:
                    self._warn(comp.id, "truncation", "Checklist title truncated")
                    return True
            avail_h = max(0, rect.h - title_h)
            fit_count = 0 if avail_h < item_lh else 1 + (avail_h - item_lh) // max(1, row_pitch)
            if fit_count < len(comp.items):
                self._warn(
                    comp.id,
                    "truncation",
                    f"Checklist fits {fit_count}/{len(comp.items)} items",
                )
                return True
            meta_font = get_font("mono", "regular", self._sf(10, min_px=8))
            box_sz = min(item_lh, self._sc(12 if comp.compact else 14))
            tx = box_sz + self._sc(7)
            for item in comp.items:
                meta_w = 0
                if item.meta:
                    m_txt, m_trunc = truncate_line(item.meta, meta_font, max(0, rect.w // 3))
                    if m_trunc:
                        self._warn(comp.id, "truncation", "Checklist item meta truncated")
                        return True
                    meta_w = measure_text(m_txt, meta_font)[0] + self._sc(8)
                if truncate_line(item.text, item_font, max(0, rect.w - tx - meta_w))[1]:
                    self._warn(comp.id, "truncation", "Checklist item text truncated")
                    return True
            return False

        if isinstance(comp, TimelineComponent):
            title_h = list_title_height(comp.title, self.scale)
            if comp.title:
                sec_font = get_font("sans", "bold", self._sf(13, min_px=9))
                if truncate_line(comp.title, sec_font, rect.w)[1]:
                    self._warn(comp.id, "truncation", "Timeline title truncated")
                    return True
            time_font = get_font("mono", "regular", self._sf(11, min_px=8))
            time_bold = get_font("mono", "bold", self._sf(11, min_px=8))
            ev_font = get_font("sans", "regular", self._sf(13, min_px=8))
            ev_bold = get_font("sans", "bold", self._sf(13, min_px=8))
            sub_font = get_font("sans", "regular", self._sf(11, min_px=8))
            ev_lh = line_height(ev_bold, 1.2)
            sub_lh = line_height(sub_font, 1.15)

            avail_h = max(0, rect.h - title_h)
            used = 0
            fit_count = 0
            for ev in comp.events:
                needed_h = ev_lh + (sub_lh if ev.subtitle else 0)
                if used + needed_h <= avail_h:
                    fit_count += 1
                    used += timeline_event_height(ev, self.scale)
                else:
                    break
            if fit_count < len(comp.events):
                self._warn(
                    comp.id,
                    "truncation",
                    f"Timeline fits {fit_count}/{len(comp.events)} events",
                )
                return True

            time_w = min(self._sc(62), max(self._sc(36), rect.w // 4))
            rail_x = time_w + self._sc(10)
            content_x = rail_x + self._sc(12)
            content_w = max(0, rect.w - content_x)
            for ev in comp.events[:fit_count]:
                t_font_use = time_bold if ev.status == "now" else time_font
                if truncate_line(ev.time, t_font_use, time_w)[1]:
                    self._warn(comp.id, "truncation", "Timeline event time truncated")
                    return True
                title_f = ev_bold if ev.status in ("now", "next") else ev_font
                if truncate_line(ev.title, title_f, content_w)[1]:
                    self._warn(comp.id, "truncation", "Timeline event title truncated")
                    return True
                if ev.subtitle and truncate_line(ev.subtitle, sub_font, content_w)[1]:
                    self._warn(comp.id, "truncation", "Timeline event subtitle truncated")
                    return True
            return False

        if isinstance(comp, KeyValueListComponent):
            row_font, row_px, row_lh, row_pitch = kv_metrics(comp.compact, self.scale)
            title_h = list_title_height(comp.title, self.scale)
            if comp.title:
                sec_font = get_font("sans", "bold", self._sf(13, min_px=9))
                if truncate_line(comp.title, sec_font, rect.w)[1]:
                    self._warn(comp.id, "truncation", "Key-value list title truncated")
                    return True
            avail_h = max(0, rect.h - title_h)
            fit_count = 0 if avail_h < row_lh else 1 + (avail_h - row_lh) // max(1, row_pitch)
            if fit_count < len(comp.items):
                self._warn(
                    comp.id,
                    "truncation",
                    f"Key-value list fits {fit_count}/{len(comp.items)} items",
                )
                return True
            val_font = get_font("sans", "bold", row_px)
            pad_x = self._sc(4) if comp.striped else 0
            inner_w = max(0, rect.w - 2 * pad_x)
            gap = self._sc(8)
            for item in comp.items:
                kw = measure_text(item.key, row_font)[0]
                vw = measure_text(item.value, val_font)[0]
                if kw + vw + gap > inner_w:
                    self._warn(comp.id, "truncation", "Key-value row truncated to avoid collision")
                    return True
            return False

        if isinstance(comp, QrCodeComponent):
            label_font = get_font("sans", "regular", self._sf(11, min_px=8))
            label_h = (line_height(label_font, 1.18) + self._sc(4)) if comp.label else 0
            qr_avail = min(rect.w, max(0, rect.h - label_h))
            try:
                version = select_qr_version(len(comp.data.encode("utf-8")))
                # 4-module quiet zone each side; >=2 px/module to stay scannable on e-ink.
                needed = 2 * (4 * version + 17 + 8)
            except ValueError:
                needed = 58
            if qr_avail < needed:
                self._warn(
                    comp.id,
                    "truncation",
                    f"QR box {qr_avail}px is smaller than required {needed}px with quiet zone",
                )
                return True
            if comp.label and truncate_line(comp.label, label_font, rect.w)[1]:
                self._warn(comp.id, "truncation", "QR label truncated to fit width")
                return True
            return False

        return False

    # ------------------------------------------------------------------
    # Orchestrate Full Solve
    # ------------------------------------------------------------------

    def solve(self) -> LayoutResult:
        preorder = self._sanitize_tree()
        if not preorder:
            trace = LayoutTrace(
                profile=self.profile.name,
                canvas_width=self.profile.width,
                canvas_height=self.profile.height,
                node_count=0,
                truncated_count=0,
                utilization_pct=0.0,
                nodes=[],
                warnings=self.warnings,
            )
            return LayoutResult(boxes={}, trace=trace)

        # Pass 1: Bottom-up sweep populates initial intrinsic metrics from leaves to root.
        for nid in reversed(preorder):
            self._measure(nid, self.profile.width)

        # Pass 2: Top-down exact non-overlapping Rect allocation from root to leaves.
        canvas_rect = Rect(x=0, y=0, w=self.profile.width, h=self.profile.height)
        self._layout_node(self.doc.root_id, canvas_rect)

        leaf_area = sum(
            node.rect.area for node in self.node_traces if node.type not in CONTAINER_TYPES
        )
        canvas_area = self.profile.width * self.profile.height
        util_pct = round(min(100.0, max(0.0, (100.0 * leaf_area) / canvas_area)), 2)
        truncated_count = sum(1 for n in self.node_traces if n.truncated)

        trace = LayoutTrace(
            profile=self.profile.name,
            canvas_width=self.profile.width,
            canvas_height=self.profile.height,
            node_count=len(self.node_traces),
            truncated_count=truncated_count,
            utilization_pct=util_pct,
            nodes=self.node_traces,
            warnings=self.warnings,
        )
        return LayoutResult(boxes=self.boxes, trace=trace)


def solve_layout(doc: SurfaceDocument, profile: DisplayProfile) -> LayoutResult:
    """Solve deterministic non-overlapping pixel bounding boxes for ``doc`` on ``profile``."""
    return _LayoutSolver(doc, profile).solve()
