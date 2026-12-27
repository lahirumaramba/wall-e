"""Unit tests for genui.schema.catalog (F01 SurfaceDocument & F02 19-Component Catalog)."""

from __future__ import annotations

import math
from typing import Any

import pytest
from pydantic import ValidationError

from genui.config import Mode
from genui.schema.catalog import (
    COLOR_TOKENS,
    COMPONENT_MODELS,
    COMPONENT_REGISTRY,
    COMPONENT_TYPES,
    CONTAINER_TYPES,
    DATA_VIZ_TYPES,
    EDITORIAL_TYPES,
    ICON_NAMES,
    ID_REGEX,
    MAX_COMPONENTS,
    MAX_TREE_DEPTH,
    PHYSICAL_INKS,
    UI_ICON_NAMES,
    WEATHER_ICON_NAMES,
    BadgeComponent,
    BannerComponent,
    BarChartComponent,
    BarItem,
    CardComponent,
    CheckItem,
    ChecklistComponent,
    ColumnComponent,
    DividerComponent,
    GridComponent,
    HeaderComponent,
    KeyValueListComponent,
    KpiMetricComponent,
    KVItem,
    ProgressBarComponent,
    QrCodeComponent,
    RowComponent,
    SparklineComponent,
    SurfaceDocument,
    TextComponent,
    ThemeSpec,
    TimelineComponent,
    TimelineEvent,
    WeatherHeroComponent,
    is_container,
)


def _sample_component_dicts() -> dict[str, dict[str, Any]]:
    return {
        "column": {"id": "c_col", "type": "column", "children": ["c_hdr"]},
        "row": {"id": "c_row", "type": "row", "children": ["c_txt", "c_bdg"]},
        "grid": {"id": "c_grid", "type": "grid", "columns": 2, "children": ["c_kpi", "c_wh"]},
        "card": {"id": "c_card", "type": "card", "title": "Summary", "children": ["c_q"]},
        "header": {"id": "c_hdr", "type": "header", "title": "Morning Brief"},
        "text": {"id": "c_txt", "type": "text", "content": "Clear skies through noon."},
        "badge": {"id": "c_bdg", "type": "badge", "label": "LIVE", "icon": "spark"},
        "banner": {"id": "c_bnr", "type": "banner", "title": "Wind Advisory", "severity": "warn"},
        "quote": {
            "id": "c_q",
            "type": "quote",
            "text": "Simplicity is prerequisite for reliability.",
        },
        "divider": {"id": "c_div", "type": "divider"},
        "kpi_metric": {"id": "c_kpi", "type": "kpi_metric", "label": "AQI", "value": "24"},
        "weather_hero": {
            "id": "c_wh",
            "type": "weather_hero",
            "temp": "18°C",
            "condition": "Partly Cloudy",
            "icon": "partly_cloudy",
        },
        "sparkline": {
            "id": "c_spk",
            "type": "sparkline",
            "label": "24h Temp",
            "values": [12.0, 14.5, 18.0, 16.0],
        },
        "bar_chart": {
            "id": "c_bar",
            "type": "bar_chart",
            "label": "Rain %",
            "bars": [{"label": "9a", "value": 0.0}, {"label": "12p", "value": 35.0}],
        },
        "progress_bar": {
            "id": "c_prg",
            "type": "progress_bar",
            "label": "Daylight",
            "value": 6.5,
            "max_value": 12.0,
        },
        "checklist": {
            "id": "c_chk",
            "type": "checklist",
            "items": [{"text": "Review PR", "state": "active", "meta": "10m"}],
        },
        "timeline": {
            "id": "c_tl",
            "type": "timeline",
            "events": [{"time": "09:30", "title": "Standup", "status": "next"}],
        },
        "key_value_list": {
            "id": "c_kv",
            "type": "key_value_list",
            "items": [{"key": "Sunrise", "value": "06:42"}],
        },
        "qr_code": {"id": "c_qr", "type": "qr_code", "data": "https://example.com"},
    }


