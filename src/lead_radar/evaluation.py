"""The evals. Both run firms through the real service (its checks, its decision) with the model
chosen, and report with 95% intervals.

The cases eval: scripted firms with saved websites, read by the real website reader, and the
outcome a person expects. Each case says where it came from; the report counts per origin and
per set, and the test set is for checking a change, not for tuning the prompt.

The labelled-firm eval: real firms a person labelled, each given the pages a run read from its
website, so a new model or prompt is judged on exactly what the old decision was made from.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NamedTuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lead_radar.agreement import Agreement, Decided, format_trials, wilson_interval
from lead_radar.config import PROJECT_ROOT, ConfigError, ModelKind, Settings
from lead_radar.contracts import (
    Candidate,
    Label,
    LeadResult,
    QualifyRequest,
    QualifyResponse,
    Site,
    SiteError,
    Snapshot,
    Status,
)
from lead_radar.signals import site_key
from lead_radar.store import SqliteStore
from lead_radar.wiring import open_qualifier

CASES_FILE = PROJECT_ROOT / "evals" / "cases.yaml"
SITES_DIR = PROJECT_ROOT / "evals" / "sites"
REPORTS_DIR = PROJECT_ROOT / "data" / "evals"
BATCH = 25

EvalSet = Literal["dev", "test"]


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Status
    pitch: str | None = None  # checked only for an expected qualified firm


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    set: EvalSet
    origin: Literal["synthetic", "real"]
    note: str
    profile: str = "automation-agency"
    candidate: Candidate
    expect: Expectation


class CaseOutcome(BaseModel):
    case_id: str
    set: EvalSet
    origin: str
    trial: int
    passed: bool
    expected: str
    got: str
    reason: str


class Tally(BaseModel):
    passed: int = 0
    total: int = 0


class EvalReport(BaseModel):
    model: str
    created_at: datetime
    trials: int
    passed: int
    total: int
    interval: tuple[float, float]
    by_set: dict[str, Tally]
    by_origin: dict[str, Tally]
    input_tokens: int
    output_tokens: int
    cost_usd: float
    outcomes: list[CaseOutcome]


def load_cases(path: Path = CASES_FILE) -> list[EvalCase]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ConfigError(f"{path}: {error}") from error
    if not isinstance(raw, list):
        raise ConfigError(f"{path}: expected a list of cases")
    try:
        cases = [EvalCase.model_validate(item) for item in raw]
    except ValidationError as error:
        raise ConfigError(
            f"{path}: {error.errors()[0]['loc']}: {error.errors()[0]['msg']}"
        ) from error
    ids = [case.id for case in cases]
    if len(set(ids)) != len(ids):
        raise ConfigError(f"{path}: case ids must be unique")
    return cases


def judge(case: EvalCase, result: LeadResult) -> tuple[bool, str]:
    """Pass when the status matches and, for an expected lead, the pitch too if one is given."""
    got = result.status if result.pitch is None else f"{result.status} ({result.pitch})"
    if result.status != case.expect.status:
        return False, got
    if case.expect.status == "qualified" and case.expect.pitch not in {None, result.pitch}:
        return False, got
    return True, got


async def run_eval(
    settings: Settings, cases: Sequence[EvalCase], *, model_kind: ModelKind, trials: int
) -> EvalReport:
    if trials < 1:
        raise ValueError("trials must be at least 1")
    eval_settings = settings.model_copy(update={"web_fixtures": SITES_DIR})
    outcomes: list[CaseOutcome] = []
    spend = Spend(0, 0, 0.0)
    model_name = ""
    for trial in range(1, trials + 1):
        # A fresh database per trial, so no firm counts as "checked recently".
        store = SqliteStore.open(":memory:")
        try:
            async with open_qualifier(
                eval_settings, model_kind=model_kind, store=store
            ) as qualifier:
                model_name = qualifier.model_name
                outcomes += await _run_trial(qualifier.qualify, cases, trial)
            spend = spend.plus(store.run_cost(f"eval-trial-{trial}"))
        finally:
            store.close()
    return _report(model_name, trials, outcomes, spend)


async def _run_trial(
    qualify: Callable[[QualifyRequest], Awaitable[QualifyResponse]],
    cases: Sequence[EvalCase],
    trial: int,
) -> list[CaseOutcome]:
    by_profile: dict[str, list[EvalCase]] = defaultdict(list)
    for case in cases:
        by_profile[case.profile].append(case)
    outcomes: list[CaseOutcome] = []
    for profile, group in by_profile.items():
        candidates = [case.candidate for case in group]
        results = await _qualify_all(qualify, profile, candidates, f"eval-trial-{trial}")
        for case, result in zip(group, results, strict=True):
            passed, got = judge(case, result)
            outcomes.append(
                CaseOutcome(
                    case_id=case.id,
                    set=case.set,
                    origin=case.origin,
                    trial=trial,
                    passed=passed,
                    expected=_expected(case),
                    got=got,
                    reason=result.reason,
                )
            )
    return outcomes


async def _qualify_all(
    qualify: Callable[[QualifyRequest], Awaitable[QualifyResponse]],
    profile: str,
    candidates: Sequence[Candidate],
    run_id: str,
) -> list[LeadResult]:
    """One result per candidate, in order, asked for in batches of the API's size."""
    results: list[LeadResult] = []
    for start in range(0, len(candidates), BATCH):
        request = QualifyRequest(
            profile=profile, run_id=run_id, candidates=list(candidates[start : start + BATCH])
        )
        results += (await qualify(request)).results
    return results


