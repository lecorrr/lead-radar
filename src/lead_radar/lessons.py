"""Learning from mistakes, the part that decides: which of a run's firms the reviewer should look
at, what counts as the right decision for a firm, which decisions were mistakes, the lessons drawn
from them, and whether a new lesson set may replace the one in use. Pure: learning.py reads the
records, runs the models and stores what this decides.

A lesson is written here from fixed facts only: the kind of firm (the profile's own label), the
size and fit the model gave and the reference found, the verdicts and the scores. No text from a
website or from a model goes into a lesson, so a page cannot plant instructions in every later
prompt.

The firms are split in two halves by a hash of their key. Lessons are drawn only from one half
and tested only on the other, so a set is never tested on the firms it was drawn from.
"""

from __future__ import annotations

import html
import random
import zlib
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from lead_radar.contracts import (
    Label,
    LeadResult,
    LearnReport,
    Lesson,
    LessonSet,
    LessonTest,
    Outcome,
    Review,
    Unbacked,
)
from lead_radar.quotes import MIN_EVIDENCE_WORDS, describe_unbacked

NEAR_LINE = 10  # a score this close to the qualify line is an unsure decision
LESSON_LIMIT = 8
MIN_TEST_FIRMS = 5
LEAD_STAGES = frozenset({"Meeting"})
NOT_LEAD_STAGES = frozenset({"Not a fit"})
# A run's share of firms with a dropped reason, and of answers that did not parse, from which
# the matching check lesson is shown.
QUOTE_SHARE = 0.15
LANGUAGE_SHARE = 0.15  # firms with a reason not in the opener's language
INVALID_SHARE = 0.05
# The check lessons are rules for every answer, while the heading the prompt puts over all lessons
# says that a lesson is about the firm it describes; so each says it is for every firm.
QUOTE_LESSON = (
    "Quotes, for every firm: reasons were dropped because their evidence was not on the website "
    "word for word. Copy evidence exactly as it stands in the page text, without translating, "
    "shortening or joining sentences."
)
SHORT_QUOTE_LESSON = (
    "Quotes, for every firm: reasons were dropped because their evidence had fewer than "
    f"{MIN_EVIDENCE_WORDS} words, such as a heading or the name of a service. Quote a sentence of "
    f"{MIN_EVIDENCE_WORDS} to 30 words that shows each reason; if the page has none, leave the "
    "reason out."
)
REPEATED_QUOTE_LESSON = (
    "Quotes, for every firm: reasons were dropped because their evidence repeated the evidence "
    "of an earlier reason. Give each reason its own quote; if a reason has none, leave it out."
)
LANGUAGE_LESSON = (
    "Reasons, for every firm: some reasons were not written in the language of the opener. Write "
    "each reason in the language you write the opener in."
)
ANSWER_LESSON = (
    "Answers, for every firm: some answers did not follow the schema. Answer with one JSON "
    "object, every field as the schema says."
)
# The check lessons in the order a set lists them.
CHECK_LESSONS = (
    SHORT_QUOTE_LESSON,
    QUOTE_LESSON,
    REPEATED_QUOTE_LESSON,
    LANGUAGE_LESSON,
    ANSWER_LESSON,
)

ReferenceSource = Literal["person", "outcome", "review"]


@dataclass(frozen=True, slots=True)
class Reference:
    """What counts as the right decision for a firm. `run_id` is the run whose pages it was
    given on (None for an outcome, which is about the firm, not a page); `review` is the
    reviewer's result, whose facts a lesson can name."""

    key: str
    is_lead: bool
    source: ReferenceSource
    run_id: str | None
    review: LeadResult | None = None


@dataclass(frozen=True, slots=True)
class Tally:
    """A run's decisions against the references of its firms."""

    references: int
    agreed: int
    false_leads: int  # qualified, the reference says not a lead
    missed_leads: int  # rejected, the reference says a lead


@dataclass(frozen=True, slots=True)
class Mistake:
    """A decision against the firm's reference."""

    decision: LeadResult
    reference: Reference


