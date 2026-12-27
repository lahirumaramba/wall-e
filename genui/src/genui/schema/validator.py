"""Graph, depth, numeric, security, and Spectra 6 contrast validator for SurfaceDocument."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from typing import Any, Literal, NoReturn

from pydantic import BaseModel, Field, ValidationError

from genui.schema.catalog import (
    COMPONENT_TYPES,
    CONTAINER_TYPES,
    ID_REGEX,
    MAX_COMPONENTS,
    MAX_TREE_DEPTH,
    ColorToken,
    Component,
    SurfaceDocument,
    ThemeSpec,
)

MIN_NODES: int = 1
MAX_NODES: int = MAX_COMPONENTS
MAX_DEPTH: int = MAX_TREE_DEPTH
UNSAFE_QR_SCHEMES: tuple[str, ...] = ("javascript:", "vbscript:", "data:")
SMALL_TEXT_VARIANTS: frozenset[str] = frozenset({"body", "caption", "mono"})
LARGE_TEXT_VARIANTS: frozenset[str] = frozenset({"display", "h1", "h2"})
_CHILD_PATH_RE: re.Pattern[str] = re.compile(r"\.children\[\d+\]$")


class ValidationIssue(BaseModel):
    """Single structured validation error or warning with actionable repair hint."""

    code: str
    path: str
    message: str
    severity: Literal["error", "warning"]
    hint: str = ""


class ValidationReport(BaseModel):
    """Aggregated validation outcome for a SurfaceDocument candidate."""

    valid: bool
    errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)
    document: SurfaceDocument | None = None


class SchemaValidationError(ValueError):
    """Exception wrapper carrying a failed ``ValidationReport``."""

    def __init__(self, report: ValidationReport) -> None:
        self.report = report
        summary = "; ".join(
            f"{issue.code}@{issue.path}: {issue.message}" for issue in report.errors
        )
        super().__init__(summary or "SurfaceDocument validation failed")


def resolve_color_token(token: ColorToken | str, theme: ThemeSpec) -> str:
    """Resolve semantic ``"accent"`` to ``theme.accent``; pass other tokens through."""
    return theme.accent if token == "accent" else token


class _NonFiniteConstantError(ValueError):
    """Internal error raised when strict JSON parsing encounters NaN or Infinity."""


def _reject_non_finite_constant(token: str) -> NoReturn:
    raise _NonFiniteConstantError(f"Non-finite JSON constant not allowed: {token}")


def _detect_unsafe_qr_scheme(data: str) -> str | None:
    cleaned = (
        "".join(ch for ch in data if unicodedata.category(ch) not in ("Cc", "Cf")).strip().lower()
    )
    for scheme in UNSAFE_QR_SCHEMES:
        if cleaned.startswith(scheme):
            return scheme[:-1]
    return None


def _is_id_path(path: str) -> bool:
    return path == "root_id" or path.endswith(".id") or bool(_CHILD_PATH_RE.search(path))


def _format_pydantic_loc(loc: tuple[int | str, ...]) -> str:
    parts: list[int | str] = list(loc)
    if (
        len(parts) >= 3
        and parts[0] == "components"
        and isinstance(parts[1], int)
        and isinstance(parts[2], str)
        and parts[2] in COMPONENT_TYPES
    ):
        parts.pop(2)

    if not parts:
        return "$"

    formatted = str(parts[0])
    for part in parts[1:]:
        if isinstance(part, int):
            formatted += f"[{part}]"
        else:
            formatted += f".{part}"
    return formatted


def _pydantic_error_to_issue(err: Any) -> ValidationIssue:
    loc = tuple(err.get("loc", ()))
    err_type = str(err.get("type", "unknown"))
    msg = str(err.get("msg", "Invalid value"))
    ctx = err.get("ctx") or {}
    path = _format_pydantic_loc(loc)

    code: str
    hint: str

    if err_type == "union_tag_invalid":
        code = "UNKNOWN_COMPONENT_TYPE"
        supported = ", ".join(sorted(COMPONENT_TYPES))
        hint = f"Use one of the 19 supported component types: {supported}."
    elif err_type == "union_tag_not_found":
        code = "MISSING_COMPONENT_TYPE"
        hint = "Include a valid 'type' field from the 19-component catalog on every component."
    elif err_type == "extra_forbidden":
        code = "EXTRA_FIELD"
        hint = (
            "Remove unknown property; all SurfaceDocument and component schemas forbid extra keys."
        )
    elif err_type == "missing":
        code = "MISSING_FIELD"
        hint = "Add the required field defined in the component catalog."
    elif err_type in ("string_pattern_mismatch", "string_too_short", "string_too_long"):
        if _is_id_path(path):
            code = "INVALID_ID_FORMAT"
            hint = "Use ASCII slugs matching ^[a-zA-Z0-9_-]{1,40}$."
        elif err_type == "string_too_long":
            code = "STRING_TOO_LONG"
            max_len = ctx.get("max_length")
            hint = (
                f"Shorten text to at most {max_len} characters."
                if max_len is not None
                else "Shorten text to fit within the field max_length."
            )
        elif err_type == "string_too_short":
            code = "STRING_TOO_SHORT"
            min_len = ctx.get("min_length")
            hint = (
                f"Provide at least {min_len} characters."
                if min_len is not None
                else "Provide a non-empty string."
            )
        else:
            code = "PATTERN_MISMATCH"
            hint = "Update the string to match the required pattern."
    elif err_type == "finite_number":
        code = "NON_FINITE_NUMBER"
        hint = "Replace NaN or Infinity with a finite numeric value."
    elif err_type == "value_error":
        lower_msg = msg.lower()
        if "finite" in lower_msg:
            code = "NON_FINITE_NUMBER"
            hint = "Replace NaN or Infinity with a finite numeric value."
        elif "weights length" in lower_msg:
            code = "WEIGHTS_LENGTH_MISMATCH"
            if not path.endswith(".weights"):
                path = f"{path}.weights"
            hint = "Match weights length exactly to children length, or omit weights."
        elif "boolean" in lower_msg:
            code = "TYPE_ERROR"
            hint = "Use an integer or finite float rather than a boolean value."
        else:
            code = "SCHEMA_VALUE_ERROR"
            hint = "Update the value to satisfy the SurfaceDocument schema constraints."
    elif err_type in ("too_short", "too_long"):
        if path == "components":
            code = "NODE_COUNT_OUT_OF_RANGE"
            hint = f"Keep total components between {MIN_NODES} and {MAX_NODES}."
        elif err_type == "too_short":
            code = "COLLECTION_TOO_SHORT"
            min_len = ctx.get("min_length")
            hint = (
                f"Include at least {min_len} items."
                if min_len is not None
                else "Add more items to meet the minimum length."
            )
        else:
            code = "COLLECTION_TOO_LONG"
            max_len = ctx.get("max_length")
            hint = (
                f"Limit collection to at most {max_len} items."
                if max_len is not None
                else "Reduce collection size to fit within the maximum length."
            )
    elif err_type in ("greater_than", "greater_than_equal", "less_than", "less_than_equal"):
        code = "NUMERIC_OUT_OF_RANGE"
        bound_parts = [f"{k}={v}" for k, v in ctx.items()]
        bound_str = f" ({', '.join(bound_parts)})" if bound_parts else ""
        hint = f"Provide a numeric value within the allowed range{bound_str}."
    elif err_type in ("literal_error", "enum"):
        code = "INVALID_ENUM_VALUE"
        expected = ctx.get("expected", "")
        hint = (
            f"Use one of the allowed values: {expected}."
            if expected
            else "Use one of the allowed enum values from the component catalog."
        )
    elif err_type in (
        "int_parsing",
        "float_parsing",
        "bool_parsing",
        "string_type",
        "list_type",
        "dict_type",
        "int_type",
        "float_type",
        "bool_type",
    ):
        code = "TYPE_ERROR"
        hint = "Match the expected JSON type in the component catalog."
    else:
        code = f"SCHEMA_{err_type.upper()}"
        hint = "Update the value to match the SurfaceDocument schema."

    return ValidationIssue(
        code=code,
        path=path,
        message=msg,
        severity="error",
        hint=hint,
    )


def _check_finite_number(
    value: Any,
    path: str,
    add_issue: Any,
    *,
    min_inclusive: float | None = None,
    min_exclusive: float | None = None,
) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        add_issue(
            "TYPE_ERROR",
            path,
            f"Expected finite number, got {type(value).__name__}.",
            "error",
            "Use a finite JSON number (not a boolean or non-numeric type).",
        )
        return
    if not math.isfinite(value):
        add_issue(
            "NON_FINITE_NUMBER",
            path,
            f"Non-finite numeric value {value!r} is not allowed.",
            "error",
            "Replace NaN or Infinity with a finite numeric value.",
        )
        return
    if min_exclusive is not None and value <= min_exclusive:
        add_issue(
            "NUMERIC_OUT_OF_RANGE",
            path,
            f"Value {value} must be greater than {min_exclusive}.",
            "error",
            f"Use a finite number strictly greater than {min_exclusive}.",
        )
    elif min_inclusive is not None and value < min_inclusive:
        add_issue(
            "NUMERIC_OUT_OF_RANGE",
            path,
            f"Value {value} must be greater than or equal to {min_inclusive}.",
            "error",
            f"Use a finite number greater than or equal to {min_inclusive}.",
        )


def _container_child_bg(comp: Component, parent_bg: str, theme: ThemeSpec) -> str:
    comp_bg = getattr(comp, "bg", None)
    if comp_bg is not None:
        return resolve_color_token(comp_bg, theme)
    return parent_bg


def _same_color_hint(raw_fg: str, resolved_fg: str, bg: str) -> str:
    accent_note = f" ('accent' resolves to {resolved_fg!r})" if raw_fg == "accent" else ""
    if bg == "black":
        suggestion = "Use 'white' or 'yellow' ink on a black background."
    elif bg == "white":
        suggestion = "Use 'black', 'blue', 'red', or 'green' ink on a white background."
    else:
        suggestion = f"Use 'white' or 'black' ink contrasting with the {bg!r} background."
    return f"Foreground {resolved_fg!r}{accent_note} matches background {bg!r}. {suggestion}"


def validate_document(
    doc: SurfaceDocument | dict[str, Any] | str,
    strict: bool = False,
) -> ValidationReport:
    """Validate a SurfaceDocument from JSON string, dict, or model instance.

    Never raises ``JSONDecodeError``, ``ValidationError``, ``TypeError``, or
    ``RecursionError``; all issues are returned in ``ValidationReport``.
    """
    # ------------------------------------------------------------------
    # Stage 1: Input Coercion & JSON Parsing
    # ------------------------------------------------------------------
    parsed_doc: SurfaceDocument
    if isinstance(doc, str):
        try:
            raw = json.loads(doc, parse_constant=_reject_non_finite_constant)
        except json.JSONDecodeError as exc:
            issue = ValidationIssue(
                code="JSON_PARSE_ERROR",
                path="$",
                message=f"Malformed JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}",
                severity="error",
                hint=(
                    "Return a single valid RFC 8259 JSON object matching SurfaceDocument "
                    "without markdown fences or trailing commas."
                ),
            )
            return ValidationReport(valid=False, errors=[issue], warnings=[], document=None)
        except _NonFiniteConstantError as exc:
            issue = ValidationIssue(
                code="NON_FINITE_NUMBER",
                path="$",
                message=str(exc),
                severity="error",
                hint="Replace NaN/Infinity literals with finite JSON numbers.",
            )
            return ValidationReport(valid=False, errors=[issue], warnings=[], document=None)
        except (RecursionError, ValueError) as exc:
            issue = ValidationIssue(
                code="JSON_PARSE_ERROR",
                path="$",
                message=f"Unable to parse JSON input: {exc}",
                severity="error",
                hint=(
                    "Return a single valid RFC 8259 JSON object matching SurfaceDocument "
                    "without excessive nesting or oversized integer literals."
                ),
            )
            return ValidationReport(valid=False, errors=[issue], warnings=[], document=None)

        if not isinstance(raw, dict):
            issue = ValidationIssue(
                code="INVALID_ROOT_TYPE",
                path="$",
                message=f"Expected a JSON object at document root, got {type(raw).__name__}.",
                severity="error",
                hint=(
                    "Provide a top-level JSON object with schema_version, mode, title, "
                    "root_id, and components."
                ),
            )
            return ValidationReport(valid=False, errors=[issue], warnings=[], document=None)
        raw_dict: dict[str, Any] | None = raw
    elif isinstance(doc, dict):
        raw_dict = doc
    elif isinstance(doc, SurfaceDocument):
        raw_dict = None
        parsed_doc = doc
    else:
        issue = ValidationIssue(
            code="INVALID_INPUT_TYPE",
            path="$",
            message=f"Expected SurfaceDocument, dict, or JSON str, got {type(doc).__name__}.",
            severity="error",
            hint="Pass a SurfaceDocument instance, dict, or JSON string.",
        )
        return ValidationReport(valid=False, errors=[issue], warnings=[], document=None)

    # ------------------------------------------------------------------
    # Stage 2: Pydantic Schema Conformance
    # ------------------------------------------------------------------
    if raw_dict is not None:
        try:
            parsed_doc = SurfaceDocument.model_validate(raw_dict)
        except ValidationError as exc:
            issues = [_pydantic_error_to_issue(err) for err in exc.errors()]
            return ValidationReport(valid=False, errors=issues, warnings=[], document=None)

    # ------------------------------------------------------------------
    # Stage 3: Semantic, Graph, Depth, Numeric, Security & Contrast Checks
    # ------------------------------------------------------------------
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    def _add(
        code: str,
        path: str,
        message: str,
        severity: Literal["error", "warning"] = "error",
        hint: str = "",
    ) -> None:
        issue = ValidationIssue(
            code=code,
            path=path,
            message=message,
            severity=severity,
            hint=hint,
        )
        if severity == "error":
            errors.append(issue)
        else:
            warnings.append(issue)

    # 3.1 Node count bounds
    node_count = len(parsed_doc.components)
    if node_count < MIN_NODES or node_count > MAX_NODES:
        _add(
            "NODE_COUNT_OUT_OF_RANGE",
            "components",
            f"Document has {node_count} components; expected between {MIN_NODES} and {MAX_NODES}.",
            "error",
            f"Keep total components between {MIN_NODES} and {MAX_NODES}.",
        )

    # 3.2 ID format & uniqueness
    if not isinstance(parsed_doc.root_id, str) or not ID_REGEX.fullmatch(parsed_doc.root_id):
        _add(
            "INVALID_ID_FORMAT",
            "root_id",
            f"Invalid root_id {parsed_doc.root_id!r}; must match ^[a-zA-Z0-9_-]{{1,40}}$.",
            "error",
            "Use an ASCII slug (1-40 characters: letters, digits, '_' or '-').",
        )

    id_to_index: dict[str, int] = {}
    id_to_comp: dict[str, Component] = {}
    for idx, comp in enumerate(parsed_doc.components):
        if not isinstance(comp.id, str) or not ID_REGEX.fullmatch(comp.id):
            _add(
                "INVALID_ID_FORMAT",
                f"components[{idx}].id",
                f"Invalid component ID {comp.id!r}; must match ^[a-zA-Z0-9_-]{{1,40}}$.",
                "error",
                "Use an ASCII slug (1-40 characters: letters, digits, '_' or '-').",
            )
        if comp.id in id_to_index:
            _add(
                "DUPLICATE_ID",
                f"components[{idx}].id",
                f"Duplicate component ID {comp.id!r} "
                f"(first defined at components[{id_to_index[comp.id]}]).",
                "error",
                "Assign a unique ASCII slug ID to every component.",
            )
        else:
            id_to_index[comp.id] = idx
            id_to_comp[comp.id] = comp

    # 3.3 root_id existence & container requirement
    root_exists = parsed_doc.root_id in id_to_comp
    if not root_exists:
        _add(
            "MISSING_ROOT",
            "root_id",
            f"root_id {parsed_doc.root_id!r} does not exist in components.",
            "error",
            "Set root_id to the ID of a container component (column, row, grid, or card) "
            "present in components.",
        )
    elif id_to_comp[parsed_doc.root_id].type not in CONTAINER_TYPES:
        root_type = id_to_comp[parsed_doc.root_id].type
        _add(
            "ROOT_NOT_CONTAINER",
            "root_id",
            f"Root component {parsed_doc.root_id!r} has type {root_type!r}; "
            "root must be a container (card, column, grid, row).",
            "error",
            "Wrap top-level components in a 'column', 'row', 'grid', or 'card' container "
            "and point root_id to it.",
        )

    # 3.4 Per-component numeric, weights & QR security invariants (all components)
    for idx, comp in enumerate(parsed_doc.components):
        if comp.type in ("column", "row"):
            weights = comp.weights
            if weights is not None:
                if len(weights) != len(comp.children):
                    _add(
                        "WEIGHTS_LENGTH_MISMATCH",
                        f"components[{idx}].weights",
                        f"Component {comp.id!r} ({comp.type}) has {len(weights)} weights "
                        f"for {len(comp.children)} children.",
                        "error",
                        "Match weights length exactly to children length, or omit weights.",
                    )
                for w_idx, w in enumerate(weights):
                    _check_finite_number(
                        w, f"components[{idx}].weights[{w_idx}]", _add, min_exclusive=0.0
                    )
        elif comp.type == "sparkline":
            for v_idx, v in enumerate(comp.values):
                _check_finite_number(v, f"components[{idx}].values[{v_idx}]", _add)
        elif comp.type == "bar_chart":
            for b_idx, bar in enumerate(comp.bars):
                _check_finite_number(
                    bar.value, f"components[{idx}].bars[{b_idx}].value", _add, min_inclusive=0.0
                )
            if comp.max_value is not None:
                _check_finite_number(
                    comp.max_value, f"components[{idx}].max_value", _add, min_exclusive=0.0
                )
        elif comp.type == "progress_bar":
            _check_finite_number(comp.value, f"components[{idx}].value", _add, min_inclusive=0.0)
            _check_finite_number(
                comp.max_value, f"components[{idx}].max_value", _add, min_exclusive=0.0
            )
        elif comp.type == "qr_code":
            bad_scheme = _detect_unsafe_qr_scheme(comp.data)
            if bad_scheme is not None:
                _add(
                    "UNSAFE_QR_SCHEME",
                    f"components[{idx}].data",
                    f"QR code {comp.id!r} uses disallowed URL scheme '{bad_scheme}:'.",
                    "error",
                    "Use https://, http://, mailto:, or plain non-executable text in qr_code.data.",
                )

    # 3.5 Graph Integrity (edges, 3-color DFS cycles, reachability/depth, orphans)
    parent_of: dict[str, str] = {}
    for idx, comp in enumerate(parsed_doc.components):
        if comp.type not in CONTAINER_TYPES:
            continue
        seen_local: set[str] = set()
        for c_idx, child_id in enumerate(comp.children):
            if not isinstance(child_id, str) or not ID_REGEX.fullmatch(child_id):
                _add(
                    "INVALID_ID_FORMAT",
                    f"components[{idx}].children[{c_idx}]",
                    f"Invalid child ID {child_id!r}; must match ^[a-zA-Z0-9_-]{{1,40}}$.",
                    "error",
                    "Use an ASCII slug (1-40 characters: letters, digits, '_' or '-').",
                )
            if child_id == comp.id:
                _add(
                    "SELF_REFERENCE",
                    f"components[{idx}].children[{c_idx}]",
                    f"Component {comp.id!r} references itself as a child ({comp.id} -> {comp.id}).",
                    "error",
                    f"Remove {comp.id!r} from its own children list.",
                )
            elif child_id not in id_to_comp:
                _add(
                    "DANGLING_CHILD_REF",
                    f"components[{idx}].children[{c_idx}]",
                    f"Container {comp.id!r} references missing child ID {child_id!r}.",
                    "error",
                    f"Define a component with id={child_id!r} or remove it from "
                    f"{comp.id!r}.children.",
                )
            else:
                if child_id in seen_local:
                    _add(
                        "DUPLICATE_CHILD_REF",
                        f"components[{idx}].children[{c_idx}]",
                        f"Child {child_id!r} appears multiple times in {comp.id!r}.children.",
                        "error",
                        "List each child ID only once; create a separate component with a "
                        "unique ID if you need a duplicate.",
                    )
                else:
                    seen_local.add(child_id)
                    if child_id in parent_of:
                        _add(
                            "SHARED_CHILD_REF",
                            f"components[{idx}].children[{c_idx}]",
                            f"Child {child_id!r} is referenced by multiple parents "
                            f"({parent_of[child_id]!r} and {comp.id!r}); "
                            "layout boxes require a strict tree.",
                            "error",
                            f"Each node can have only one parent; duplicate {child_id!r} "
                            "under a new unique ID for the second parent.",
                        )
                    else:
                        parent_of[child_id] = comp.id

    # Iterative 3-color DFS cycle detection (immune to RecursionError)
    unvisited, visiting, visited_color = 0, 1, 2
    color: dict[str, int] = {}
    reported_back_edges: set[tuple[str, str]] = set()

    dfs_starts: list[str] = []
    if root_exists:
        dfs_starts.append(parsed_doc.root_id)
    for comp in parsed_doc.components:
        if comp.id in id_to_comp and comp.id not in dfs_starts:
            dfs_starts.append(comp.id)

    for start_id in dfs_starts:
        if color.get(start_id, unvisited) != unvisited:
            continue
        path_stack: list[str] = []
        pos_in_stack: dict[str, int] = {}
        # Stack frame: (node_id, next_child_index)
        frames: list[tuple[str, int]] = [(start_id, 0)]
        color[start_id] = visiting
        pos_in_stack[start_id] = 0
        path_stack.append(start_id)

        while frames:
            u, child_pos = frames[-1]
            u_comp = id_to_comp[u]
            children = u_comp.children if u_comp.type in CONTAINER_TYPES else ()

            if child_pos >= len(children):
                frames.pop()
                path_stack.pop()
                del pos_in_stack[u]
                color[u] = visited_color
                continue

            frames[-1] = (u, child_pos + 1)
            neighbor = children[child_pos]
            if neighbor == u or neighbor not in id_to_comp:
                continue

            neighbor_state = color.get(neighbor, unvisited)
            if neighbor_state == visiting:
                if (u, neighbor) not in reported_back_edges:
                    reported_back_edges.add((u, neighbor))
                    cycle_path = " -> ".join(
                        str(x) for x in [*path_stack[pos_in_stack[neighbor] :], neighbor]
                    )
                    _add(
                        "CYCLE_DETECTED",
                        f"components[{id_to_index[u]}].children",
                        f"Cycle detected in component graph: {cycle_path}.",
                        "error",
                        "Break the cycle by removing the back-edge child reference so the "
                        "graph is a strict tree.",
                    )
            elif neighbor_state == unvisited:
                color[neighbor] = visiting
                pos_in_stack[neighbor] = len(path_stack)
                path_stack.append(neighbor)
                frames.append((neighbor, 0))

    # Iterative reachability, effective inherited background & max depth walk
    reachable: set[str] = set()
    node_parent_bg: dict[str, str] = {}
    theme = parsed_doc.theme

    if root_exists:
        # Stack items: (node_id, depth, inherited_bg)
        walk_stack: list[tuple[str, int, str]] = [(parsed_doc.root_id, 1, theme.canvas_bg)]
        while walk_stack:
            nid, depth, inherited_bg = walk_stack.pop()
            if nid in reachable:
                continue
            reachable.add(nid)
            node_parent_bg[nid] = inherited_bg

            if depth > MAX_DEPTH:
                _add(
                    "MAX_DEPTH_EXCEEDED",
                    f"components[{id_to_index[nid]}]",
                    f"Component {nid!r} is at depth {depth}, exceeding max depth "
                    f"{MAX_DEPTH} (root is depth 1).",
                    "error",
                    f"Flatten nested containers so the tree has at most {MAX_DEPTH} levels.",
                )

            comp = id_to_comp[nid]
            if comp.type in CONTAINER_TYPES:
                child_bg = _container_child_bg(comp, inherited_bg, theme)
                for child_id in reversed(comp.children):
                    if child_id in id_to_comp and child_id not in reachable:
                        walk_stack.append((child_id, depth + 1, child_bg))

        # Orphan unreachable nodes
        orphan_severity: Literal["error", "warning"] = "error" if strict else "warning"
        for idx, comp in enumerate(parsed_doc.components):
            if id_to_index.get(comp.id) != idx:
                continue
            if comp.id not in reachable:
                _add(
                    "ORPHAN_NODE",
                    f"components[{idx}]",
                    f"Component {comp.id!r} ({comp.type}) is unreachable from "
                    f"root_id {parsed_doc.root_id!r}.",
                    orphan_severity,
                    f"Add {comp.id!r} to a container's children list or remove the "
                    "unused component.",
                )

    # ------------------------------------------------------------------
    # 3.6 Spectra 6 Contrast Rules
    # ------------------------------------------------------------------
    if theme.border_ink == theme.canvas_bg:
        _add(
            "THEME_BORDER_SAME_AS_BG",
            "theme.border_ink",
            f"theme.border_ink ({theme.border_ink!r}) matches "
            f"theme.canvas_bg ({theme.canvas_bg!r}).",
            "warning",
            "Choose a border_ink contrasting with theme.canvas_bg "
            "(e.g. 'black' on 'white', or 'white' on 'black').",
        )

    for idx, comp in enumerate(parsed_doc.components):
        bg = node_parent_bg.get(comp.id, theme.canvas_bg)

        if comp.type == "text":
            fg = resolve_color_token(comp.color, theme)
            if fg == bg:
                _add(
                    "CONTRAST_SAME_COLOR",
                    f"components[{idx}].color",
                    f"Text {comp.id!r} foreground {fg!r} matches effective background {bg!r}.",
                    "error",
                    _same_color_hint(comp.color, fg, bg),
                )
            elif fg == "yellow" and bg == "white":
                if comp.variant in SMALL_TEXT_VARIANTS:
                    _add(
                        "CONTRAST_LOW_YELLOW_ON_WHITE",
                        f"components[{idx}].color",
                        f"Text {comp.id!r} uses 'yellow' ink for small variant "
                        f"{comp.variant!r} on 'white' background.",
                        "error",
                        f"Yellow small text ({comp.variant!r}) on white is illegible on "
                        "Spectra 6 e-ink. Use 'black', 'blue', 'red', or 'green' ink on white, "
                        "or use 'yellow' as a badge/banner background with 'black' text.",
                    )
                else:
                    _add(
                        "CONTRAST_YELLOW_ON_WHITE_HEADING",
                        f"components[{idx}].color",
                        f"Heading text {comp.id!r} ({comp.variant}) uses 'yellow' ink "
                        "on 'white' background.",
                        "warning",
                        "Consider darker ink ('black', 'blue', 'red', 'green') on white "
                        "or place yellow text on a black surface.",
                    )
            elif fg == "white" and bg == "yellow":
                _add(
                    "CONTRAST_LOW_WHITE_ON_YELLOW",
                    f"components[{idx}].color",
                    f"Text {comp.id!r} uses 'white' ink on 'yellow' background.",
                    "warning",
                    "Use 'black' foreground ink on 'yellow' backgrounds for crisp "
                    "e-ink legibility.",
                )

        elif comp.type == "badge":
            if comp.fg is not None:
                badge_bg = resolve_color_token(comp.bg, theme)
                fg = resolve_color_token(comp.fg, theme)
                if fg == badge_bg:
                    _add(
                        "CONTRAST_SAME_COLOR",
                        f"components[{idx}].fg",
                        f"Badge {comp.id!r} foreground {fg!r} matches badge "
                        f"background {badge_bg!r}.",
                        "error",
                        _same_color_hint(comp.fg, fg, badge_bg),
                    )
                elif fg == "yellow" and badge_bg == "white":
                    _add(
                        "CONTRAST_LOW_YELLOW_ON_WHITE",
                        f"components[{idx}].fg",
                        f"Badge {comp.id!r} uses 'yellow' foreground on 'white' background.",
                        "error",
                        "Use 'black', 'blue', 'red', or 'green' text on a white badge, "
                        "or use bg='yellow' with fg='black'.",
                    )
                elif fg == "white" and badge_bg == "yellow":
                    _add(
                        "CONTRAST_LOW_WHITE_ON_YELLOW",
                        f"components[{idx}].fg",
                        f"Badge {comp.id!r} uses 'white' foreground on 'yellow' background.",
                        "warning",
                        "Use 'black' foreground ink on 'yellow' backgrounds for crisp "
                        "e-ink legibility.",
                    )

        elif comp.type == "qr_code":
            qr_fg = resolve_color_token(comp.fg, theme)
            qr_bg = resolve_color_token(comp.bg, theme)
            if qr_fg == qr_bg:
                _add(
                    "CONTRAST_SAME_COLOR",
                    f"components[{idx}].fg",
                    f"QR code {comp.id!r} foreground {qr_fg!r} matches background {qr_bg!r}.",
                    "error",
                    "Use high-contrast QR colors (default fg='black', bg='white').",
                )
            elif (qr_fg == "yellow" and qr_bg == "white") or (
                qr_fg == "white" and qr_bg == "yellow"
            ):
                _add(
                    "CONTRAST_LOW_YELLOW_ON_WHITE",
                    f"components[{idx}].fg",
                    f"QR code {comp.id!r} uses low-contrast yellow/white combination "
                    f"({qr_fg!r} on {qr_bg!r}).",
                    "error",
                    "Yellow/white QR codes lack optical contrast for scanners; "
                    "use fg='black' on bg='white'.",
                )
            if qr_fg == "muted" or qr_bg == "muted":
                _add(
                    "QR_MUTED_COLOR",
                    f"components[{idx}]",
                    f"QR code {comp.id!r} uses 'muted' stipple ink which can impair "
                    "optical scanning.",
                    "warning",
                    "Avoid 'muted' stipple in QR codes; use solid 'black' on 'white'.",
                )

        elif comp.type == "kpi_metric":
            fg = resolve_color_token(comp.value_color, theme)
            if fg == bg:
                _add(
                    "CONTRAST_SAME_COLOR",
                    f"components[{idx}].value_color",
                    f"KPI metric {comp.id!r} value_color {fg!r} matches effective "
                    f"background {bg!r}.",
                    "error",
                    _same_color_hint(comp.value_color, fg, bg),
                )
            elif fg == "yellow" and bg == "white":
                _add(
                    "CONTRAST_YELLOW_ON_WHITE_HEADING",
                    f"components[{idx}].value_color",
                    f"KPI metric {comp.id!r} uses 'yellow' value_color on 'white' background.",
                    "warning",
                    "Consider 'black', 'blue', 'red', or 'green' ink on white "
                    "for sharper e-ink contrast.",
                )

        elif comp.type == "key_value_list":
            for item_idx, item in enumerate(comp.items):
                if item.value_color is None:
                    continue
                fg = resolve_color_token(item.value_color, theme)
                if fg == bg:
                    _add(
                        "CONTRAST_SAME_COLOR",
                        f"components[{idx}].items[{item_idx}].value_color",
                        f"Key-value item {comp.id!r}[{item_idx}] value_color {fg!r} "
                        f"matches effective background {bg!r}.",
                        "error",
                        _same_color_hint(item.value_color, fg, bg),
                    )
                elif fg == "yellow" and bg == "white":
                    _add(
                        "CONTRAST_LOW_YELLOW_ON_WHITE",
                        f"components[{idx}].items[{item_idx}].value_color",
                        f"Key-value item {comp.id!r}[{item_idx}] uses 'yellow' text "
                        "on 'white' background.",
                        "error",
                        "Yellow small text on white is illegible on Spectra 6 e-ink; "
                        "use 'black', 'blue', 'red', or 'green'.",
                    )

        elif comp.type == "sparkline":
            fg = resolve_color_token(comp.color, theme)
            if fg == bg:
                _add(
                    "CONTRAST_SAME_COLOR",
                    f"components[{idx}].color",
                    f"Sparkline {comp.id!r} color {fg!r} matches effective background {bg!r}.",
                    "error",
                    _same_color_hint(comp.color, fg, bg),
                )

        elif comp.type == "bar_chart":
            default_fg = resolve_color_token(comp.default_color, theme)
            reported_default_bg = False
            for b_idx, bar in enumerate(comp.bars):
                if bar.color is not None:
                    bar_fg = resolve_color_token(bar.color, theme)
                    if bar_fg == bg:
                        _add(
                            "CONTRAST_SAME_COLOR",
                            f"components[{idx}].bars[{b_idx}].color",
                            f"Bar {b_idx} in {comp.id!r} color {bar_fg!r} matches "
                            f"effective background {bg!r}.",
                            "error",
                            _same_color_hint(bar.color, bar_fg, bg),
                        )
                elif default_fg == bg and not reported_default_bg:
                    reported_default_bg = True
                    _add(
                        "CONTRAST_SAME_COLOR",
                        f"components[{idx}].default_color",
                        f"Bar chart {comp.id!r} default_color {default_fg!r} matches "
                        f"effective background {bg!r}.",
                        "error",
                        _same_color_hint(comp.default_color, default_fg, bg),
                    )

        elif comp.type == "progress_bar":
            fg = resolve_color_token(comp.color, theme)
            if fg == bg:
                _add(
                    "CONTRAST_SAME_COLOR",
                    f"components[{idx}].color",
                    f"Progress bar {comp.id!r} color {fg!r} matches effective background {bg!r}.",
                    "error",
                    _same_color_hint(comp.color, fg, bg),
                )

        elif comp.type == "divider":
            fg = resolve_color_token(comp.color, theme)
            if fg == bg:
                _add(
                    "CONTRAST_SAME_COLOR",
                    f"components[{idx}].color",
                    f"Divider {comp.id!r} color {fg!r} matches effective background {bg!r}.",
                    "error",
                    _same_color_hint(comp.color, fg, bg),
                )

        elif comp.type == "quote":
            accent_fg = resolve_color_token(comp.accent, theme)
            if accent_fg == bg:
                _add(
                    "CONTRAST_SAME_COLOR",
                    f"components[{idx}].accent",
                    f"Quote {comp.id!r} accent {accent_fg!r} matches effective background {bg!r}.",
                    "error",
                    _same_color_hint(comp.accent, accent_fg, bg),
                )

        elif comp.type in ("header", "weather_hero"):
            if comp.accent is not None and resolve_color_token(comp.accent, theme) == bg:
                _add(
                    "CONTRAST_LOW_ACCENT",
                    f"components[{idx}].accent",
                    f"Component {comp.id!r} ({comp.type}) accent matches "
                    f"effective background {bg!r}.",
                    "warning",
                    f"Choose an accent ink distinct from {bg!r}.",
                )

        elif comp.type == "timeline":
            for e_idx, ev in enumerate(comp.events):
                if ev.accent is not None and resolve_color_token(ev.accent, theme) == bg:
                    _add(
                        "CONTRAST_LOW_ACCENT",
                        f"components[{idx}].events[{e_idx}].accent",
                        f"Timeline event {comp.id!r}[{e_idx}] accent matches "
                        f"effective background {bg!r}.",
                        "warning",
                        f"Choose an accent ink distinct from {bg!r}.",
                    )

    is_valid = len(errors) == 0
    return ValidationReport(
        valid=is_valid,
        errors=errors,
        warnings=warnings,
        document=parsed_doc if is_valid else None,
    )
