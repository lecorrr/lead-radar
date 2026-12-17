"""How a person's labels and the service's decisions agree. Of the firms the service qualified,
how many the person calls leads (precision); of the person's leads, how many the service qualified
(recall); and each firm where the two differ, with the service's reason and the person's note.
Pure: it scores pairs that the store or the eval produced, and formats them.

Each share comes with a 95% Wilson interval. With 40 labelled firms the interval is wide, and a
change smaller than it is not an improvement.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lead_radar.contracts import Label, LeadResult
from lead_radar.review import decision_text, shorten

GRADES = ("A", "B", "C")
MAX_LISTED = 10


def wilson_interval(passed: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total == 0:
        return 0.0, 1.0
    p = passed / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)  # rounding can land outside 0..1


@dataclass(frozen=True, slots=True)
class Decided:
    """A labelled firm and the decision about it. The result is None when there was none: the run
    did not check the firm."""

    label: Label
    result: LeadResult | None

    @property
    def qualified(self) -> bool | None:
        """Whether the firm was qualified; None for no decision, a skipped firm included."""
        if self.result is None or self.result.status == "skipped":
            return None
        return self.result.status == "qualified"

    @property
    def agrees(self) -> bool | None:
        qualified = self.qualified
        return None if qualified is None else qualified == self.label.is_lead


@dataclass(frozen=True, slots=True)
class Agreement:
    """Labelled firms with their decisions, in the order of the labels."""

    firms: tuple[Decided, ...]

    def count(self, *, qualified: bool, lead: bool) -> int:
        return sum(
            1 for firm in self.firms if firm.qualified == qualified and firm.label.is_lead == lead
        )

    @property
    def agreed(self) -> int:
        return sum(1 for firm in self.firms if firm.agrees)

    @property
    def true_leads(self) -> int:
        return self.count(qualified=True, lead=True)

    @property
    def qualified_firms(self) -> int:
        return self.true_leads + self.count(qualified=True, lead=False)

    @property
    def decided_leads(self) -> int:
        return self.true_leads + self.count(qualified=False, lead=True)

    @property
    def decided(self) -> list[Decided]:
        return [firm for firm in self.firms if firm.qualified is not None]

    @property
    def undecided(self) -> list[Decided]:
        return [firm for firm in self.firms if firm.qualified is None]

    @property
    def disagreements(self) -> list[Decided]:
        """Qualified firms that are not leads, then leads that were not qualified; the highest
        scores first, as those are the surest mistakes."""
        return sorted(
            (firm for firm in self.firms if firm.agrees is False),
            key=lambda firm: (not firm.qualified, -_score(firm)),
        )


def _score(firm: Decided) -> int:
    return -1 if firm.result is None or firm.result.score is None else firm.result.score


def share(part: int, whole: int, *, named: bool = True) -> str:
    """ "8 of 10, 80% (95% interval 49% to 94%)"; without the interval's name when `named` is
    False, for lines that say it once."""
    if whole == 0:
        return "none to count"
    low, high = wilson_interval(part, whole)
    interval = f"{'95% interval ' if named else ''}{low:.0%} to {high:.0%}"
    return f"{part} of {whole}, {part / whole:.0%} ({interval})"


def format_agreement(agreement: Agreement, heading: str) -> str:
    """One set of decisions against the labels: the shares, the grades, the differences."""
    firms = agreement.firms
    leads = sum(1 for firm in firms if firm.label.is_lead)
    lines = [heading, f"labelled firms: {len(firms)} ({leads} leads, {len(firms) - leads} not)"]
    if not agreement.decided:
        return "\n".join([*lines, "none of them has a decision to compare"])
    true_leads = agreement.true_leads
    precision = share(true_leads, agreement.qualified_firms)
    lines += [
        f"agree on {share(agreement.agreed, len(agreement.decided))}",
        f"precision, qualified firms that are leads: {precision}",
        f"recall, leads that were qualified: {share(true_leads, agreement.decided_leads)}",
    ]
    grades = _grades(agreement)
    if grades:
        lines.append(f"leads among the qualified, by grade: {grades}")
    if agreement.undecided:
        keys = [firm.label.key for firm in agreement.undecided]
        lines.append(f"no decision to compare: {len(keys)} ({_listed(keys)})")
    disagreements = agreement.disagreements
    lines.append(f"disagreements: {len(disagreements)}")
    for firm in disagreements:
        lines.extend(_disagreement_lines(firm))
    return "\n".join(lines)


def _grades(agreement: Agreement) -> str:
    parts = []
    for grade in GRADES:
        graded = [
            firm
            for firm in agreement.decided
            if firm.qualified and firm.result is not None and firm.result.priority == grade
        ]
        if graded:
            leads = sum(1 for firm in graded if firm.label.is_lead)
            parts.append(f"{grade} {leads} of {len(graded)}")
    return ", ".join(parts)


def _listed(items: Sequence[str]) -> str:
    shown = ", ".join(items[:MAX_LISTED])
    return shown if len(items) <= MAX_LISTED else f"{shown} and {len(items) - MAX_LISTED} more"


def _you(label: Label) -> str:
    verdict = "a lead" if label.is_lead else "not a lead"
    return f"{verdict} ({shorten(label.note, 70)})" if label.note else verdict


def _disagreement_lines(firm: Decided) -> list[str]:
    result = firm.result
    if result is None:  # a firm without a decision cannot disagree
        return []
    head = f"  [{decision_text(result)}] {result.name} | {result.key} | you: {_you(firm.label)}"
    if result.status == "qualified" and result.pains:
        return [head, f"      why: {shorten(result.pains[0].text, 100)}"]
    score = "" if result.score is None else f"score {result.score}: "
    return [head, f"      {score}{shorten(result.reason, 100)}"]


def format_trials(trials: Sequence[Agreement], heading: str) -> str:
    """Several runs of the same labelled firms: each run's shares, how many firms got the same
    decision every time, and each firm decided against its label at least once."""
    if not trials:
        return heading
    lines = [heading, "(in brackets: 95% intervals)"]
    for number, agreement in enumerate(trials, start=1):
        true_leads = agreement.true_leads
        agree = share(agreement.agreed, len(agreement.decided), named=False)
        undecided = f"; no decision for {len(agreement.undecided)}" if agreement.undecided else ""
        lines.append(
            f"trial {number}: agree on {agree}"
            f"; precision {share(true_leads, agreement.qualified_firms, named=False)}"
            f"; recall {share(true_leads, agreement.decided_leads, named=False)}{undecided}"
        )
    firms = len(trials[0].firms)
    if len(trials) > 1:
        stable = sum(
            1
            for index in range(firms)
            if len({trial.firms[index].qualified for trial in trials}) == 1
        )
        lines.append(f"the same decision in every trial: {stable} of {firms} firms")
    lines.extend(_wrong_in_trials(trials))
    return "\n".join(lines)


def _wrong_in_trials(trials: Sequence[Agreement]) -> list[str]:
    lines: list[str] = []
    for index, first in enumerate(trials[0].firms):
        decided = [trial.firms[index] for trial in trials]
        wrong = sum(1 for firm in decided if firm.agrees is False)
        if not wrong:
            continue
        results = [firm.result for firm in decided if firm.result is not None]
        name = results[0].name if results else first.label.key
        each = ", ".join(decision_text(result) for result in results)
        lines.append(
            f"  {name} | {first.label.key} | you: {_you(first.label)} | "
            f"against it in {wrong} of {len(trials)} ({each})"
        )
    return [f"firms decided against their label: {len(lines)}", *lines]
