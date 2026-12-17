"""Keeps the n8n workflow files and the Python side in step: credential ids, Airtable fields,
Config fields that setup fills."""

from __future__ import annotations

import json
import re

import pytest

from lead_radar.airtable import LEAD_FIELDS, WRITTEN_BY_WORKFLOW
from lead_radar.config import ConfigError
from lead_radar.lessons import LEAD_STAGES, NOT_LEAD_STAGES
from lead_radar.n8n import (
    CONFIG_FROM_ENV,
    CREDENTIALS,
    NO_TELEGRAM_TOKEN,
    WORKFLOW_DIR,
    build_credentials,
    config_values,
    render_workflows,
)


def workflows() -> dict[str, dict]:  # type: ignore[type-arg]
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in WORKFLOW_DIR.glob("*.json")
    }


def test_workflows_use_only_the_credentials_setup_creates() -> None:
    known = {(cred_id, name, kind) for cred_id, name, kind in CREDENTIALS.values()}
    used = {
        (ref["id"], ref["name"], kind)
        for workflow in workflows().values()
        for node in workflow["nodes"]
        for kind, ref in node.get("credentials", {}).items()
    }
    assert used == known


def test_the_airtable_records_have_exactly_the_fields_setup_creates() -> None:
    node = next(
        n for n in workflows()["lead-radar"]["nodes"] if n["name"] == "Leads to Airtable records"
    )
    block = node["parameters"]["jsCode"].split("const fields = {", 1)[1].split("};", 1)[0]
    assert set(re.findall(r"^\s*'([^']+)':", block, flags=re.MULTILINE)) == WRITTEN_BY_WORKFLOW


def test_every_field_setup_fills_is_in_a_config_node() -> None:
    rendered = render_workflows(WORKFLOW_DIR, {field: "x" for field in CONFIG_FROM_ENV})
    assert set(rendered) == {"lead-radar.json", "lead-radar-notify.json", "lead-radar-errors.json"}


def test_render_types_numbers_and_refuses_unknown_fields() -> None:
    rendered = render_workflows(WORKFLOW_DIR, {"max_firms": "15", "telegram_chat_id": "-100"})
    main = next(n for n in rendered["lead-radar.json"]["nodes"] if n["name"] == "Config")  # type: ignore[union-attr, index]
    assert {a["name"]: a["value"] for a in main["parameters"]["assignments"]["assignments"]}[
        "max_firms"
    ] == 15
    with pytest.raises(ConfigError, match="whole number"):
        render_workflows(WORKFLOW_DIR, {"max_firms": "many"})
    with pytest.raises(ConfigError, match="no Config node has the field"):
        render_workflows(WORKFLOW_DIR, {"maxfirms": "15"})


def test_credentials_come_from_the_environment() -> None:
    environ = {"LEAD_RADAR_API_TOKEN": "t" * 40, "AIRTABLE_TOKEN": "patX"}
    by_type = {c["type"]: c["data"] for c in build_credentials(environ)}
    assert by_type["httpHeaderAuth"] == {"name": "Authorization", "value": "Bearer " + "t" * 40}
    assert by_type["telegramApi"] == {
        "accessToken": NO_TELEGRAM_TOKEN,
        "baseUrl": "https://api.telegram.org",
    }
    with pytest.raises(ConfigError, match="AIRTABLE_TOKEN"):
        build_credentials({"LEAD_RADAR_API_TOKEN": "t"})
    assert config_values(
        {"AIRTABLE_BASE_ID": " appX ", "TELEGRAM_CHAT_ID": ""}, {"max_firms": "5"}
    ) == {
        "airtable_base_id": "appX",
        "max_firms": "5",
    }


def test_the_workflow_reads_the_stages_that_learning_knows_and_airtable_offers() -> None:
    [outcomes] = [
        node
        for node in workflows()["lead-radar"]["nodes"]
        if node["name"] == "Outcomes from Airtable"
    ]
    asked = set(re.findall(r"\{Stage\}='([^']+)'", outcomes["parameters"]["url"]))
    assert asked == LEAD_STAGES | NOT_LEAD_STAGES
    [stage] = [spec for spec in LEAD_FIELDS if spec["name"] == "Stage"]
    offered = {choice["name"] for choice in stage["options"]["choices"]}  # type: ignore[index]
    assert asked <= offered