def test_catalog_constants() -> None:
    assert len(COLOR_TOKENS) == 8
    assert len(PHYSICAL_INKS) == 6
    assert set(COLOR_TOKENS) > PHYSICAL_INKS

    assert len(WEATHER_ICON_NAMES) == 11
    assert len(UI_ICON_NAMES) == 15
    assert len(ICON_NAMES) == 26
    assert set(WEATHER_ICON_NAMES) < set(ICON_NAMES)
    assert set(UI_ICON_NAMES).isdisjoint(WEATHER_ICON_NAMES)

    assert set(CONTAINER_TYPES) == {"column", "row", "grid", "card"}
    assert len(EDITORIAL_TYPES) == 6
    assert len(DATA_VIZ_TYPES) == 9
    assert len(COMPONENT_TYPES) == 19
    assert len(COMPONENT_MODELS) == 19
    assert set(COMPONENT_REGISTRY.keys()) == COMPONENT_TYPES
    assert MAX_COMPONENTS == 60
    assert MAX_TREE_DEPTH == 6


def test_theme_and_envelope() -> None:
    theme = ThemeSpec()
    assert theme.canvas_bg == "white"
    assert theme.accent == "blue"
    assert theme.style == "editorial"
    assert theme.border_ink == "black"

    with pytest.raises(ValidationError):
        ThemeSpec(canvas_bg="red")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ThemeSpec(accent="white")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ThemeSpec(style="minimal")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ThemeSpec(border_ink="yellow")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ThemeSpec(extra_key=1)  # type: ignore[call-arg]

    for mode in Mode:
        doc = SurfaceDocument(
            mode=mode,
            title="Test Screen",
            root_id="root",
            components=[
                ColumnComponent(id="root", children=["t1"]),
                TextComponent(id="t1", content="Hi"),
            ],
        )
        assert doc.schema_version == "1.0"
        assert doc.refresh_hint_minutes == 30
        assert doc.rationale == ""
        assert doc.theme == ThemeSpec()
        assert doc.mode is mode

    # String mode coercion
    doc_str_mode = SurfaceDocument.model_validate(
        {
            "mode": "morning_brief",
            "title": "Brief",
            "root_id": "root",
            "components": [{"id": "root", "type": "column", "children": ["t1"]}],
        }
    )
    assert doc_str_mode.mode is Mode.MORNING_BRIEF

    # Invalid mode & schema_version
    with pytest.raises(ValidationError):
        SurfaceDocument.model_validate(
            {
                "mode": "invalid_mode",
                "title": "X",
                "root_id": "root",
                "components": [{"id": "root", "type": "column", "children": ["a"]}],
            }
        )
    with pytest.raises(ValidationError):
        SurfaceDocument.model_validate(
            {
                "schema_version": "2.0",
                "mode": "weather",
                "title": "X",
                "root_id": "root",
                "components": [{"id": "root", "type": "column", "children": ["a"]}],
            }
        )

    # Envelope bounds
    with pytest.raises(ValidationError):
        SurfaceDocument(
            mode=Mode.WEATHER,
            title="",
            root_id="root",
            components=[ColumnComponent(id="root", children=["a"])],
        )
    with pytest.raises(ValidationError):
        SurfaceDocument(
            mode=Mode.WEATHER,
            title="x" * 81,
            root_id="root",
            components=[ColumnComponent(id="root", children=["a"])],
        )
    with pytest.raises(ValidationError):
        SurfaceDocument(
            mode=Mode.WEATHER,
            title="Ok",
            rationale="r" * 241,
            root_id="root",
            components=[ColumnComponent(id="root", children=["a"])],
        )
    with pytest.raises(ValidationError):
        SurfaceDocument(
            mode=Mode.WEATHER,
            title="Ok",
            refresh_hint_minutes=0,
            root_id="root",
            components=[ColumnComponent(id="root", children=["a"])],
        )
    with pytest.raises(ValidationError):
        SurfaceDocument(
            mode=Mode.WEATHER,
            title="Ok",
            refresh_hint_minutes=1441,
            root_id="root",
            components=[ColumnComponent(id="root", children=["a"])],
        )
    with pytest.raises(ValidationError):
        SurfaceDocument(mode=Mode.WEATHER, title="Ok", root_id="root", components=[])
    with pytest.raises(ValidationError):
        SurfaceDocument(
            mode=Mode.WEATHER,
            title="Ok",
            root_id="root",
            components=[TextComponent(id=f"t{i}", content="x") for i in range(61)],
        )

    # Helper methods
    doc = SurfaceDocument(
        mode=Mode.WEATHER,
        title="Helpers",
        root_id="root",
        components=[
            ColumnComponent(id="root", children=["hdr"]),
            HeaderComponent(id="hdr", title="Hi"),
        ],
    )
    cmap = doc.component_map()
    assert set(cmap.keys()) == {"root", "hdr"}
    assert doc.get_component("hdr") == cmap["hdr"]
    assert doc.get_component("missing") is None
    assert doc.root_component().id == "root"
    assert is_container(doc.root_component()) is True
    assert is_container(cmap["hdr"]) is False

    doc_missing_root = SurfaceDocument(
        mode=Mode.WEATHER,
        title="Missing Root",
        root_id="nope",
        components=[HeaderComponent(id="hdr", title="Hi")],
    )
    with pytest.raises(KeyError):
        doc_missing_root.root_component()