def references(
    labels: Iterable[Label], outcomes: Iterable[Outcome], reviews: Iterable[Review]
) -> dict[str, Reference]:
    """The best reference of each firm of one profile: a person's label, then an outcome that
    says lead or not, then the newest review that reached a decision."""
    found: dict[str, Reference] = {}
    for review in sorted(reviews, key=lambda review: review.reviewed_at):
        if review.result.status != "skipped":
            is_lead = review.result.status == "qualified"
            found[review.key] = Reference(
                review.key, is_lead, "review", review.run_id, review.result
            )
    for outcome in outcomes:
        if outcome.stage in LEAD_STAGES or outcome.stage in NOT_LEAD_STAGES:
            is_lead = outcome.stage in LEAD_STAGES
            found[outcome.key] = Reference(outcome.key, is_lead, "outcome", None)
    for label in labels:
        found[label.key] = Reference(label.key, label.is_lead, "person", label.run_id)
    return found


def judged_by_model(decision: LeadResult) -> bool:
    """Whether the model answered about the firm: only such a decision can teach it anything."""
    return bool(decision.model_scores)


def unsure_first(
    decisions: Sequence[LeadResult], *, qualify_at: int, limit: int, seed: str
) -> list[str]:
    """The keys of the firms to review, at most `limit`. First the firms whose answers fell on
    both sides of the qualify line, then the scores nearest the line, then firms with a reason
    dropped; the places left go to firms drawn at random (seeded, so a retry draws the same),
    as a confident decision can be wrong too."""
    judged = [decision for decision in decisions if judged_by_model(decision)]

    def split(decision: LeadResult) -> bool:
        scores = decision.model_scores
        return min(scores) < qualify_at <= max(scores)

    near = sorted(
        (
            decision
            for decision in judged
            if decision.score is not None and abs(decision.score - qualify_at) <= NEAR_LINE
        ),
        key=lambda decision: abs((decision.score or 0) - qualify_at),
    )
    tiers = [
        [decision for decision in judged if split(decision)],
        near,
        [decision for decision in judged if decision.unbacked > 0],
    ]
    chosen: list[str] = []
    for tier in tiers:
        for decision in tier:
            if decision.key not in chosen:
                chosen.append(decision.key)
    rest = [decision.key for decision in judged if decision.key not in chosen]
    random.Random(seed).shuffle(rest)  # noqa: S311 - a reproducible sample, not a secret
    return (chosen + rest)[:limit]


def is_lesson_firm(key: str) -> bool:
    """Whether lessons may be drawn from this firm; the other half of the firms tests them."""
    return zlib.crc32(key.encode("utf-8")) % 2 == 0


def is_mistake(decision: LeadResult, reference: Reference) -> bool | None:
    """Whether a decision goes against its reference; None when there was no decision."""
    if decision.status == "skipped":
        return None
    return (decision.status == "qualified") != reference.is_lead


def tally(decided: Iterable[LeadResult], found: Mapping[str, Reference]) -> Tally:
    verdicts = [
        (decision.status, is_mistake(decision, found[decision.key]))
        for decision in decided
        if decision.key in found
    ]
    compared = [(status, wrong) for status, wrong in verdicts if wrong is not None]
    return Tally(
        references=len(compared),
        agreed=sum(1 for _, wrong in compared if not wrong),
        false_leads=sum(1 for status, wrong in compared if wrong and status == "qualified"),
        missed_leads=sum(1 for status, wrong in compared if wrong and status == "rejected"),
    )


def mistakes(pairs: Iterable[tuple[LeadResult, Reference]]) -> list[Mistake]:
    """The decisions the model made against their reference, the newest first."""
    found = [
        Mistake(decision, reference)
        for decision, reference in pairs
        if judged_by_model(decision) and is_mistake(decision, reference)
    ]
    return sorted(found, key=lambda mistake: mistake.decision.checked_at, reverse=True)


def check_lessons(
    *,
    firms: int,
    dropped_firms: int,
    dropped: Unbacked,
    answers: int,
    invalid: int,
    other_language_firms: int | None,
) -> list[Lesson]:
    """The lessons from the code's own checks of a run: `dropped_firms` of its `firms` had a
    reason dropped (`dropped` are those reasons, by why), `other_language_firms` had a reason
    not in the opener's language (None when not checked), and `invalid` of its `answers` did not
    parse. Each way the quotes failed gets its own lesson: telling the model to copy exactly
    does nothing for a quote that was copied exactly and is too short."""
    lessons: list[Lesson] = []
    if firms and dropped_firms / firms >= QUOTE_SHARE:
        for count, text in (
            (dropped.too_short, SHORT_QUOTE_LESSON),
            (dropped.not_on_site, QUOTE_LESSON),
            (dropped.repeated, REPEATED_QUOTE_LESSON),
        ):
            if count:
                lessons.append(Lesson(text, "check"))
    if firms and other_language_firms and other_language_firms / firms >= LANGUAGE_SHARE:
        lessons.append(Lesson(LANGUAGE_LESSON, "check"))
    if answers and invalid / answers >= INVALID_SHARE:
        lessons.append(Lesson(ANSWER_LESSON, "check"))
    return lessons


