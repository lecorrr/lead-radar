"""Plain-text reviews: one run's decisions with the model's own fit and what the calls cost, and
what changed between two runs of the same firms.

Pure: it formats RunReviews that the store has read.
"""

from __future__ import annotations

import statistics
from collections import Counter

from lead_radar.contracts import LeadResult, RunReview

_PRIORITY_ORDER = {"A": 0, "B": 1, "C": 2}


def format_review(review: RunReview) -> str:
    lines = [f"run {review.run_id}: {len(review.results)} firms (skipped firms are not stored)", ""]
    for result in sorted(review.results, key=_order):
        lines.extend(_firm_lines(result, _fit(result, review)))
    lines.extend(["", *_summary_lines(review)])
    return "\n".join(lines)


def _fit(result: LeadResult, review: RunReview) -> int | None:
    """The fit of the answer the decision rests on; runs before 0.3.0 kept it only in the
    model's stored answer."""
    return result.model_fit if result.model_fit is not None else review.fits.get(result.key)


def _order(result: LeadResult) -> tuple[int, int, int]:
    """Qualified first, by priority and score; then firms the model turned down; then sites that
    could not be read."""
    group = 0 if result.status == "qualified" else (1 if result.site_error is None else 2)
    score = result.score if result.score is not None else -1
    return group, _PRIORITY_ORDER.get(result.priority or "", 3), -score


def _firm_lines(result: LeadResult, fit: int | None) -> list[str]:
    if result.status == "qualified":
        head = f"{result.priority} {result.score if result.score is not None else '-':>3}"
        if result.grade_kept:
            head += ", grade kept"
    elif result.site_error is not None:
        head = f"site {result.site_error}"
    else:
        head = "rejected"
    if result.dropped:
        head += ", was qualified"
    lines = [f"[{head}] {result.name} | {result.key} | {result.category_label or result.category}"]
    if result.site_error is not None:
        return [*lines, f"    {shorten(result.reason, 110)}"]
    lines.append(
        f"    size {result.size or '-'} | {_answers(result, fit)} | {shorten(result.reason, 90)}"
    )
    lines.extend(
        f"    why: {shorten(pain.text, 80)} «{shorten(pain.evidence, 70)}»"
        for pain in result.pains[:2]
    )
    if result.status == "qualified" and result.opener:
        lines.append(f"    opener: {shorten(result.opener, 150)}")
    return lines


def _answers(result: LeadResult, fit: int | None) -> str:
    """The score and each answer's score; runs before 0.4.0 kept only the model's fits."""
    if not result.model_scores:
        text = f"model fit {'-' if fit is None else fit}"
        if len(result.model_fits) > 1:
            text += f" (answers {', '.join(str(each) for each in result.model_fits)})"
        return text
    text = f"score {result.score}"
    if len(result.model_scores) > 1:
        text += f" (answers {', '.join(str(each) for each in result.model_scores)})"
    held = result.reasons_held
    if held is not None and held < len(result.model_scores):
        text += f", reasons held in {held} of {len(result.model_scores)}"
    return text


