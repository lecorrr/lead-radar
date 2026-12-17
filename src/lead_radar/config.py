"""Configuration: settings from the environment, profiles from YAML, the project's paths, and the
.env file of a local run."""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Literal

import yaml
from dotenv import dotenv_values
from openai.types.shared import ReasoningEffort
from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from lead_radar import __version__
from lead_radar.contracts import Profile

PACKAGE_DIR = Path(__file__).resolve().parent
PROFILES_DIR = PACKAGE_DIR / "profiles"
# The checkout's root, for files beside the code: .env, data/, evals/. An installed copy (the
# Docker image) gets its paths from the environment instead.
PROJECT_ROOT = PACKAGE_DIR.parents[1]
ENV_FILE = PROJECT_ROOT / ".env"
ENV_PREFIX = "LEAD_RADAR_"


class ConfigError(Exception):
    """A setting, a profile or a setup file is missing or invalid."""


ModelKind = Literal["openai", "ollama", "baseline"]
ReviewerKind = Literal["auto", "openai", "baseline", "off"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX, env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore"
    )

    api_token: SecretStr | None = None
    model: ModelKind = "openai"
    # OpenAI's own variable name, so the key is set once for every tool
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    openai_model: str = "gpt-6-luna"
    openai_reasoning_effort: ReasoningEffort = "low"
    openai_max_output_tokens: int = Field(default=2000, ge=200, le=16000)
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "gemma4:12b"
    ollama_num_ctx: int = Field(default=12288, ge=2048, le=131072)
    model_timeout_s: float = Field(default=60.0, gt=0, le=600)
    db_path: Path = PROJECT_ROOT / "data" / "lead-radar.sqlite3"
    profiles_dir: Path = PROFILES_DIR
    # A folder of saved websites (evals/sites) read instead of the internet: tests and demos.
    web_fixtures: Path | None = None
    user_agent: str = f"lead-radar/{__version__} (+https://github.com/lecorrr/lead-radar)"
    concurrency: int = Field(default=4, ge=1, le=16)
    # How many times the model judges each firm, at once. Each answer is judged on its own and
    # the firm gets the middle score (qualify.combine). One answer was too noisy: two runs of the
    # same 40 firms gave 5 of 17 firms another grade.
    model_calls: int = Field(default=3, ge=1, le=5)
    # The reviewer: a stronger model that judges some of each run's firms again, on their saved
    # pages, when lead-radar learns from the run (learning.py). Its decision counts as right
    # where no person or outcome says otherwise. "auto" is OpenAI when OPENAI_API_KEY is set,
    # else off; "off" learns from outcomes and the code's checks alone.
    reviewer: ReviewerKind = "auto"
    reviewer_openai_model: str = "gpt-6.2-sol"
    reviewer_reasoning_effort: ReasoningEffort = "high"
    # reasoning counts as output, and high effort reasons at length
    reviewer_max_output_tokens: int = Field(default=16000, ge=200, le=64000)
    # firms reviewed after each run: the unsure ones first, then a few at random
    review_limit: int = Field(default=10, ge=0, le=100)
    firm_timeout_s: float = Field(default=90.0, gt=0, le=600)
    page_timeout_s: float = Field(default=10.0, gt=0, le=60)
    max_pages: int = Field(default=3, ge=1, le=5)
    max_page_bytes: int = Field(default=1_500_000, ge=10_000, le=10_000_000)
    # The OpenStreetMap extract the firms are read from. Geofabrik publishes a .md5 file beside
    # each one, and the download is checked against it.
    map_url: str = "https://download.geofabrik.de/europe/ukraine/ukraine-latest.osm.pbf"
    map_dir: Path = PROJECT_ROOT / "data" / "map"
    # 6, not 7: the copy of last week's run is a little under 7 days old at the next one
    map_max_age_days: int = Field(default=6, ge=1, le=90)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("map_url")
    @classmethod
    def _an_https_pbf(cls, value: str) -> str:
        if not value.startswith("https://") or not value.endswith(".osm.pbf"):
            raise ValueError("must be an https:// address of an .osm.pbf file")
        return value


def unknown_setting_names(names: Iterable[str]) -> list[str]:
    """LEAD_RADAR_* names that are not settings: a misspelt key fails instead of doing nothing."""
    known = {
        f"{ENV_PREFIX}{name.upper()}"
        for name, field in Settings.model_fields.items()
        if field.validation_alias is None
    }
    return sorted(
        name for name in names if name.upper().startswith(ENV_PREFIX) and name.upper() not in known
    )


def load_settings(
    environ: Mapping[str, str] | None = None, env_file: Path | None = None
) -> Settings:
    env_file = env_file or ENV_FILE
    names = list(environ if environ is not None else os.environ)
    if env_file.is_file():
        names += [str(name) for name in dotenv_values(env_file)]
    unknown = unknown_setting_names(names)
    if unknown:
        raise ConfigError(f"unknown settings: {', '.join(unknown)} (see .env.example)")
    try:
        return Settings()
    except ValidationError as error:
        raise ConfigError(f"invalid settings: {_short(error)}") from error


def _short(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in issue['loc'])}: {issue['msg']}"
        for issue in error.errors()[:5]
    )


def load_profile(path: Path) -> Profile:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ConfigError(f"{path}: {error}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    try:
        profile = Profile.model_validate(data)
    except ValidationError as error:
        raise ConfigError(f"{path}: {_short(error)}") from error
    if profile.name != path.stem:
        raise ConfigError(f"{path}: name {profile.name!r} must match the file name")
    return profile


def load_profiles(directory: Path) -> dict[str, Profile]:
    paths = sorted(directory.glob("*.yaml"))
    if not paths:
        raise ConfigError(f"{directory}: no profiles (*.yaml)")
    return {profile.name: profile for profile in map(load_profile, paths)}


def read_environment(env_file: Path | None = None) -> dict[str, str]:
    """The .env file's values overlaid by the process environment, which wins."""
    env_file = env_file or ENV_FILE
    values: dict[str, str] = {}
    if env_file.is_file():
        values.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
    values.update(os.environ)
    return values


# --- local setup ----------------------------------------------------------------------------

GENERATED_SECRETS = ("LEAD_RADAR_API_TOKEN", "N8N_ENCRYPTION_KEY")


def make_env(target: Path, example: Path) -> list[str]:
    """Create `target` from `example` if needed and fill the empty generated secrets in it.

    Returns the names filled. Values already set are left as they are, so it is safe to rerun.
    """
    if not target.exists():
        if not example.is_file():
            raise ConfigError(f"{example} is missing")
        target.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    filled: list[str] = []
    lines = target.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        name, sep, value = line.partition("=")
        if sep and name.strip() in GENERATED_SECRETS and not value.strip():
            lines[index] = f"{name.strip()}={secrets.token_urlsafe(32)}"
            filled.append(name.strip())
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    target.chmod(0o600)
    return filled