def merge_check_lessons(found: Sequence[Lesson], in_use: Sequence[Lesson]) -> list[Lesson]:
    """The check lessons a run calls for and those of the set in use, in the order of
    CHECK_LESSONS. A check lesson stays once it is in use: when it works, the problem it is
    about stops showing in the runs, and a set drawn without it could replace the set with it
    on a tie. It leaves when a person turns the set off. Other lessons of the set in use are
    left out: one from a mistake is drawn again from its reference, and a check lesson in the
    wording of an earlier version comes back, in today's wording, if its problem does."""
    texts = {lesson.text for lesson in (*found, *in_use)}
    return [Lesson(text, "check") for text in CHECK_LESSONS if text in texts]


def lesson_from(mistake: Mistake) -> Lesson:
    decision, reference = mistake.decision, mistake.reference
    kind = decision.category_label or "firm"
    article = "An" if kind[0].lower() in "aeiou" else "A"
    verdict = "It is a lead." if reference.is_lead else "It is not a lead."
    if reference.source == "review" and reference.review is not None:
        found = f"a closer review of its website found {_found(decision, reference.review)}"
    elif reference.source == "outcome":
        found = "the agency met with it" if reference.is_lead else "the agency found it not a fit"
    else:
        found = "a person who checked its website judged otherwise"
    text = f"{article} {kind}: {_what_you_did(decision)}; {found}. {verdict}"
    return Lesson(text, reference.source, decision.key, reference.run_id)


def _what_you_did(decision: LeadResult) -> str:
    facts = []
    if decision.score is not None:
        facts.append(f"score {decision.score}")
    if _known(decision.size):
        facts.append(f"size {decision.size}")
    if decision.fits_profile is not None:
        facts.append(f"{'' if decision.fits_profile else 'not '}the kind of firm described")
    verb = "qualified" if decision.status == "qualified" else "rejected"
    return f"you {verb} it ({', '.join(facts)})" if facts else f"you {verb} it"


def _found(decision: LeadResult, review: LeadResult) -> str:
    parts = []
    if review.fits_profile is not None and review.fits_profile != decision.fits_profile:
        described = "is" if review.fits_profile else "is not"
        parts.append(f"it {described} the kind of firm the ideal customer describes")
    if _known(review.size) and review.size != decision.size:
        parts.append(f"size {review.size}")
    if not parts and review.score is not None:
        parts.append(f"a score of {review.score}")
    return " and ".join(parts) or "a different verdict"


def _known(size: str | None) -> bool:
    """Whether a size says something; "unknown" teaches nothing."""
    return size is not None and size != "unknown"


def draw_lessons(
    found: Sequence[Mistake], *, checks: Sequence[Lesson], limit: int = LESSON_LIMIT
) -> tuple[Lesson, ...]:
    """The check lessons, then a lesson from each of the newest mistakes on the lesson half of
    the firms, one per distinct text, up to `limit` in all."""
    chosen = list(checks)[:limit]
    seen = {lesson.text for lesson in chosen}
    for mistake in found:
        if len(chosen) >= limit:
            break
        if not is_lesson_firm(mistake.decision.key):
            continue
        lesson = lesson_from(mistake)
        if lesson.text not in seen:
            chosen.append(lesson)
            seen.add(lesson.text)
    return tuple(chosen)


def count_test_mistakes(
    pairs: Iterable[tuple[LeadResult, Reference]], *, unparsed: Collection[str]
) -> int:
    """Mistakes in a test, one for each of these a firm has: a decision against the reference, a
    reason the quote check dropped, a reason not in the opener's language, an answer that did
    not parse (`unparsed` are those firms' keys), and no decision at all, as when no answer
    parsed. Answers that break the schema count, so a lesson that makes the model break it
    cannot pass its test by doing so."""
    return sum(
        int(bool(is_mistake(decision, reference)))
        + int(decision.unbacked > 0)
        + int(bool(decision.reasons_in_other_language))
        + int(decision.key in unparsed)
        + int(decision.status == "skipped")
        for decision, reference in pairs
    )