def _summary_lines(review: RunReview) -> list[str]:
    qualified = [result for result in review.results if result.status == "qualified"]
    priorities = Counter(result.priority for result in qualified)
    silent = sum(1 for result in review.results if result.site_error == "unreachable")
    unanswered = (
        f" ({silent} {'site' if silent == 1 else 'sites'} did not answer)" if silent else ""
    )
    lines = [
        "summary",
        f"  qualified {len(qualified)} (A {priorities['A']}, B {priorities['B']}, "
        f"C {priorities['C']}); rejected {len(review.results) - len(qualified)}{unanswered}",
    ]
    if any(result.model_scores for result in qualified):  # since 0.4.0 the score decides
        label = "score"
        values = [result.score for result in qualified if result.score is not None]
    else:
        label = "model fit"
        values = [fit for result in qualified if (fit := _fit(result, review)) is not None]
    if values:
        lines.append(
            f"  {label} of the qualified: lowest {min(values)}, "
            f"median {statistics.median(values):g}, highest {max(values)}"
        )
    spreads = sorted(
        (max(answers) - min(answers), result.name)
        for result in review.results
        if len(answers := result.model_scores or result.model_fits) > 1
    )
    if spreads:
        widest, name = spreads[-1]
        lines.append(
            f"  spread of a firm's answers: median {statistics.median(s for s, _ in spreads):g}, "
            f"widest {widest}" + (f" ({name})" if widest else "")
        )
    kept = sum(1 for result in review.results if result.grade_kept)
    if kept:
        lines.append(f"  grades kept from the last check, the score within the margin: {kept}")
    dropped = sum(1 for result in review.results if result.dropped)
    if dropped:
        lines.append(f"  no longer qualified: {dropped}, taken out of the sales list")
    for total in review.calls:
        per_call = (
            f"{total.input_tokens // total.calls} tokens in and "
            f"{total.output_tokens // total.calls} out per call"
        )
        cost = (
            "cost unknown"
            if total.cost_usd is None
            else f"${total.cost_usd:.4f} in all, ${total.cost_usd / total.calls:.5f} per call"
        )
        lines.append(
            f"  model calls {total.outcome}: {total.calls}; {per_call}; {cost}; "
            f"{total.average_ms:.0f} ms on average"
        )
    return lines


def shorten(text: str | None, limit: int) -> str:
    """One line of at most `limit` characters."""
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def compare_runs(old: RunReview, new: RunReview) -> str:
    """What changed between two runs of the same firms: decisions, grades and scores."""
    before = {result.key: result for result in old.results}
    after = {result.key: result for result in new.results}
    both = sorted(before.keys() & after.keys(), key=lambda key: after[key].name)
    lines = [f"{old.run_id} -> {new.run_id}: {len(both)} firms in both runs"]
    changed = [key for key in both if _decision(before[key]) != _decision(after[key])]
    lines.append(f"decisions: {len(both) - len(changed)} the same, {len(changed)} changed")
    lines.extend(
        f"  {decision_text(before[key])} -> {decision_text(after[key])}: {after[key].name} | {key}"
        for key in changed
    )
    kept = [
        key for key in both
        if before[key].status == "qualified" and after[key].status == "qualified"
    ]  # fmt: skip
    regraded = [key for key in kept if before[key].priority != after[key].priority]
    if kept:
        held = sum(1 for key in kept if key not in regraded and after[key].grade_kept)
        by_margin = f" ({held} by the margin)" if held else ""
        lines.append(
            f"grades: {len(kept) - len(regraded)} of the {len(kept)} firms qualified in both "
            f"kept their grade{by_margin}, {len(regraded)} changed"
        )
    else:
        lines.append("grades: no firm qualified in both runs")
    lines.extend(
        f"  {decision_text(before[key])} -> {decision_text(after[key])}: {after[key].name}"
        for key in regraded
    )
    moves = sorted((abs((after[key].score or 0) - (before[key].score or 0)), key) for key in kept)
    if moves:
        largest, key = moves[-1]
        lines.append(
            f"scores of the firms qualified in both: median change "
            f"{statistics.median(move for move, _ in moves):g}, largest {largest} "
            f"({after[key].name} {before[key].score} -> {after[key].score})"
        )
    only_old = len(before.keys() - after.keys())
    only_new = len(after.keys() - before.keys())
    if only_old or only_new:
        lines.append(f"only in {old.run_id}: {only_old}; only in {new.run_id}: {only_new}")
    return "\n".join(lines)


def _decision(result: LeadResult) -> bool:
    return result.status == "qualified"


def decision_text(result: LeadResult) -> str:
    """A decision in a few words: "B 74", "rejected" or "site unreachable"."""
    if result.status == "qualified":
        return f"{result.priority} {result.score}"
    return f"site {result.site_error}" if result.site_error is not None else "rejected"