@pytest.mark.parametrize("comp_type", sorted(COMPONENT_TYPES))
def test_all_19_components_direct_and_union_dispatch(comp_type: str) -> None:
    sample = _sample_component_dicts()[comp_type]
    model_cls = COMPONENT_REGISTRY[comp_type]

    # Direct Python construction without explicit type kwarg
    kwargs_no_type = {k: v for k, v in sample.items() if k != "type"}
    direct = model_cls(**kwargs_no_type)
    assert direct.type == comp_type  # type: ignore[attr-defined]
    assert is_container(direct) is (comp_type in CONTAINER_TYPES)  # type: ignore[arg-type]

    # Discriminated union dispatch via SurfaceDocument.model_validate
    doc = SurfaceDocument.model_validate(
        {
            "mode": "weather",
            "title": f"Test {comp_type}",
            "root_id": sample["id"],
            "components": [sample],
        }
    )
    assert isinstance(doc.components[0], model_cls)


def test_all_19_components_json_roundtrip() -> None:
    all_dicts = list(_sample_component_dicts().values())
    assert len(all_dicts) == 19
    doc = SurfaceDocument.model_validate(
        {
            "mode": "auto",
            "title": "Full 19-Component Catalog",
            "root_id": "c_col",
            "components": all_dicts,
        }
    )
    serialized = doc.model_dump_json()
    reloaded = SurfaceDocument.model_validate_json(serialized)
    assert reloaded == doc


def test_unknown_or_missing_component_type() -> None:
    with pytest.raises(ValidationError) as exc_unknown:
        SurfaceDocument.model_validate(
            {
                "mode": "weather",
                "title": "Bad",
                "root_id": "x",
                "components": [{"id": "x", "type": "script"}],
            }
        )
    assert exc_unknown.value.errors()[0]["type"] == "union_tag_invalid"

    with pytest.raises(ValidationError) as exc_missing:
        SurfaceDocument.model_validate(
            {
                "mode": "weather",
                "title": "Bad",
                "root_id": "x",
                "components": [{"id": "x"}],
            }
        )
    assert exc_missing.value.errors()[0]["type"] == "union_tag_not_found"


@pytest.mark.parametrize("comp_type", sorted(COMPONENT_TYPES))
def test_extra_forbid_all_19_components(comp_type: str) -> None:
    sample = dict(_sample_component_dicts()[comp_type])
    sample["unexpected_prop"] = "nope"
    with pytest.raises(ValidationError) as exc:
        SurfaceDocument.model_validate(
            {
                "mode": "weather",
                "title": "Extra",
                "root_id": sample["id"],
                "components": [sample],
            }
        )
    assert any(e["type"] == "extra_forbidden" for e in exc.value.errors())


