from __future__ import annotations

import os
import re
import stat
from pathlib import Path

import pytest
import yaml

from lead_radar.config import (
    PROFILES_DIR,
    PROJECT_ROOT,
    ConfigError,
    Settings,
    load_profile,
    load_profiles,
    load_settings,
    make_env,
    read_environment,
    unknown_setting_names,
)


def write_profile(tmp_path: Path, **changes: object) -> Path:
    data = yaml.safe_load((PROFILES_DIR / "automation-agency.yaml").read_text(encoding="utf-8"))
    data.update(changes)
    path = tmp_path / f"{data['name']}.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def test_the_shipped_profiles_load_with_openers_in_ukrainian_russian_and_english() -> None:
    profiles = load_profiles(PROFILES_DIR)
    assert set(profiles) == {"automation-agency", "recruiting-agency"}
    for profile in profiles.values():
        assert list(profile.opener_fallback) == ["uk", "ru", "en"], profile.name


def scoring(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "qualify_at": 60,
        "priority_b_at": 70,
        "priority_a_at": 80,
        "grade_margin": 5,
        "no_contact_penalty": 0,
        "size": {"solo": 0, "small": 0, "medium": 0, "large": 0, "unknown": 0},
    }
    values.update(overrides)
    return values


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"unknown_key": 1}, "unknown_key"),
        ({"scoring": scoring(qualify_at=90)}, "qualify_at <= priority_b_at"),
        (
            {"scoring": scoring(grade_margin=10)},
            "grade_margin must be smaller than each grade band",
        ),
        ({"scoring": scoring(grade_margin=-1)}, "grade_margin"),
        ({"opener_fallback": {"uk": "Привіт {firm}"}}, "needs an 'en' text"),
        ({"opener_fallback": {"en": "Hello {firm}"}}, "only the {name} placeholder"),
        ({"opener_fallback": {"en": "Hello", "ukr": "Привіт"}}, "a two-letter language code"),
        (
            {
                "osm": [
                    {"tag": "office=lawyer", "label": "a"},
                    {"tag": "office=lawyer", "label": "b"},
                ]
            },
            "osm tags must be unique",
        ),
        ({"osm": [{"tag": "office lawyer", "label": "a"}]}, "osm"),
        ({"pitches": [{"id": "none", "label": "x", "description": "y"}]}, "must not be 'none'"),
    ],
)
def test_a_bad_profile_names_its_problem(
    tmp_path: Path, changes: dict[str, object], problem: str
) -> None:
    with pytest.raises(ConfigError, match=problem):
        load_profile(write_profile(tmp_path, **changes))


def test_a_profile_file_must_match_its_name(tmp_path: Path) -> None:
    path = write_profile(tmp_path)
    renamed = path.rename(tmp_path / "other.yaml")
    with pytest.raises(ConfigError, match="must match the file name"):
        load_profile(renamed)


def test_an_empty_profile_folder_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="no profiles"):
        load_profiles(tmp_path)


def test_misspelt_settings_are_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert unknown_setting_names(
        ["LEAD_RADAR_MODEL", "LEAD_RADAR_MODLE", "PATH", "lead_radar_db_path"]
    ) == ["LEAD_RADAR_MODLE"]
    # OPENAI_API_KEY is the name for the key; a LEAD_RADAR_ form would be silently ignored
    assert unknown_setting_names(["LEAD_RADAR_OPENAI_API_KEY"]) == ["LEAD_RADAR_OPENAI_API_KEY"]
    env_file = tmp_path / ".env"
    env_file.write_text("LEAD_RADAR_CONCURENCY=2\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="LEAD_RADAR_CONCURENCY"):
        load_settings({}, env_file)


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("LEAD_RADAR_CONCURRENCY", "0", "concurrency"),
        ("LEAD_RADAR_MODEL_CALLS", "0", "model_calls"),
        ("LEAD_RADAR_MODEL_CALLS", "6", "model_calls"),
    ],
)
def test_invalid_values_are_errors(
    name: str, value: str, problem: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=problem):
        load_settings(dict(os.environ), tmp_path / "missing.env")