class Spend(NamedTuple):
    input_tokens: int
    output_tokens: int
    cost_usd: float

    def plus(self, other: tuple[int, int, float]) -> Spend:
        return Spend(self[0] + other[0], self[1] + other[1], self[2] + other[2])


def _expected(case: EvalCase) -> str:
    if case.expect.pitch is None:
        return case.expect.status
    return f"{case.expect.status} ({case.expect.pitch})"


def _report(model: str, trials: int, outcomes: list[CaseOutcome], spend: Spend) -> EvalReport:
    by_set: dict[str, Tally] = defaultdict(Tally)
    by_origin: dict[str, Tally] = defaultdict(Tally)
    for outcome in outcomes:
        for tally in (by_set[outcome.set], by_origin[outcome.origin]):
            tally.total += 1
            tally.passed += outcome.passed
    passed = sum(outcome.passed for outcome in outcomes)
    return EvalReport(
        model=model,
        created_at=datetime.now(tz=UTC),
        trials=trials,
        passed=passed,
        total=len(outcomes),
        interval=wilson_interval(passed, len(outcomes)),
        by_set=dict(by_set),
        by_origin=dict(by_origin),
        input_tokens=spend.input_tokens,
        output_tokens=spend.output_tokens,
        cost_usd=round(spend.cost_usd, 6),
        outcomes=outcomes,
    )


def format_report(report: EvalReport) -> str:
    low, high = report.interval
    lines = [
        f"model {report.model}, {report.trials} trial(s)",
        f"passed {report.passed} of {report.total} (95% interval {low:.0%} to {high:.0%})",
    ]
    for label, tallies in (("set", report.by_set), ("origin", report.by_origin)):
        lines += [
            f"  {label} {name}: {t.passed} of {t.total}" for name, t in sorted(tallies.items())
        ]
    lines.append(
        f"tokens {report.input_tokens} in, {report.output_tokens} out; cost ${report.cost_usd:.4f}"
    )
    failures = [outcome for outcome in report.outcomes if not outcome.passed]
    lines.append(f"failures: {len(failures)}")
    lines += [
        f"  {o.case_id} (trial {o.trial}): expected {o.expected}, got {o.got}: {o.reason}"
        for o in failures
    ]
    return "\n".join(lines)


