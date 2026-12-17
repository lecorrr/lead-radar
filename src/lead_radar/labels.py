"""The label sheet: a CSV file with one row per firm whose website a run read, and a column where a
person says whether the firm is a lead. Pure: it writes and reads bytes, and works out what an
import changes; the store keeps the labels.

The sheet is blind. It shows what a person needs to judge a firm (its name, website, category and
city) and not what the service decided, so the decision cannot sway the label. The decisions are
compared with the labels after the import (agreement.py).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from lead_radar.contracts import Label, LeadResult

SHEET_COLUMNS = ("name", "website", "category", "city", "label", "note", "key", "profile", "run")
REQUIRED_COLUMNS = ("label", "key", "profile", "run")
LEAD_WORDS = ("lead", "yes", "y", "1", "так")
NOT_LEAD_WORDS = ("no", "not a lead", "n", "0", "ні")
UNSURE_WORDS = ("unsure", "?")
DELIMITERS = (",", ";", "\t")  # a spreadsheet in a Ukrainian locale saves CSV with ";"
MAX_PROBLEMS_SHOWN = 10
# A spreadsheet runs a cell that starts with one of these as a formula. Names and addresses come
# from the map and from websites, which anyone can edit.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")

Verdict = Literal["lead", "not_lead", "unsure"]


class SheetError(ValueError):
    """The sheet cannot be imported; the message names the rows and what is wrong with them."""


@dataclass(frozen=True, slots=True)
class SheetRow:
    """One firm on the sheet, with the person's label if the firm has one already."""

    name: str
    website: str
    category: str
    city: str
    label: str
    note: str
    key: str
    profile: str
    run_id: str


@dataclass(frozen=True, slots=True)
class SheetEntry:
    """A labelled row of an imported sheet. `row` is the spreadsheet's row number; the header
    is row 1."""

    row: int
    profile: str
    key: str
    run_id: str
    verdict: Verdict
    note: str


@dataclass(frozen=True, slots=True)
class Sheet:
    entries: tuple[SheetEntry, ...]
    rows: int  # every firm row, labelled or not
    notes_without_label: tuple[int, ...]  # row numbers: a note was written and the label left out

    def row_of(self, profile: str, key: str) -> int | None:
        return next(
            (entry.row for entry in self.entries if (entry.profile, entry.key) == (profile, key)),
            None,
        )


@dataclass(frozen=True, slots=True)
class LabelChanges:
    """What an import changes: labels to save, (profile, key) pairs to clear, and counts. A label
    moved keeps its verdict and note and now points at the run of the imported sheet."""

    saved: tuple[Label, ...]
    cleared: tuple[tuple[str, str], ...]
    added: int
    changed: int
    moved: int
    unchanged: int


def sheet_row(profile: str, run_id: str, result: LeadResult, label: Label | None) -> SheetRow:
    return SheetRow(
        name=result.name,
        website=result.website or "",
        category=result.category_label or result.category,
        city=result.city or "",
        label="" if label is None else ("lead" if label.is_lead else "no"),
        note="" if label is None else label.note,
        key=result.key,
        profile=profile,
        run_id=run_id,
    )


def write_sheet(rows: Sequence[SheetRow]) -> bytes:
    """The sheet as CSV: UTF-8 with a byte-order mark, which Excel needs to show Cyrillic."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(SHEET_COLUMNS)
    for row in sorted(rows, key=lambda row: (row.name.casefold(), row.key)):
        writer.writerow(
            (
                *(_as_text(cell) for cell in (row.name, row.website, row.category, row.city)),
                row.label,
                row.note,
                row.key,
                row.profile,
                row.run_id,
            )
        )
    return buffer.getvalue().encode("utf-8-sig")


def _as_text(cell: str) -> str:
    """A cell a spreadsheet shows as text instead of running it. Only the columns that are never
    read back are changed this way."""
    return f"'{cell}" if cell.startswith(_FORMULA_STARTS) else cell


def read_sheet(data: bytes) -> Sheet:
    """The labelled rows of a sheet. Every problem is collected, and any problem fails the whole
    sheet, so a half-read sheet is never imported."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise SheetError(
            "the file is not UTF-8 text: save the sheet as CSV with the UTF-8 character set"
        ) from error
    delimiter, columns = _header(text)
    records = _records(text, delimiter)[1:]
    entries: list[SheetEntry] = []
    problems: list[str] = []
    notes_without_label: list[int] = []
    seen: dict[tuple[str, str], int] = {}
    rows = 0
    for number, record in enumerate(records, start=2):
        values = {
            name: record[index].strip() for index, name in columns.items() if index < len(record)
        }
        if not any(values.values()):
            continue  # an empty line, often at the end
        rows += 1
        if not values.get("label"):
            if values.get("note"):
                notes_without_label.append(number)
            continue
        entry = _entry(number, values, problems)
        if entry is None:
            continue
        earlier = seen.setdefault((entry.profile, entry.key), number)
        if earlier != number:
            problems.append(f"rows {earlier} and {number} are the same firm ({entry.key})")
            continue
        entries.append(entry)
    if problems:
        raise SheetError(_problem_list(problems))
    return Sheet(tuple(entries), rows, tuple(notes_without_label))