def test_the_model_judges_each_firm_three_times_by_default(tmp_path: Path) -> None:
    assert load_settings({}, tmp_path / "missing.env").model_calls == 3


@pytest.mark.parametrize(
    "url",
    [
        "http://download.geofabrik.de/europe/ukraine-latest.osm.pbf",
        "https://download.geofabrik.de/europe/ukraine.html",
        "https://download.geofabrik.de/europe/ukraine-latest.osm.pbf?x=1",
    ],
)
def test_the_map_must_be_an_https_pbf_file(
    url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LEAD_RADAR_MAP_URL", url)
    with pytest.raises(ConfigError, match=r"map_url: Value error, must be an https://"):
        load_settings(dict(os.environ), tmp_path / "missing.env")


# Defaults that compose.yaml sets on purpose to something else than the code does.
COMPOSE_ONLY = {
    "LEAD_RADAR_OLLAMA_URL": "inside Docker, Ollama on this machine is host.docker.internal",
}


def test_compose_defaults_match_the_code() -> None:
    """compose.yaml repeats some defaults (${NAME:-default}); they must not drift apart."""
    compose = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    environment = compose["services"]["lead-radar"]["environment"]
    pattern = re.compile(r"^\$\{(LEAD_RADAR_[A-Z_]+):-(.*)\}$")
    checked = 0
    for name, value in environment.items():
        match = pattern.match(str(value))
        if match is None or match.group(1) in COMPOSE_ONLY:
            continue
        assert match.group(1) == name
        field = Settings.model_fields[name.removeprefix("LEAD_RADAR_").lower()]
        assert match.group(2) == str(field.default), name
        checked += 1
    assert checked >= 4


# Settings of .env.example that mean something only outside Docker, where compose sets its own.
OUTSIDE_DOCKER = {
    "LEAD_RADAR_DB_PATH", "LEAD_RADAR_MAP_DIR", "LEAD_RADAR_OLLAMA_URL", "LEAD_RADAR_WEB_FIXTURES"
}  # fmt: skip


def test_every_setting_in_the_example_reaches_the_container() -> None:
    """compose passes only the variables it names, so a setting it leaves out is silently
    ignored in Docker."""
    example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    named = set(re.findall(r"^#? ?(LEAD_RADAR_[A-Z_]+)=", example, re.MULTILINE))
    compose = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    passed = set(compose["services"]["lead-radar"]["environment"])
    assert named - OUTSIDE_DOCKER - passed == set()
    assert "LEAD_RADAR_REVIEWER" in named


def test_make_env_fills_only_empty_generated_secrets(tmp_path: Path) -> None:
    example = tmp_path / ".env.example"
    example.write_text(
        "LEAD_RADAR_API_TOKEN=\nN8N_ENCRYPTION_KEY=\nOPENAI_API_KEY=\n", encoding="utf-8"
    )
    target = tmp_path / ".env"
    assert make_env(target, example) == ["LEAD_RADAR_API_TOKEN", "N8N_ENCRYPTION_KEY"]
    first = target.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY=\n" in first
    assert len(first.splitlines()[0]) > len("LEAD_RADAR_API_TOKEN=") + 30
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert make_env(target, example) == []
    assert target.read_text(encoding="utf-8") == first


def test_the_process_environment_wins_over_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("AIRTABLE_TABLE=FromFile\nAIRTABLE_BASE_ID=appFromFile\n", encoding="utf-8")
    monkeypatch.setenv("AIRTABLE_TABLE", "FromProcess")
    values = read_environment(env_file)
    assert (values["AIRTABLE_TABLE"], values["AIRTABLE_BASE_ID"]) == ("FromProcess", "appFromFile")