def test_extra_forbid_envelope_and_subitems() -> None:
    with pytest.raises(ValidationError):
        SurfaceDocument.model_validate(
            {
                "mode": "weather",
                "title": "Extra",
                "root_id": "c_col",
                "components": [_sample_component_dicts()["column"]],
                "extra_root": True,
            }
        )
    for model_cls, valid_kwargs in (
        (BarItem, {"label": "A", "value": 1.0}),
        (CheckItem, {"text": "Task"}),
        (TimelineEvent, {"time": "09:00", "title": "Sync"}),
        (KVItem, {"key": "K", "value": "V"}),
    ):
        with pytest.raises(ValidationError):
            model_cls(**valid_kwargs, bogus=1)  # type: ignore[call-arg]


@pytest.mark.parametrize("valid_id", ["a", "root_1", "card-2A", "x" * 40])
def test_id_slug_valid(valid_id: str) -> None:
    assert ID_REGEX.fullmatch(valid_id) is not None
    doc = SurfaceDocument(
        mode=Mode.WEATHER,
        title="ID OK",
        root_id=valid_id,
        components=[ColumnComponent(id=valid_id, children=[valid_id])],
    )
    assert doc.root_id == valid_id


@pytest.mark.parametrize("bad_id", ["", "x" * 41, "bad id", "a.b", "a/b", "café", "abc\n"])
def test_id_slug_invalid(bad_id: str) -> None:
    assert ID_REGEX.fullmatch(bad_id) is None
    with pytest.raises(ValidationError):
        TextComponent(id=bad_id, content="hi")
    with pytest.raises(ValidationError):
        ColumnComponent(id="root", children=[bad_id])
    with pytest.raises(ValidationError):
        SurfaceDocument(
            mode=Mode.WEATHER,
            title="Bad root",
            root_id=bad_id,
            components=[ColumnComponent(id="root", children=["t1"])],
        )


def test_component_bounds_containers() -> None:
    # Column weights length & positivity
    col = ColumnComponent(
        id="c1", children=["a", "b"], weights=[1, 2.5], gap=32, padding=32, border=3
    )
    assert col.weights == [1.0, 2.5]
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["a", "b"], weights=[1.0])
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["a"], weights=[])
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["a"], weights=[0.0])
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["a"], weights=[-1.0])
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=[f"n{i}" for i in range(13)])

    # Row max 6 children + weights
    row = RowComponent(id="r1", children=["a", "b"], weights=[1.0, 2.0])
    assert row.gap == 10
    with pytest.raises(ValidationError):
        RowComponent(id="r1", children=[f"n{i}" for i in range(7)])
    with pytest.raises(ValidationError):
        RowComponent(id="r1", children=["a", "b"], weights=[1.0])

    # Grid columns 1..4
    grid = GridComponent(id="g1", children=["a", "b"], columns=4)
    assert grid.equal_height is True
    with pytest.raises(ValidationError):
        GridComponent(id="g1", children=["a"], columns=0)
    with pytest.raises(ValidationError):
        GridComponent(id="g1", children=["a"], columns=5)

    # Card padding 4..20, bg default white
    card = CardComponent(id="k1", children=["a"])
    assert card.bg == "white"
    assert card.padding == 10
    with pytest.raises(ValidationError):
        CardComponent(id="k1", children=["a"], padding=3)
    with pytest.raises(ValidationError):
        CardComponent(id="k1", children=["a"], padding=21)
    with pytest.raises(ValidationError):
        CardComponent(id="k1", children=[f"n{i}" for i in range(9)])


