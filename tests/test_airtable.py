from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from lead_radar.airtable import LEAD_FIELDS, WRITTEN_BY_WORKFLOW, AirtableError, setup_table

BASE = "appABCDEFGHIJKLMN"


class FakeAirtable:
    def __init__(self, tables: list[dict[str, Any]], status: int = 200) -> None:
        self.tables = tables
        self.status = status
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"type": "X"}})
        if request.method == "GET":
            return httpx.Response(200, json={"tables": self.tables})
        return httpx.Response(200, json={"id": "tblNEW", **(body or {})})


async def run(fake: FakeAirtable, base: str = BASE) -> object:
    async with httpx.AsyncClient(
        base_url="https://api.airtable.test", transport=httpx.MockTransport(fake)
    ) as http:
        return await setup_table(http, base_id=base, table="Leads")


async def test_a_missing_table_is_created_with_every_field() -> None:
    fake = FakeAirtable(tables=[{"id": "tbl1", "name": "Other", "fields": []}])
    report = await run(fake)
    method, path, body = fake.calls[-1]
    assert (method, path) == ("POST", f"/v0/meta/bases/{BASE}/tables")
    assert [f["name"] for f in body["fields"]] == [f["name"] for f in LEAD_FIELDS]
    assert body["fields"][0]["name"] == "Lead key"  # the primary field, merged on by the upsert
    assert report.created_table is True  # type: ignore[attr-defined]


async def test_an_existing_table_gets_only_the_missing_fields_and_type_problems_are_reported() -> (
    None
):
    fields = [
        {"id": "f1", "name": "Lead key", "type": "singleLineText"},
        {"id": "f2", "name": "Score", "type": "singleLineText"},
    ]
    fake = FakeAirtable(tables=[{"id": "tbl1", "name": "Leads", "fields": fields}])
    report = await run(fake)
    added = [body["name"] for method, path, body in fake.calls if method == "POST"]
    assert "Lead key" not in added
    assert "Score" not in added
    assert "Company" in added
    assert all(
        path == f"/v0/meta/bases/{BASE}/tables/tbl1/fields"
        for method, path, _ in fake.calls
        if method == "POST"
    )
    assert report.wrong_types == ["Score is singleLineText, the workflow needs number"]  # type: ignore[attr-defined]
    assert not any(method in {"DELETE", "PATCH"} for method, _, _ in fake.calls)


@pytest.mark.parametrize(("status", "problem"), [(403, "schema.bases:write"), (500, "HTTP 500")])
async def test_refusals_say_what_to_fix(status: int, problem: str) -> None:
    with pytest.raises(AirtableError, match=problem):
        await run(FakeAirtable(tables=[], status=status))


async def test_a_base_id_is_checked_before_calling() -> None:
    fake = FakeAirtable(tables=[])
    with pytest.raises(AirtableError, match="not an Airtable base id"):
        await run(fake, base="base123")
    assert fake.calls == []


def test_the_stage_field_belongs_to_people() -> None:
    assert "Stage" not in WRITTEN_BY_WORKFLOW
    assert "Lead key" in WRITTEN_BY_WORKFLOW


async def test_a_stage_without_the_choices_learning_reads_is_reported() -> None:
    stage = {
        "id": "f3",
        "name": "Stage",
        "type": "singleSelect",
        "options": {"choices": [{"id": "s1", "name": "New"}, {"id": "s2", "name": "Meeting"}]},
    }
    priority = {"id": "f4", "name": "Priority", "type": "singleSelect", "options": {}}
    fake = FakeAirtable(tables=[{"id": "tbl1", "name": "Leads", "fields": [stage, priority]}])
    report = await run(fake)
    assert report.missing_choices == [  # type: ignore[attr-defined]
        "Priority: A",
        "Priority: B",
        "Priority: C",
        "Stage: Contacted",
        "Stage: Not interested",
        "Stage: Not a fit",
    ]
    assert not any(path.endswith("/fields/f3") for _, path, _ in fake.calls)


def test_the_outcomes_learning_reads_are_choices_of_stage() -> None:
    [stage] = [spec for spec in LEAD_FIELDS if spec["name"] == "Stage"]
    names = [choice["name"] for choice in stage["options"]["choices"]]  # type: ignore[index]
    assert {"Meeting", "Not a fit"} <= set(names)