def save_report(report: EvalReport, directory: Path = REPORTS_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    safe_model = report.model.replace(":", "-").replace("/", "-")
    path = directory / f"{report.created_at:%Y%m%dT%H%M%SZ}-{safe_model}.json"
    path.write_text(
        json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return path


# --- the labelled-firm eval ---------------------------------------------------------------------


class SavedSites:
    """The websites as a run read them, served again in place of the internet."""

    def __init__(self, snapshots: Iterable[Snapshot]) -> None:
        self._sites = {snapshot.key: snapshot.site for snapshot in snapshots}

    async def read(self, url: str, *, languages: Sequence[str] = ()) -> Site:
        del languages  # the pages are in the language they were read in
        site = self._sites.get(site_key(url))
        if site is None:
            raise SiteError("unreachable", "no saved pages for this site")
        return site


@dataclass(frozen=True)
class LabelEval:
    """Each trial's decisions on the labelled firms, in the order of the labels."""

    model: str
    created_at: datetime
    trials: tuple[Agreement, ...]
    left_out: tuple[Label, ...]  # labelled firms whose pages are no longer kept
    spend: Spend


async def run_label_eval(
    settings: Settings,
    labelled: Sequence[tuple[Label, Snapshot | None]],
    *,
    model_kind: ModelKind,
    trials: int,
) -> LabelEval:
    """Ask the model again about the labelled firms, on their saved pages, through the service as
    it runs for n8n. Each trial starts from an empty database, so no firm counts as checked
    recently and no grade is kept from before."""
    if trials < 1:
        raise ValueError("trials must be at least 1")
    by_profile: dict[str, list[tuple[Label, Snapshot]]] = defaultdict(list)
    for label, snapshot in labelled:
        if snapshot is not None:
            by_profile[label.profile].append((label, snapshot))
    agreements: list[Agreement] = []
    spend = Spend(0, 0, 0.0)
    model_name = ""
    for trial in range(1, trials + 1):
        run_id = f"labels-trial-{trial}"
        store = SqliteStore.open(":memory:")
        try:
            decided: list[Decided] = []
            for profile, group in by_profile.items():
                saved = SavedSites(snapshot for _, snapshot in group)
                async with open_qualifier(
                    settings, model_kind=model_kind, store=store, website=saved
                ) as qualifier:
                    model_name = qualifier.model_name
                    candidates = [snapshot.candidate for _, snapshot in group]
                    results = await _qualify_all(qualifier.qualify, profile, candidates, run_id)
                decided += [
                    Decided(label, result)
                    for (label, _), result in zip(group, results, strict=True)
                ]
            spend = spend.plus(store.run_cost(run_id))
        finally:
            store.close()
        agreements.append(Agreement(tuple(decided)))
    left_out = tuple(label for label, snapshot in labelled if snapshot is None)
    return LabelEval(model_name, datetime.now(tz=UTC), tuple(agreements), left_out, spend)


def format_label_eval(report: LabelEval) -> str:
    firms = len(report.trials[0].firms) if report.trials else 0
    prompts = sorted(
        {
            firm.result.prompt_version
            for trial in report.trials
            for firm in trial.firms
            if firm.result is not None and firm.result.prompt_version
        }
    )
    prompt = f", prompt {', '.join(prompts)}" if prompts else ""
    heading = (
        f"model {report.model}{prompt}, {len(report.trials)} trial(s) "
        f"on the saved pages of {firms} labelled firms"
    )
    lines = [format_trials(report.trials, heading)]
    if report.left_out:
        keys = ", ".join(label.key for label in report.left_out)
        lines.append(f"left out, their pages are no longer kept: {len(report.left_out)} ({keys})")
    spend = report.spend
    lines.append(
        f"tokens {spend.input_tokens} in, {spend.output_tokens} out; cost ${spend.cost_usd:.4f}"
    )
    return "\n".join(lines)


def save_label_eval(report: LabelEval, directory: Path) -> Path:
    """The trials' decisions as JSON beside the database, to compare with later runs."""
    directory.mkdir(parents=True, exist_ok=True)
    safe_model = report.model.replace(":", "-").replace("/", "-")
    path = directory / f"{report.created_at:%Y%m%dT%H%M%SZ}-labels-{safe_model}.json"
    data = {
        "model": report.model,
        "created_at": report.created_at.isoformat(),
        "trials": len(report.trials),
        "left_out": [label.key for label in report.left_out],
        "input_tokens": report.spend.input_tokens,
        "output_tokens": report.spend.output_tokens,
        "cost_usd": round(report.spend.cost_usd, 6),
        "decisions": [
            {
                "trial": number,
                "profile": firm.label.profile,
                "key": firm.label.key,
                "is_lead": firm.label.is_lead,
                "note": firm.label.note,
                "status": firm.result.status,
                "priority": firm.result.priority,
                "score": firm.result.score,
                "reason": firm.result.reason,
            }
            for number, trial in enumerate(report.trials, start=1)
            for firm in trial.firms
            if firm.result is not None
        ],
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