def test_component_bounds_editorial_and_dataviz() -> None:
    # Divider works with zero optional props
    div = DividerComponent(id="d1")
    assert div.orientation == "horizontal"
    assert div.thickness == 1
    with pytest.raises(ValidationError):
        DividerComponent(id="d1", thickness=5)

    # WeatherHero accepts all 11 weather icons, rejects UI-only icon
    for w_icon in WEATHER_ICON_NAMES:
        wh = WeatherHeroComponent(id="w1", temp="20°C", condition="Clear", icon=w_icon)  # type: ignore[arg-type]
        assert wh.icon == w_icon
    with pytest.raises(ValidationError):
        WeatherHeroComponent(id="w1", temp="20°C", condition="Coffee", icon="coffee")  # type: ignore[arg-type]

    # Badge, Banner, KpiMetric accept all 26 icons and reject unknown
    for icon in ICON_NAMES:
        assert BadgeComponent(id="b1", label="OK", icon=icon).icon == icon  # type: ignore[arg-type]
        assert BannerComponent(id="bn1", title="Hi", icon=icon).icon == icon  # type: ignore[arg-type]
        assert KpiMetricComponent(id="k1", label="L", value="1", icon=icon).icon == icon  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        BadgeComponent(id="b1", label="OK", icon="not_an_icon")  # type: ignore[arg-type]

    # Sparkline negative + constant values allowed; x_labels 2..6
    spk = SparklineComponent(
        id="s1", label="Temp", values=[-15.0, -5.0, -5.0], x_labels=["6a", "12p"]
    )
    assert spk.values == [-15.0, -5.0, -5.0]
    SparklineComponent(id="s2", label="Flat", values=[20.0, 20.0, 20.0])
    with pytest.raises(ValidationError):
        SparklineComponent(id="s1", label="TooShort", values=[1.0])
    with pytest.raises(ValidationError):
        SparklineComponent(id="s1", label="BadX", values=[1.0, 2.0], x_labels=["only_one"])
    with pytest.raises(ValidationError):
        SparklineComponent(id="s1", label="BadX", values=[1.0, 2.0], x_labels=["a"] * 7)

    # BarChart value >= 0, max_value > 0
    bc = BarChartComponent(
        id="bc1", label="Zero", bars=[BarItem(label="Mon", value=0.0)], max_value=10.0
    )
    assert bc.bars[0].value == 0.0
    with pytest.raises(ValidationError):
        BarItem(label="Mon", value=-0.1)
    with pytest.raises(ValidationError):
        BarChartComponent(
            id="bc1", label="Bad", bars=[BarItem(label="M", value=1.0)], max_value=0.0
        )

    # ProgressBar explicitly allows value > max_value (clamped by renderer)
    pb = ProgressBarComponent(id="p1", label="Over", value=120, max_value=100, segments=4)
    assert pb.value == 120.0
    assert pb.max_value == 100.0
    with pytest.raises(ValidationError):
        ProgressBarComponent(id="p1", label="Neg", value=-1.0, max_value=100.0)
    with pytest.raises(ValidationError):
        ProgressBarComponent(id="p1", label="ZeroMax", value=10.0, max_value=0.0)

    # Checklist, Timeline, KeyValueList, QrCode
    assert len(ChecklistComponent(id="ch1", items=[CheckItem(text="A")]).items) == 1
    assert (
        len(TimelineComponent(id="tl1", events=[TimelineEvent(time="9a", title="Go")]).events) == 1
    )
    assert len(KeyValueListComponent(id="kv1", items=[KVItem(key="A", value="B")]).items) == 1
    assert QrCodeComponent(id="qr1", data="https://example.com").fg == "black"
    with pytest.raises(ValidationError):
        QrCodeComponent(id="qr1", data="x" * 257)


@pytest.mark.parametrize("bad_float", [math.nan, math.inf, -math.inf])
def test_non_finite_floats_rejected_all_7_sites(bad_float: float) -> None:
    with pytest.raises(ValidationError):
        SparklineComponent(id="s1", label="L", values=[1.0, bad_float])
    with pytest.raises(ValidationError):
        BarChartComponent(id="b1", label="L", bars=[BarItem(label="A", value=bad_float)])
    with pytest.raises(ValidationError):
        BarChartComponent(
            id="b1", label="L", bars=[BarItem(label="A", value=1.0)], max_value=bad_float
        )
    with pytest.raises(ValidationError):
        ProgressBarComponent(id="p1", label="L", value=bad_float, max_value=10.0)
    with pytest.raises(ValidationError):
        ProgressBarComponent(id="p1", label="L", value=1.0, max_value=bad_float)
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["a"], weights=[bad_float])
    with pytest.raises(ValidationError):
        RowComponent(id="r1", children=["a"], weights=[bad_float])


