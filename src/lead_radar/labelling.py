"""The work behind `lead-radar labels`: a run's label sheet from the store, a labelled sheet into
the store, the stored decisions against the labels, and the labelled-firm eval. The CLI parses
the arguments and prints; the sheet itself is labels.py, the scoring agreement.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from lead_radar.agreement import Agreement, Decided, format_agreement
from lead_radar.config import ModelKind, Settings
from lead_radar.contracts import Profile
from lead_radar.evaluation import format_label_eval, run_label_eval, save_label_eval
from lead_radar.labels import (
    SheetError,
    format_import,
    label_changes,
    read_sheet,
    sheet_row,
    write_sheet,
)
from lead_radar.store import SNAPSHOT_RUNS_KEPT, SqliteStore, UnknownCheckError

NO_LABELS = "no labels yet: export a sheet, label it and import it (README, Labelling real firms)"


class LabelsError(Exception):
    """There is nothing to label or nothing labelled yet; the message says what to do."""


@dataclass(frozen=True, slots=True)
class ExportedSheet:
    data: bytes
    guide: str  # how to fill it in, for the person; it goes beside the sheet, not into it


def export_sheet(
    store: SqliteStore, run_id: str | None, profiles: Mapping[str, Profile]
) -> ExportedSheet:
    """The firms of a run (the latest by default) whose website was read, with their labels."""
    run_id = run_id or next(iter(store.latest_runs(1)), None)
    if run_id is None:
        raise LabelsError("no run has stored a decision yet: run the Lead radar workflow first")
    checks = store.checks_of(run_id)
    if not checks:
        raise LabelsError(f"run {run_id} stored no decision; is the run id right?")
    labels = {(label.profile, label.key): label for label in store.labels()}
    rows = [
        sheet_row(
            check.profile, run_id, check.result, labels.get((check.profile, check.result.key))
        )
        for check in checks
        if check.result.signals is not None  # the website was read
    ]
    if not rows:
        raise LabelsError(f"run {run_id} read no website, so it has no firm to label")
    labelled = sum(1 for row in rows if row.label)
    guide = [
        f"{len(rows)} firms of run {run_id}, {labelled} labelled already. The sheet does not show "
        "the decisions, so they cannot sway yours.",
        "In the label column write lead or no; unsure clears a label, an empty cell changes "
        "nothing.",
        *(
            f"A lead for {profiles[name].label}: {profiles[name].ideal_customer}"
            for name in sorted({row.profile for row in rows})
            if name in profiles
        ),
        "Save the sheet as CSV in UTF-8 and import it: lead-radar labels import",
    ]
    return ExportedSheet(write_sheet(rows), "\n".join(guide))


def import_sheet(store: SqliteStore, data: bytes, *, now: datetime) -> str:
    """Store a sheet's labels, all or none; what changed, as text."""
    sheet = read_sheet(data)
    changes = label_changes(sheet, store.labels(), now=now)
    try:
        store.save_labels(changes.saved, cleared=changes.cleared)
    except UnknownCheckError as error:
        row = sheet.row_of(error.label.profile, error.label.key)
        raise SheetError(
            f"nothing was imported: row {row}: {error}; the key, profile and run columns must "
            "stay as they were exported"
        ) from error
    return format_import(sheet, changes, store.labels())


def report_labels(store: SqliteStore, run_id: str | None) -> str:
    """Per profile, the stored decisions against the labels: of each label's own run, or of
    `run_id`."""
    pairs = store.labelled_checks(run_id)
    if not pairs:
        raise LabelsError(NO_LABELS)
    whose = f"run {run_id}" if run_id else "the run each label came from"
    return "\n\n".join(
        format_agreement(
            Agreement(
                tuple(Decided(label, found) for label, found in pairs if label.profile == name)
            ),
            f"{name}: the decisions of {whose}, against your labels",
        )
        for name in sorted({label.profile for label, _ in pairs})
    )


async def eval_labels(
    settings: Settings, store: SqliteStore, *, model_kind: ModelKind, trials: int
) -> str:
    """Ask the model again about the labelled firms on their saved pages; the report as text,
    with where its JSON was saved."""
    labelled = store.labelled_snapshots()
    if not labelled:
        raise LabelsError(NO_LABELS)
    if all(snapshot is None for _, snapshot in labelled):
        raise LabelsError(
            f"none of the {len(labelled)} labelled firms has saved pages: runs before 0.5.0 "
            f"saved none, and only the last {SNAPSHOT_RUNS_KEPT} runs keep theirs. Run "
            "`lead-radar recheck`, run the workflow, then export that run's sheet and import it: "
            "your labels move to that run's pages"
        )
    report = await run_label_eval(settings, labelled, model_kind=model_kind, trials=trials)
    saved = save_label_eval(report, settings.db_path.parent / "evals")
    return f"{format_label_eval(report)}\nreport: {saved}"