def _header(text: str) -> tuple[str, dict[int, str]]:
    """The delimiter and the column of each known name, found from the first row."""
    if not text.strip():
        raise SheetError("the file is empty")
    for delimiter in DELIMITERS:
        first = (_records(text.split("\n", 1)[0], delimiter) or [[]])[0]
        names = [cell.strip().casefold() for cell in first]
        if set(REQUIRED_COLUMNS) <= set(names):
            return delimiter, {
                index: name for index, name in enumerate(names) if name in SHEET_COLUMNS
            }
    raise SheetError(
        f"the first row must be the sheet's header, with the columns "
        f"{', '.join(REQUIRED_COLUMNS)}; make the sheet with `lead-radar labels export`"
    )


def _records(text: str, delimiter: str) -> list[list[str]]:
    """The rows of CSV text; strict, so a broken quote fails instead of being guessed at."""
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))
    except csv.Error as error:
        raise SheetError(f"the file is not a readable CSV sheet: {error}") from error


def _entry(number: int, values: dict[str, str], problems: list[str]) -> SheetEntry | None:
    missing = [name for name in ("key", "profile", "run") if not values.get(name)]
    if missing:
        problems.append(f"row {number}: {', '.join(missing)} is empty; it comes from the export")
        return None
    verdict = parse_verdict(values["label"])
    if verdict is None:
        problems.append(
            f"row {number}: label {values['label']!r} is not one of "
            f"{', '.join(LEAD_WORDS)} (a lead); {', '.join(NOT_LEAD_WORDS)} (not a lead); "
            f"{', '.join(UNSURE_WORDS)} (clears a label)"
        )
        return None
    return SheetEntry(
        row=number,
        profile=values["profile"],
        key=values["key"],
        run_id=values["run"],
        verdict=verdict,
        note=values.get("note", ""),
    )


def parse_verdict(text: str) -> Verdict | None:
    word = " ".join(text.casefold().split())
    if word in LEAD_WORDS:
        return "lead"
    if word in NOT_LEAD_WORDS:
        return "not_lead"
    if word in UNSURE_WORDS:
        return "unsure"
    return None


def _problem_list(problems: list[str]) -> str:
    shown = problems[:MAX_PROBLEMS_SHOWN]
    more = len(problems) - len(shown)
    tail = [f"and {more} more"] if more else []
    return "nothing was imported:\n  " + "\n  ".join([*shown, *tail])


def label_changes(sheet: Sheet, existing: Sequence[Label], *, now: datetime) -> LabelChanges:
    """What importing the sheet changes. Every label on it then points at the sheet's run, whose
    pages the eval reads; a label kept as it was keeps the time it was given."""
    current = {(label.profile, label.key): label for label in existing}
    saved: list[Label] = []
    cleared: list[tuple[str, str]] = []
    added = changed = moved = unchanged = 0
    for entry in sheet.entries:
        before = current.get((entry.profile, entry.key))
        if entry.verdict == "unsure":
            if before is not None:
                cleared.append((entry.profile, entry.key))
            continue
        is_lead = entry.verdict == "lead"
        kept = before is not None and (before.is_lead, before.note) == (is_lead, entry.note)
        if kept and before is not None and before.run_id == entry.run_id:
            unchanged += 1
            continue
        given = before.labelled_at if kept and before is not None else now
        saved.append(Label(entry.profile, entry.key, entry.run_id, is_lead, entry.note, given))
        if before is None:
            added += 1
        elif kept:
            moved += 1
        else:
            changed += 1
    return LabelChanges(tuple(saved), tuple(cleared), added, changed, moved, unchanged)


def format_import(sheet: Sheet, changes: LabelChanges, labels: Sequence[Label]) -> str:
    """What an import did, and the labels there are now per profile."""
    labelled = changes.added + changes.changed + changes.moved + changes.unchanged
    lines = [
        f"{sheet.rows} firms read: {changes.added} labels added, {changes.changed} changed, "
        f"{len(changes.cleared)} cleared, {changes.moved} moved to this sheet's run, "
        f"{changes.unchanged} the same; {sheet.rows - labelled - len(changes.cleared)} "
        f"without a label"
    ]
    if sheet.notes_without_label:
        rows = ", ".join(str(row) for row in sheet.notes_without_label)
        lines.append(f"rows with a note and no label, left out: {rows}")
    for profile in sorted({label.profile for label in labels}):
        mine = [label for label in labels if label.profile == profile]
        leads = sum(1 for label in mine if label.is_lead)
        lines.append(f"labels of {profile}: {len(mine)} ({leads} leads, {len(mine) - leads} not)")
    return "\n".join(lines)