@pytest.mark.parametrize("bad_bool", [True, False])
def test_bool_rejected_on_int_and_float_fields(bad_bool: bool) -> None:
    with pytest.raises(ValidationError):
        SurfaceDocument(
            mode=Mode.WEATHER,
            title="Bool",
            refresh_hint_minutes=bad_bool,
            root_id="c1",
            components=[ColumnComponent(id="c1", children=["t1"])],
        )
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["t1"], gap=bad_bool)
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["t1"], padding=bad_bool)
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["t1"], border=bad_bool)
    with pytest.raises(ValidationError):
        ColumnComponent(id="c1", children=["t1"], weights=[bad_bool])
    with pytest.raises(ValidationError):
        RowComponent(id="r1", children=["t1"], weights=[bad_bool])
    with pytest.raises(ValidationError):
        GridComponent(id="g1", children=["t1"], columns=bad_bool)
    with pytest.raises(ValidationError):
        TextComponent(id="t1", content="hi", max_lines=bad_bool)
    with pytest.raises(ValidationError):
        DividerComponent(id="d1", thickness=bad_bool)
    with pytest.raises(ValidationError):
        SparklineComponent(id="s1", label="L", values=[1.0, bad_bool])
    with pytest.raises(ValidationError):
        BarItem(label="A", value=bad_bool)
    with pytest.raises(ValidationError):
        BarChartComponent(
            id="b1", label="L", bars=[BarItem(label="A", value=1.0)], max_value=bad_bool
        )
    with pytest.raises(ValidationError):
        ProgressBarComponent(id="p1", label="L", value=bad_bool, max_value=10.0)
    with pytest.raises(ValidationError):
        ProgressBarComponent(id="p1", label="L", value=1.0, max_value=bad_bool)
    with pytest.raises(ValidationError):
        ProgressBarComponent(id="p1", label="L", value=1.0, max_value=10.0, segments=bad_bool)


def test_int_promotes_cleanly_to_float() -> None:
    pb = ProgressBarComponent(id="p1", label="L", value=50, max_value=100)
    assert pb.value == 50.0
    assert pb.max_value == 100.0
    spk = SparklineComponent(id="s1", label="L", values=[1, 2, 3])
    assert spk.values == [1.0, 2.0, 3.0]
    col = ColumnComponent(id="c1", children=["a", "b"], weights=[1, 2])
    assert col.weights == [1.0, 2.0]


def test_model_json_schema_integrity() -> None:
    schema = SurfaceDocument.model_json_schema()
    items = schema["properties"]["components"]["items"]
    mapping = items["discriminator"]["mapping"]
    assert set(mapping.keys()) == COMPONENT_TYPES
    assert len(mapping) == 19

    defs = schema["$defs"]
    for ref in mapping.values():
        def_name = ref.removeprefix("#/$defs/")
        comp_def = defs[def_name]
        assert comp_def.get("additionalProperties") is False
        assert "type" in comp_def.get("required", [])
        assert "id" in comp_def.get("required", [])

    # Verify zero leaked non-standard Pydantic constraint keys
    leaked: list[str] = []

    def _walk(node: Any, path: str = "$") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("gt", "ge", "lt", "le"):
                    leaked.append(f"{path}.{k}")
                if k in ("properties", "$defs") and isinstance(v, dict):
                    for child_k, child_v in v.items():
                        _walk(child_v, f"{path}.{k}.{child_k}")
                else:
                    _walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")

    _walk(schema)
    assert leaked == []
