"""A plain-text review of one run: every decision, the model's own fit, and what the calls cost.

Pure: it formats a RunReview that the store has read.
"""

from __future__ import annotations

import statistics
from collections import Counter

from lead_radar.contracts import LeadResult, RunReview

_PRIORITY_ORDER = {"A": 0, "B": 1, "C": 2}


def format_review(review: RunReview) -> str:
    lines = [f"run {review.run_id}: {len(review.results)} firms (skipped firms are not stored)", ""]
    for result in sorted(review.results, key=_order):
        lines.extend(_firm_lines(result, review.fits.get(result.key)))
    lines.extend(["", *_summary_lines(review)])
    return "\n".join(lines)


def _order(result: LeadResult) -> tuple[int, int, int]:
    """Qualified first, by priority and score; then firms the model turned down; then sites that
    could not be read."""
    group = 0 if result.status == "qualified" else (1 if result.site_error is None else 2)
    score = result.score if result.score is not None else -1
    return group, _PRIORITY_ORDER.get(result.priority or "", 3), -score


def _firm_lines(result: LeadResult, fit: int | None) -> list[str]:
    if result.status == "qualified":
        head = f"{result.priority} {result.score if result.score is not None else '-':>3}"
    elif result.site_error is not None:
        head = f"site {result.site_error}"
    else:
        head = "rejected"
    lines = [f"[{head}] {result.name} | {result.key} | {result.category_label or result.category}"]
    if result.site_error is not None:
        return [*lines, f"    {_short(result.reason, 110)}"]
    fit_text = "-" if fit is None else str(fit)
    lines.append(
        f"    size {result.size or '-'} | model fit {fit_text} | {_short(result.reason, 90)}"
    )
    lines.extend(
        f"    why: {_short(pain.text, 80)} «{_short(pain.evidence, 70)}»"
        for pain in result.pains[:2]
    )
    if result.status == "qualified" and result.opener:
        lines.append(f"    opener: {_short(result.opener, 150)}")
    return lines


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
    fits = [review.fits[result.key] for result in qualified if result.key in review.fits]
    if fits:
        lines.append(
            f"  model fit of the qualified: lowest {min(fits)}, "
            f"median {statistics.median(fits):g}, highest {max(fits)}"
        )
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


def _short(text: str | None, limit: int) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