def too_few_to_test(firms: int) -> LessonTest:
    return LessonTest(
        firms,
        0,
        0,
        kept=False,
        why=(
            f"{firms} firm(s) with a reference and saved pages outside the lessons' half; "
            f"a test needs {MIN_TEST_FIRMS}"
        ),
    )


def judge_test(*, firms: int, mistakes_in_use: int, mistakes_new: int) -> LessonTest:
    """A new set replaces the one in use when, on firms its lessons were not drawn from, it
    makes no more mistakes. With so few firms a strict win would be luck either way; the
    lessons come from real mistakes, so no worse is enough to try them."""
    kept = mistakes_new <= mistakes_in_use
    why = (
        f"on {firms} firms its lessons were not drawn from: {mistakes_new} mistake(s), "
        f"{mistakes_in_use} with the lessons in use"
    )
    return LessonTest(firms, mistakes_in_use, mistakes_new, kept, why)


def learning_note(report: LearnReport) -> str:
    """The learning step for a person, as a short Telegram message (HTML)."""
    lines = [f"<b>Lead radar learning</b> · {html.escape(report.profile)}"]
    if report.reviewed:
        model = html.escape(report.review_model or "the reviewer")
        lines.append(
            f"Reviewed {report.reviewed} firm(s) with {model} on their saved pages "
            f"(${report.review_cost_usd:.2f})."
        )
    if report.review_failures:
        lines.append(
            f"The reviewer could not judge {report.review_failures} firm(s); the service log "
            "says why."
        )
    if report.outcomes is not None:
        lines.append(f"Airtable: {report.outcomes} lead(s) with a Stage.")
    if report.references:
        lines.append(
            f"This run against the references: {report.agreed} of {report.references} alike; "
            f"{report.false_leads} qualified that are not leads, {report.missed_leads} leads "
            "rejected."
        )
    else:
        lines.append("No firm of this run has a reference to compare with yet.")
    if report.dropped_quotes or report.invalid_answers or report.other_language_firms:
        lines.append(_checks_line(report))
    lines.append(_lessons_line(report))
    return "\n".join(lines)


def _checks_line(report: LearnReport) -> str:
    why = describe_unbacked(report.dropped_reasons)
    if report.dropped_unrecorded:
        why.append(f"{report.dropped_unrecorded} checked before 0.6.3, why not recorded")
    causes = f" ({html.escape(', '.join(why))})" if why else ""
    parts = [f"{report.dropped_quotes} firm(s) with a reason dropped{causes}"]
    if report.other_language_firms is not None:
        parts.append(
            f"{report.other_language_firms} firm(s) with a reason not in the opener's language"
        )
    parts.append(f"{report.invalid_answers} answer(s) that did not parse")
    return f"Code checks: {', '.join(parts)}."


def _lessons_line(report: LearnReport) -> str:
    if report.lesson_set is None:
        return "Lessons: no change."
    cost = f", ${report.test_cost_usd:.2f}" if report.test_cost_usd else ""
    test = f" ({html.escape(report.test)}{cost})" if report.test else ""
    if report.lesson_status == "active":
        return f"Lessons: set {report.lesson_set} is in use now{test}."
    if report.lesson_status == "pending":
        return f"Lessons: set {report.lesson_set} waits for a test{test}."
    return f"Lessons: set {report.lesson_set} was not used{test}."


_STATUS_WORDS = {
    "active": "in use",
    "replaced": "replaced",
    "not kept": "not kept",
    "pending": "waits for a test",
    "off": "off",
}


def format_lesson_sets(sets: Sequence[LessonSet]) -> str:
    """Lesson sets for a person, the newest first: status, test and each lesson with where it
    came from."""
    if not sets:
        return "no lesson sets yet: `lead-radar learn` draws them from a run's mistakes"
    lines: list[str] = []
    for found in sets:
        test = f"; {found.test.why}" if found.test is not None else ""
        lines.append(
            f"set {found.id} {_STATUS_WORDS[found.status]}, drawn {found.created_at:%Y-%m-%d} "
            f"after run {found.run_id}{test}"
        )
        for lesson in found.lessons:
            origin = " ".join(part for part in (lesson.source, lesson.key, lesson.run_id) if part)
            lines.append(f"  [{origin}] {lesson.text}")
    return "\n".join(lines)
