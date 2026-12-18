"""Creates the Airtable table that the n8n workflow writes leads into, or adds the fields it lacks.

It never deletes or changes a field: a field with the wrong type is reported for a person to fix.
The workflow upserts on "Lead key", the primary field. "Stage" belongs to people: the workflow
never writes it, so a lead found again keeps the stage someone gave it. After a run the workflow
reads it back: "Meeting" and "Not a fit" tell lead-radar's learning step what a lead turned out
to be.

Airtable's API cannot add a choice to an existing select field, so a missing choice is reported
for a person to add in the field's settings (typed into a cell, it would also become that
lead's stage).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Final

import httpx

AIRTABLE_API: Final = "https://api.airtable.com"
_BASE_ID = re.compile(r"^app[A-Za-z0-9]{14}$")

LEAD_FIELDS: Final[tuple[dict[str, object], ...]] = (
    {"name": "Lead key", "type": "singleLineText"},
    {"name": "Company", "type": "singleLineText"},
    {
        "name": "Priority",
        "type": "singleSelect",
        "options": {"choices": [{"name": "A"}, {"name": "B"}, {"name": "C"}]},
    },
    {"name": "Score", "type": "number", "options": {"precision": 0}},
    {"name": "Pitch", "type": "singleLineText"},
    {"name": "Why", "type": "multilineText"},
    {"name": "Quote link", "type": "url"},
    {"name": "Opener", "type": "multilineText"},
    {"name": "Notes", "type": "multilineText"},
    {"name": "Website", "type": "url"},
    {"name": "Email", "type": "email"},
    {"name": "Phone", "type": "phoneNumber"},
    {"name": "City", "type": "singleLineText"},
    {"name": "Category", "type": "singleLineText"},
    {"name": "Source", "type": "url"},
    {"name": "Checked", "type": "date", "options": {"dateFormat": {"name": "iso"}}},
    {
        "name": "Stage",
        "type": "singleSelect",
        "options": {
            "choices": [
                {"name": "New"},
                {"name": "Contacted"},
                {"name": "Meeting"},
                {"name": "Not interested"},
                {"name": "Not a fit"},
            ]
        },
    },
)
WRITTEN_BY_WORKFLOW: Final = frozenset(str(spec["name"]) for spec in LEAD_FIELDS) - {"Stage"}


class AirtableError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SetupReport:
    created_table: bool
    added_fields: list[str] = field(default_factory=list)
    wrong_types: list[str] = field(default_factory=list)
    missing_choices: list[str] = field(default_factory=list)


def airtable_client(token: str, base_url: str = AIRTABLE_API) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(20.0),
    )


async def setup_table(http: httpx.AsyncClient, *, base_id: str, table: str) -> SetupReport:
    if not _BASE_ID.fullmatch(base_id):
        raise AirtableError(
            f"{base_id!r} is not an Airtable base id (app followed by 14 characters)"
        )
    if not table.strip() or len(table) > 100:
        raise AirtableError("the table name must be 1 to 100 characters")
    listing = await _call(http, "GET", f"/v0/meta/bases/{base_id}/tables")
    tables = listing.get("tables")
    if not isinstance(tables, list):
        raise AirtableError("Airtable's table list has no 'tables'")
    existing = next((t for t in tables if isinstance(t, dict) and t.get("name") == table), None)
    if existing is None:
        payload = {"name": table, "description": "Leads found by lead-radar", "fields": LEAD_FIELDS}
        await _call(http, "POST", f"/v0/meta/bases/{base_id}/tables", payload)
        return SetupReport(created_table=True, added_fields=[str(f["name"]) for f in LEAD_FIELDS])
    have = {
        str(spec.get("name")): spec for spec in existing.get("fields", []) if isinstance(spec, dict)
    }
    report = SetupReport(created_table=False)
    for spec in LEAD_FIELDS:
        name, kind = str(spec["name"]), str(spec["type"])
        found = have.get(name)
        if found is None:
            await _call(
                http, "POST", f"/v0/meta/bases/{base_id}/tables/{existing['id']}/fields", spec
            )
            report.added_fields.append(name)
        elif str(found.get("type")) != kind:
            report.wrong_types.append(f"{name} is {found.get('type')}, the workflow needs {kind}")
        else:
            report.missing_choices.extend(
                f"{name}: {choice}" for choice in _missing_choices(spec, found)
            )
    return report


def _choice_names(spec: dict[str, object]) -> list[str]:
    options = spec.get("options")
    choices = options.get("choices") if isinstance(options, dict) else None
    if not isinstance(choices, list):
        return []
    return [
        str(choice["name"]) for choice in choices if isinstance(choice, dict) and "name" in choice
    ]


def _missing_choices(wanted: dict[str, object], found: dict[str, object]) -> list[str]:
    """The choices of a select field that the table's field lacks."""
    have = set(_choice_names(found))
    return [name for name in _choice_names(wanted) if name not in have]


async def _call(
    http: httpx.AsyncClient, method: str, path: str, payload: object = None
) -> dict[str, object]:
    try:
        response = await http.request(method, path, json=payload)
    except httpx.HTTPError as error:
        raise AirtableError(f"Airtable did not answer: {type(error).__name__}") from error
    if response.status_code in {401, 403}:
        raise AirtableError(
            f"Airtable refused the token (HTTP {response.status_code}): it needs the scopes "
            "schema.bases:read and schema.bases:write and access to this base"
        )
    if response.status_code >= 400:
        raise AirtableError(f"Airtable answered HTTP {response.status_code}: {response.text[:300]}")
    try:
        data = response.json()
    except ValueError as error:
        raise AirtableError("Airtable's answer is not JSON") from error
    if not isinstance(data, dict):
        raise AirtableError("Airtable's answer is not a JSON object")
    return data
