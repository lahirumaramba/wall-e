"""Unit tests for genui scaffolding, Mode, DisplayProfile, .env loader, and GenUIConfig."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

import genui
from genui.config import (
    DEFAULT_DISPLAY_PROFILE,
    DISPLAY_PROFILES,
    DisplayProfile,
    GenUIConfig,
    Mode,
    get_display_profile,
    load_dotenv_file,
)

GENUI_ROOT = Path(__file__).resolve().parent.parent


class TestScaffolding:
    def test_pyproject_toml_valid_and_complete(self) -> None:
        pyproject = GENUI_ROOT / "pyproject.toml"
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))

        project = data["project"]
        assert project["name"] == "wall-e-genui"
        assert project["requires-python"] == ">=3.12"

        deps = project["dependencies"]
        assert any(d.startswith("pillow") for d in deps)
        assert any(d.startswith("pydantic") for d in deps)

        opt = project["optional-dependencies"]
        assert set(opt.keys()) >= {"ai", "pi", "dev"}
        assert project["scripts"]["genui"] == "genui.__main__:main"
        assert data["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["src/genui"]

    def test_python_version_file(self) -> None:
        pv = (GENUI_ROOT / ".python-version").read_text(encoding="utf-8").strip()
        assert pv == "3.12.16"

    def test_package_exports(self) -> None:
        assert genui.__version__ == "0.1.0"
        assert genui.GenUIConfig is GenUIConfig
        assert genui.Mode is Mode


class TestModeEnum:
    def test_canonical_seven_modes(self) -> None:
        assert [m.value for m in Mode] == [
            "weather",
            "morning_brief",
            "focus_hud",
            "paperzine",
            "commute_glance",
            "auto",
            "prompt",
        ]

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("weather", Mode.WEATHER),
            ("morning-brief", Mode.MORNING_BRIEF),
            (" FOCUS_HUD ", Mode.FOCUS_HUD),
            ("Commute-Glance", Mode.COMMUTE_GLANCE),
            ("PaperZine", Mode.PAPERZINE),
            ("AUTO", Mode.AUTO),
            ("prompt", Mode.PROMPT),
        ],
    )
    def test_from_str_variants(self, raw: str, expected: Mode) -> None:
        assert Mode.from_str(raw) is expected

    def test_from_str_invalid_lists_valid_modes(self) -> None:
        with pytest.raises(ValueError, match="morning_brief"):
            Mode.from_str("invalid_mode")


class TestDisplayProfile:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("inky-7.3", (800, 480, 127, 6, 1.0)),
            (" INKY-7.3 ", (800, 480, 127, 6, 1.0)),
            ("inky-5.7", (600, 448, 131, 6, 0.82)),
            ("inky-4.0", (600, 400, 180, 6, 0.78)),
            ("inky-13.3", (1600, 1200, 150, 6, 1.85)),
        ],
    )
    def test_builtin_profiles(self, name: str, expected: tuple[int, int, int, int, float]) -> None:
        profile = get_display_profile(name)
        assert (
            profile.width,
            profile.height,
            profile.ppi,
            profile.colors,
            profile.scale,
        ) == expected
        assert profile.resolution == (expected[0], expected[1])

    def test_profile_is_frozen(self) -> None:
        profile = DISPLAY_PROFILES[DEFAULT_DISPLAY_PROFILE]
        with pytest.raises(ValidationError):
            profile.width = 100  # type: ignore[misc]

    def test_auto_without_hw_resolution_defaults_to_inky_73(self) -> None:
        assert get_display_profile("auto") == DISPLAY_PROFILES["inky-7.3"]

    @pytest.mark.parametrize(
        ("hw_res", "expected_name"),
        [
            ((800, 480), "inky-7.3"),
            ((600, 448), "inky-5.7"),
            ((600, 400), "inky-4.0"),
            ((1600, 1200), "inky-13.3"),
        ],
    )
    def test_auto_matches_builtin_resolutions(
        self, hw_res: tuple[int, int], expected_name: str
    ) -> None:
        assert get_display_profile("auto", hw_resolution=hw_res) == DISPLAY_PROFILES[expected_name]

    @pytest.mark.parametrize(
        ("hw_res", "expected_scale"),
        [
            ((1024, 600), 1.25),
            ((400, 240), 0.75),
            ((3200, 2400), 2.0),
        ],
    )
    def test_auto_synthesizes_custom_profile_with_clamped_scale(
        self, hw_res: tuple[int, int], expected_scale: float
    ) -> None:
        profile = get_display_profile("auto", hw_resolution=hw_res)
        assert profile.name == f"custom-{hw_res[0]}x{hw_res[1]}"
        assert profile.resolution == hw_res
        assert profile.scale == expected_scale
        assert profile.colors == 6

    @pytest.mark.parametrize(
        "bad_res",
        [(0, 480), (-100, 480), (800, 0), (True, 480), (800, False)],
    )
    def test_auto_rejects_invalid_hw_resolution(self, bad_res: tuple[object, object]) -> None:
        with pytest.raises(ValueError, match="Invalid hardware resolution"):
            get_display_profile("auto", hw_resolution=bad_res)  # type: ignore[arg-type]

    @pytest.mark.parametrize("bad_name", ["unknown", "", "   ", "inky-9.9"])
    def test_unknown_profile_raises(self, bad_name: str) -> None:
        with pytest.raises(ValueError, match="Valid profiles"):
            get_display_profile(bad_name)

    def test_display_profile_rejects_bool_dimensions(self) -> None:
        with pytest.raises(ValidationError):
            DisplayProfile(name="bad", width=True, height=480, ppi=127, scale=1.0)

    @pytest.mark.parametrize(
        "bad_scale",
        [float("inf"), float("-inf"), float("nan"), "inf", "-inf", "nan", 0.0, -1.0, True, False],
    )
    def test_display_profile_rejects_non_finite_and_invalid_scale(self, bad_scale: object) -> None:
        with pytest.raises(ValidationError):
            DisplayProfile(
                name="bad",
                width=800,
                height=480,
                ppi=127,
                scale=bad_scale,  # type: ignore[arg-type]
            )

    @pytest.mark.parametrize("bad_name", ["", "   ", "\t\n"])
    def test_display_profile_rejects_whitespace_only_name(self, bad_name: str) -> None:
        with pytest.raises(ValidationError):
            DisplayProfile(name=bad_name, width=800, height=480, ppi=127, scale=1.0)

    def test_display_profile_strips_padded_name(self) -> None:
        dp = DisplayProfile(name="  custom-panel  ", width=800, height=480, ppi=127, scale=1.0)
        assert dp.name == "custom-panel"


class TestGenUIConfigDefaultsAndEnv:
    def test_defaults_and_from_env_empty_match(self) -> None:
        env_snapshot = dict(os.environ)
        cfg_direct = GenUIConfig()
        cfg_env = GenUIConfig.from_env(env={})

        assert cfg_direct == cfg_env
        assert cfg_direct.model_id == "gemini-helium"
        assert cfg_direct.location == "San Francisco"
        assert cfg_direct.units == "metric"
        assert cfg_direct.display_profile == "inky-7.3"
        assert cfg_direct.rotation == 0
        assert cfg_direct.out_dir == Path("genui_out")
        assert cfg_direct.cache_dir == Path(".cache/genui")
        assert cfg_direct.cache_ttl_seconds == 900
        assert cfg_direct.feeds == []
        assert cfg_direct.context_file is None
        assert (cfg_direct.btn_a, cfg_direct.btn_b, cfg_direct.btn_c, cfg_direct.btn_d) == (
            5,
            6,
            16,
            24,
        )
        assert cfg_direct.sounds is False
        assert cfg_direct.min_refresh_seconds == 60
        assert cfg_direct.mic_hw == "plughw:CARD=Device,DEV=0"
        assert cfg_direct.speaker_hw == "plughw:CARD=sndrpigooglevoi,DEV=0"
        assert dict(os.environ) == env_snapshot

    def test_no_api_key_fields_stored_on_config(self) -> None:
        fields = set(GenUIConfig.model_fields.keys())
        assert "gemini_api_key" not in fields
        assert "api_key" not in fields
        assert "gemini_raw_api_key" not in fields
        dumped = GenUIConfig.from_env(
            env={"GEMINI_API_KEY": "secret-do-not-store", "GEMINI_RAW_API_KEY": "raw-secret"}
        ).model_dump()
        assert "secret-do-not-store" not in str(dumped)
        assert "raw-secret" not in str(dumped)

    def test_extra_forbid_on_config(self) -> None:
        with pytest.raises(ValidationError):
            GenUIConfig(unknown_field=123)  # type: ignore[call-arg]

    def test_from_env_does_not_load_cwd_dotenv_when_env_explicit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / ".env").write_text("GENUI_LOCATION=Mars\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        cfg = GenUIConfig.from_env(env={})
        assert cfg.location == "San Francisco"

        cfg_loaded = GenUIConfig.from_env(env={}, load_dotenv=True)
        assert cfg_loaded.location == "Mars"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("1", True),
            ("true", True),
            ("TRUE", True),
            ("yes", True),
            ("On", True),
            ("0", False),
            ("false", False),
            ("NO", False),
            ("off", False),
        ],
    )
    def test_env_sounds_boolean_variants(self, raw: str, expected: bool) -> None:
        cfg = GenUIConfig.from_env(env={"GENUI_SOUNDS": raw})
        assert cfg.sounds is expected

    def test_env_valid_variants(self) -> None:
        cfg = GenUIConfig.from_env(
            env={
                "GENUI_MODEL_ID": "  gemini-2.5-flash  ",
                "GENUI_LOCATION": "  Austin, TX ",
                "GENUI_UNITS": "IMPERIAL",
                "GENUI_DISPLAY_PROFILE": " AUTO ",
                "GENUI_ROTATION": " 180 ",
                "GENUI_OUT_DIR": "~/my_genui_out",
                "GENUI_CACHE_DIR": "~/my_cache",
                "GENUI_CACHE_TTL_SECONDS": "0",
                "GENUI_FEEDS": " https://a.example/rss , , https://b.example/atom#top , ",
                "GENUI_CONTEXT_FILE": "~/schedule.ics",
                "GENUI_BTN_C": "25",
                "GENUI_MIN_REFRESH_SECONDS": "120",
            }
        )
        assert cfg.model_id == "gemini-2.5-flash"
        assert cfg.location == "Austin, TX"
        assert cfg.units == "imperial"
        assert cfg.display_profile == "auto"
        assert cfg.resolve_display_profile((1600, 1200)) == DISPLAY_PROFILES["inky-13.3"]
        assert cfg.rotation == 180
        assert cfg.out_dir == Path("~/my_genui_out").expanduser()
        assert cfg.cache_dir == Path("~/my_cache").expanduser()
        assert cfg.cache_ttl_seconds == 0
        assert cfg.feeds == ["https://a.example/rss", "https://b.example/atom#top"]
        assert cfg.context_file == Path("~/schedule.ics").expanduser()
        assert cfg.btn_c == 25
        assert cfg.min_refresh_seconds == 120

    def test_blank_env_vars_fall_back_to_defaults(self) -> None:
        cfg = GenUIConfig.from_env(
            env={
                "GENUI_MODEL_ID": "",
                "GENUI_LOCATION": "   ",
                "GENUI_ROTATION": "  ",
                "GENUI_SOUNDS": "",
                "GENUI_BTN_A": "",
                "GENUI_FEEDS": "   ",
                "GENUI_CONTEXT_FILE": "   ",
            }
        )
        assert cfg == GenUIConfig()

    @pytest.mark.parametrize(
        "env_override",
        [
            {"GENUI_SOUNDS": "maybe"},
            {"GENUI_SOUNDS": "2"},
            {"GENUI_ROTATION": "90"},
            {"GENUI_ROTATION": "abc"},
            {"GENUI_UNITS": "kelvin"},
            {"GENUI_DISPLAY_PROFILE": "inky-9.9"},
            {"GENUI_BTN_A": "abc"},
            {"GENUI_BTN_A": "12.5"},
            {"GENUI_BTN_A": "-1"},
            {"GENUI_BTN_A": "28"},
            {"GENUI_BTN_A": "5", "GENUI_BTN_B": "5"},
            {"GENUI_CACHE_TTL_SECONDS": "-1"},
            {"GENUI_CACHE_TTL_SECONDS": "999999"},
            {"GENUI_MIN_REFRESH_SECONDS": "10"},
            {"GENUI_MIN_REFRESH_SECONDS": "0"},
            {"GENUI_MIN_REFRESH_SECONDS": "-5"},
            {"GENUI_FEEDS": "file:///etc/passwd"},
            {"GENUI_FEEDS": "javascript:alert(1)"},
            {"GENUI_FEEDS": "ftp://host/feed"},
            {"GENUI_FEEDS": "http://"},
            {"GENUI_FEEDS": "http://:80/rss"},
            {"GENUI_FEEDS": "http://user@/rss"},
            {"GENUI_FEEDS": "http://   /rss"},
            {"GENUI_FEEDS": "http://example.com/rss\r\nX-Inject: 1"},
            {"GENUI_FEEDS": "http://example.com/\x00rss"},
            {"GENUI_FEEDS": "http://example.com/\trss"},
            {"GENUI_FEEDS": "http://example.com/\x7frss"},
            {"GENUI_FEEDS": "http://example.com/\x80rss"},
            {"GENUI_FEEDS": "http://example.com/\x9brss"},
            {"GENUI_FEEDS": "http://example.com/\u200brss"},
            {"GENUI_FEEDS": "http://example.com/\u202erss"},
            {"GENUI_FEEDS": "http://example.com/feed with spaces"},
            {"GENUI_FEEDS": "http://example.com:abc/rss"},
            {"GENUI_FEEDS": "http://example.com:99999/rss"},
            {"GENUI_FEEDS": "http://[invalid/rss"},
        ],
    )
    def test_invalid_env_values_raise_value_error(self, env_override: dict[str, str]) -> None:
        with pytest.raises(ValueError):
            GenUIConfig.from_env(env=env_override)

    def test_valid_feed_urls_with_port_ipv6_and_fragment(self) -> None:
        cfg = GenUIConfig(
            feeds=[
                "http://192.168.1.5:8765/rss",
                "http://[::1]:8080/atom",
                "https://example.com/rss#main",
            ]
        )
        assert cfg.feeds == [
            "http://192.168.1.5:8765/rss",
            "http://[::1]:8080/atom",
            "https://example.com/rss#main",
        ]

    def test_bool_as_int_rejected_directly(self) -> None:
        with pytest.raises(ValidationError):
            GenUIConfig(btn_a=True)
        with pytest.raises(ValidationError):
            GenUIConfig(rotation=False)  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            GenUIConfig(cache_ttl_seconds=True)
        with pytest.raises(ValidationError):
            GenUIConfig(min_refresh_seconds=True)


class TestDotenvLoader:
    def test_missing_file_returns_empty_dict(self, tmp_path: Path) -> None:
        assert load_dotenv_file(tmp_path / "does_not_exist.env") == {}

    def test_parses_quotes_comments_exports_and_preserves_url_fragments(
        self, tmp_path: Path
    ) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(
            "\n".join(
                [
                    "# Header comment",
                    "",
                    'export GENUI_LOCATION="New York"',
                    "GENUI_MODEL_ID='gemini-custom\\nliteral'",
                    "GENUI_BTN_C=25 # 13.3 inch override",
                    "GENUI_FEEDS=https://example.com/rss#main,https://b.example/feed#top",
                    'ESCAPED="line1\\nline2\\t\\"quoted\\""',
                    "MALFORMED_LINE_WITHOUT_EQUALS",
                    "123INVALID=ignored",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        parsed = load_dotenv_file(env_file)
        assert parsed["GENUI_LOCATION"] == "New York"
        assert parsed["GENUI_MODEL_ID"] == r"gemini-custom\nliteral"
        assert parsed["GENUI_BTN_C"] == "25"
        assert parsed["GENUI_FEEDS"] == "https://example.com/rss#main,https://b.example/feed#top"
        assert parsed["ESCAPED"] == 'line1\nline2\t"quoted"'
        assert "MALFORMED_LINE_WITHOUT_EQUALS" not in parsed
        assert "123INVALID" not in parsed

    def test_precedence_explicit_env_over_dotenv_over_default(self, tmp_path: Path) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(
            "GENUI_LOCATION=London\nGENUI_UNITS=imperial\n",
            encoding="utf-8",
        )
        cfg = GenUIConfig.from_env(env={"GENUI_LOCATION": "Tokyo"}, dotenv_path=env_file)
        assert cfg.location == "Tokyo"
        assert cfg.units == "imperial"
        assert cfg.model_id == "gemini-helium"

    def test_repo_env_example_loads_cleanly(self) -> None:
        cfg = GenUIConfig.from_env(env={}, dotenv_path=GENUI_ROOT / ".env.example")
        assert cfg == GenUIConfig()

    def test_utf8_bom_does_not_drop_first_key(self, tmp_path: Path) -> None:
        env_file = tmp_path / "bom.env"
        env_file.write_bytes(b"\xef\xbb\xbfGENUI_LOCATION=Kyoto\nGENUI_ROTATION=180\n")
        parsed = load_dotenv_file(env_file)
        assert parsed == {"GENUI_LOCATION": "Kyoto", "GENUI_ROTATION": "180"}

    def test_quoted_values_with_trailing_inline_comments(self, tmp_path: Path) -> None:
        env_file = tmp_path / "quoted_comments.env"
        env_file.write_text(
            "\n".join(
                [
                    'GENUI_LOCATION="City #1" # inline comment',
                    'GENUI_MODEL_ID="gemini-helium" # comment',
                    "GENUI_MIC_HW='default #1' # comment",
                    'ESCAPED="say \\"hi\\" #1 \\\\" # trailing comment',
                    'EMPTY_DQ="" # empty double',
                    "EMPTY_SQ='' # empty single",
                    "UNQUOTED_URL=https://example.com/rss#main # trailing note",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        parsed = load_dotenv_file(env_file)
        assert parsed == {
            "GENUI_LOCATION": "City #1",
            "GENUI_MODEL_ID": "gemini-helium",
            "GENUI_MIC_HW": "default #1",
            "ESCAPED": 'say "hi" #1 \\',
            "EMPTY_DQ": "",
            "EMPTY_SQ": "",
            "UNQUOTED_URL": "https://example.com/rss#main",
        }

    def test_export_with_tab_and_preserve_export_prefix_key(self, tmp_path: Path) -> None:
        env_file = tmp_path / "export_tab.env"
        env_file.write_text(
            "export\tGENUI_LOCATION=Osaka\nexport  \t GENUI_UNITS=imperial\nexportKEY=kept_value\n",
            encoding="utf-8",
        )
        parsed = load_dotenv_file(env_file)
        assert parsed == {
            "GENUI_LOCATION": "Osaka",
            "GENUI_UNITS": "imperial",
            "exportKEY": "kept_value",
        }

    def test_empty_unquoted_values_with_inline_comments(self, tmp_path: Path) -> None:
        env_file = tmp_path / "empty_comments.env"
        env_file.write_text(
            "\n".join(
                [
                    "GENUI_FEEDS= # no feeds configured",
                    "GENUI_CONTEXT_FILE=\t# optional",
                    "GENUI_LOCATION=   # use default",
                    "KEY=#hash_no_space",
                    "URL_WITH_COMMENT=https://example.com/rss#top # trailing comment",
                    "URL_NO_COMMENT=https://example.com/rss#top",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        parsed = load_dotenv_file(env_file)
        assert parsed == {
            "GENUI_FEEDS": "",
            "GENUI_CONTEXT_FILE": "",
            "GENUI_LOCATION": "",
            "KEY": "#hash_no_space",
            "URL_WITH_COMMENT": "https://example.com/rss#top",
            "URL_NO_COMMENT": "https://example.com/rss#top",
        }

        cfg = GenUIConfig.from_env(env={}, dotenv_path=env_file)
        assert cfg.feeds == []
        assert cfg.context_file is None
        assert cfg.location == "San Francisco"

    def test_from_env_url_fragment_with_trailing_inline_comment(self, tmp_path: Path) -> None:
        env_file = tmp_path / "feed_comment.env"
        env_file.write_text(
            "GENUI_FEEDS=https://example.com/rss#top # trailing comment\n",
            encoding="utf-8",
        )
        cfg = GenUIConfig.from_env(env={}, dotenv_path=env_file)
        assert cfg.feeds == ["https://example.com/rss#top"]
