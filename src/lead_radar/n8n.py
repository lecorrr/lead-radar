"""Files that set n8n up for this project: the credentials the workflows use, built from the
environment, and the workflow files with their Config nodes filled in.

The workflows in n8n/workflows are the source; setup writes filled copies to a folder that n8n
imports and that is then deleted, because the credentials file holds secrets.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from lead_radar.config import PROJECT_ROOT, ConfigError

WORKFLOW_DIR: Final = PROJECT_ROOT / "n8n" / "workflows"

# id, name and type of each credential; the workflow files refer to these ids.
CREDENTIALS: Final = {
    "api": ("LeadRadarApi0001", "Lead radar API", "httpHeaderAuth"),
    "airtable": ("LeadRadarAirt001", "Airtable (lead radar)", "airtableTokenApi"),
    "telegram": ("LeadRadarTgBot01", "Telegram (lead radar)", "telegramApi"),
}

# Config-node fields filled from the environment. Everything else keeps the value in the file
# and can be changed in n8n's editor.
CONFIG_FROM_ENV: Final = {
    "airtable_base_id": "AIRTABLE_BASE_ID",
    "airtable_table": "AIRTABLE_TABLE",
    "telegram_chat_id": "TELEGRAM_CHAT_ID",
}
# Stands in for a Telegram bot that was not set up; the notify workflow then sends nothing.
NO_TELEGRAM_TOKEN: Final = "not-configured"  # noqa: S105  # a placeholder, not a secret


def build_credentials(environ: Mapping[str, str]) -> list[dict[str, object]]:
    token = environ.get("LEAD_RADAR_API_TOKEN", "").strip()
    airtable = environ.get("AIRTABLE_TOKEN", "").strip()
    if not token:
        raise ConfigError("LEAD_RADAR_API_TOKEN is not set (run `lead-radar make-env`)")
    if not airtable:
        raise ConfigError("AIRTABLE_TOKEN is not set (see .env.example)")
    data: dict[str, dict[str, str]] = {
        "api": {"name": "Authorization", "value": f"Bearer {token}"},
        "airtable": {"accessToken": airtable},
        "telegram": {
            "accessToken": environ.get("TELEGRAM_BOT_TOKEN", "").strip() or NO_TELEGRAM_TOKEN,
            "baseUrl": environ.get("TELEGRAM_API_URL", "").strip() or "https://api.telegram.org",
        },
    }
    return [
        {"id": cred_id, "name": name, "type": cred_type, "data": data[key]}
        for key, (cred_id, name, cred_type) in CREDENTIALS.items()
    ]


def config_values(environ: Mapping[str, str], overrides: Mapping[str, str]) -> dict[str, str]:
    values = {
        field: environ[name].strip()
        for field, name in CONFIG_FROM_ENV.items()
        if environ.get(name, "").strip()
    }
    values.update(overrides)
    return values


def render_workflows(source_dir: Path, values: Mapping[str, str]) -> dict[str, dict[str, object]]:
    """Every workflow in `source_dir` with its Config-node fields set from `values`.

    A value for a field that no Config node has is an error, so a typo does not go unnoticed.
    """
    rendered: dict[str, dict[str, object]] = {}
    used: set[str] = set()
    for path in sorted(source_dir.glob("*.json")):
        workflow = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(workflow, dict):
            raise ConfigError(f"{path}: not a workflow object")
        used |= _fill_config_nodes(workflow, values)
        rendered[path.name] = workflow
    unknown = sorted(set(values) - used)
    if unknown:
        raise ConfigError(f"no Config node has the field(s): {', '.join(unknown)}")
    return rendered


def _fill_config_nodes(workflow: dict[str, object], values: Mapping[str, str]) -> set[str]:
    used: set[str] = set()
    nodes = workflow.get("nodes")
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict) or node.get("name") != "Config":
            continue
        assignments = node.get("parameters", {}).get("assignments", {}).get("assignments", [])
        for assignment in assignments:
            name = assignment.get("name")
            if name in values:
                assignment["value"] = _typed(values[name], assignment.get("type"), name)
                used.add(name)
    return used


def _typed(value: str, kind: object, name: str) -> object:
    if kind != "number":
        return value
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {value!r}") from None


def write_setup_files(
    output_dir: Path, environ: Mapping[str, str], overrides: Mapping[str, str]
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    output_dir.chmod(0o700)
    credentials = output_dir / "credentials.json"
    credentials.write_text(json.dumps(build_credentials(environ), indent=2), encoding="utf-8")
    credentials.chmod(0o600)
    workflows_dir = output_dir / "workflows"
    workflows_dir.mkdir(exist_ok=True)
    written = [credentials]
    for name, workflow in render_workflows(WORKFLOW_DIR, config_values(environ, overrides)).items():
        target = workflows_dir / name
        target.write_text(
            json.dumps(copy.deepcopy(workflow), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        written.append(target)
    return written
