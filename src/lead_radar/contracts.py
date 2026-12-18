"""The shared vocabulary: what n8n sends, what a website gives, what the model answers, what
goes back, and what a profile says.

Conventions fixed here: times are timezone-aware UTC; scores are integers 0..100; a firm's key
is its website host without "www."; an OSM category is a "key=value" tag such as
"office=accountant". Pydantic models cross a boundary (HTTP, the model, YAML); frozen
dataclasses are values inside the service.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Status = Literal["qualified", "rejected", "skipped"]
Priority = Literal["A", "B", "C"]
Size = Literal["solo", "small", "medium", "large", "unknown"]
SIZES: tuple[Size, ...] = ("solo", "small", "medium", "large", "unknown")
RequiredSignal = Literal["hiring", "contact"]
SiteErrorKind = Literal["unreachable", "robots", "blocked", "not_html"]

OSM_TAG_PATTERN = r"^[a-z_:]+=[a-z0-9_:;-]+$"
ID_PATTERN = r"^[a-z0-9-]{1,40}$"
LANGUAGE_CODE = r"^[a-z]{2}$"  # ISO 639-1: uk, ru, en


class SiteError(Exception):
    """A website could not be read, and why: it is down, robots.txt says no, its address is not
    public, or it is not a web page."""

    def __init__(self, kind: SiteErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind: SiteErrorKind = kind


class ModelError(Exception):
    """The model could not be asked or did not answer."""


def describe_error(error: BaseException) -> str:
    """The error and its causes: "Connection error." alone hides whether DNS, TCP or TLS failed."""
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen and len(parts) < 4:
        seen.add(id(current))
        text = str(current).strip()
        if not parts or text not in parts[-1]:  # a cause that repeats its wrapper adds nothing
            parts.append(f"{type(current).__name__}: {text}" if text else type(current).__name__)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return "; caused by ".join(parts)


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


# --- from n8n -----------------------------------------------------------------------------


class Candidate(_Input):
    """One firm as a source describes it. Every source is mapped to this shape: the map by
    osm.py, another source by its own n8n branch."""

    source: Literal["osm", "manual"]
    source_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(max_length=60, pattern=OSM_TAG_PATTERN)
    website: str | None = Field(default=None, max_length=500)
    phone: str | None = Field(default=None, max_length=60)
    email: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=300)
    city: str | None = Field(default=None, max_length=100)
    brand: str | None = Field(default=None, max_length=200)
    source_url: str | None = Field(default=None, max_length=300)

    @field_validator(
        "website", "phone", "email", "address", "city", "brand", "source_url", mode="before"
    )
    @classmethod
    def _blank_is_missing(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


RUN_ID_PATTERN = r"^[A-Za-z0-9_.:-]+$"
MAX_BATCH = 25  # firms in one request to /qualify


class QualifyRequest(_Input):
    profile: str = Field(pattern=ID_PATTERN)
    # n8n's execution id: a retried batch of the same run gets its stored answers back.
    run_id: str = Field(min_length=1, max_length=80, pattern=RUN_ID_PATTERN)
    candidates: list[Candidate] = Field(max_length=MAX_BATCH)


class FirmsRequest(_Input):
    """Which firms to find: a profile's map tags inside one area of the map."""

    profile: str = Field(pattern=ID_PATTERN)
    # The OpenStreetMap relation of the area, such as a city: openstreetmap.org/relation/<id>.
    area_relation_id: int = Field(gt=0, lt=2**40)
    # The city of firms that have none on the map; the relation's own name when not given.
    area_label: str | None = Field(default=None, max_length=100)


class MapInfo(BaseModel):
    url: str
    downloaded_at: datetime
    # The time the map data was current, from the file's header, when the file says so.
    data_time: datetime | None


class FirmsResponse(BaseModel):
    profile: str
    area_relation_id: int
    area_name: str | None
    map: MapInfo
    candidates: list[Candidate]


# --- read from a website ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Page:
    url: str
    html: str


@dataclass(frozen=True, slots=True)
class Site:
    url: str  # the home page after redirects
    key: str
    pages: tuple[Page, ...]


@dataclass(frozen=True, slots=True)
class PageText:
    """Visible text of one page, as the model sees it and as quotes are checked against."""

    url: str
    text: str


class Signals(BaseModel):
    """What code (not the model) found on the website."""

    model_config = ConfigDict(frozen=True)

    pages_read: int
    language: str | None
    title: str | None
    generic_emails: tuple[str, ...]
    phones: tuple[str, ...]
    has_contact_form: bool
    has_client_portal: bool
    has_careers_page: bool
    has_chat_widget: bool
    has_english_version: bool


@dataclass(frozen=True, slots=True)
class Dossier:
    """Everything the model is shown about one firm."""

    candidate: Candidate
    category_label: str
    site_url: str
    texts: tuple[PageText, ...]
    signals: Signals


# --- the model's answer ---------------------------------------------------------------------


class ModelPain(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pain: str = Field(min_length=1, max_length=300)
    evidence: str = Field(min_length=1, max_length=500)


class Assessment(BaseModel):
    """The JSON object the model must return. qualify.build_answer_schema mirrors it."""

    model_config = ConfigDict(extra="forbid")

    firm_type: str = Field(min_length=1, max_length=120)
    fits_profile: bool
    fit_score: int = Field(ge=0, le=100)
    size: Size
    pains: list[ModelPain] = Field(max_length=3)
    pitch: str = Field(max_length=60)
    opener: str = Field(max_length=1200)
    language: str = Field(pattern=LANGUAGE_CODE)


@dataclass(frozen=True, slots=True)
class Lessons:
    """Corrections from closer checks of earlier answers, shown to the model in its prompt.
    `set_id` goes into the prompt version, so every decision says which lessons it was made
    with. Code writes each item from fixed facts, never from page or model text."""

    set_id: int
    items: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ModelReply:
    text: str
    model: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    duration_ms: int
    cost_usd: float | None  # None when the price of the model is not known


# --- what goes back -----------------------------------------------------------------------


class Pain(BaseModel):
    """A reason the model gave, kept only because its quote was found on the website."""

    model_config = ConfigDict(frozen=True)

    text: str
    evidence: str  # in the site's own wording
    page_url: str
    # The page opened at the quote (a text fragment); None in results stored before 0.4.2.
    link: str | None = None


class Unbacked(BaseModel):
    """Reasons the quote check left out, by why: a quote too short, a quote that is not on the
    website, or the quote an earlier reason of the same answer already gave."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    too_short: int = Field(default=0, ge=0)
    not_on_site: int = Field(default=0, ge=0)
    repeated: int = Field(default=0, ge=0)

    @property
    def total(self) -> int:
        return self.too_short + self.not_on_site + self.repeated

    def __add__(self, other: Unbacked) -> Unbacked:
        return Unbacked(
            too_short=self.too_short + other.too_short,
            not_on_site=self.not_on_site + other.not_on_site,
            repeated=self.repeated + other.repeated,
        )


class LeadResult(BaseModel):
    key: str
    source_id: str
    name: str
    category: str
    category_label: str | None = None
    status: Status
    reason: str
    score: int | None = None
    priority: Priority | None = None
    firm_type: str | None = None
    fits_profile: bool | None = None  # the shown answer's; None in results stored before 0.6.0
    size: Size | None = None
    pains: list[Pain] = Field(default_factory=list)
    pitch: str | None = None
    pitch_label: str | None = None
    opener: str | None = None
    language: str | None = None
    website: str | None = None
    email: str | None = None
    phone: str | None = None
    city: str | None = None
    source_url: str | None = None
    signals: Signals | None = None
    flags: list[str] = Field(default_factory=list)
    site_error: SiteErrorKind | None = None  # set when the website could not be read
    model: str | None = None
    prompt_version: str | None = None
    model_fit: int | None = None  # the fit of the answer whose reasons and opener are shown
    model_fits: list[int] = Field(default_factory=list)  # every answer's fit, in call order
    model_scores: list[int] = Field(default_factory=list)  # every answer's score, in call order
    # reasons the quote check left out of all the answers together, and why; results stored
    # before 0.6.3 kept only the count
    unbacked: int = 0
    unbacked_by: Unbacked | None = None
    # kept reasons of all the answers together not written in the opener's language; None in
    # results stored before 0.6.6, which were not checked for it
    reasons_in_other_language: int | None = Field(default=None, ge=0)
    reasons_held: int | None = None  # how many answers found the firm fits, with backed reasons
    grade_kept: bool = False  # the grade of the last check, kept: the score is near its band
    # qualify_at, priority_b_at and priority_a_at when the grade was given; a grade is kept only
    # while the profile's lines are the same
    grade_lines: tuple[int, int, int] | None = None
    dropped: bool = False  # qualified on its last check and not on this one
    checked_at: datetime

    @model_validator(mode="after")
    def _unbacked_adds_up(self) -> LeadResult:
        if self.unbacked_by is not None and self.unbacked_by.total != self.unbacked:
            raise ValueError(
                f"unbacked_by adds up to {self.unbacked_by.total}, not unbacked {self.unbacked}"
            )
        return self


class RunCounts(BaseModel):
    qualified: int
    rejected: int
    skipped: int


class QualifyResponse(BaseModel):
    run_id: str
    profile: str
    counts: RunCounts
    results: list[LeadResult]


# --- kept for checking the decisions later ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A firm's website as it was read in one run, with the firm as the source described it. The
    labelled-firm eval gives the service exactly these pages again, so a new model or prompt is
    judged on what the old decision was made from."""

    run_id: str
    profile: str
    key: str
    candidate: Candidate
    site: Site
    saved_at: datetime


@dataclass(frozen=True, slots=True)
class Label:
    """A person's verdict on a firm for one profile: would they offer it the profile's service.
    `run_id` is the run whose label sheet it came from; that run's pages are what the eval reads."""

    profile: str
    key: str
    run_id: str
    is_lead: bool
    note: str
    labelled_at: datetime


# --- profiles (profiles/*.yaml) -------------------------------------------------------------


class OsmTag(_Input):
    tag: str = Field(pattern=OSM_TAG_PATTERN)
    label: str = Field(min_length=1, max_length=80)


class Pitch(_Input):
    id: str = Field(pattern=ID_PATTERN)
    label: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=400)
    # used only by the rules baseline, which has no model to read the site
    keywords: tuple[str, ...] = ()


class Scoring(_Input):
    qualify_at: int = Field(ge=0, le=100)
    priority_b_at: int = Field(ge=0, le=100)
    priority_a_at: int = Field(ge=0, le=100)
    # points a score must go past the edge of a firm's last grade before the grade changes
    grade_margin: int = Field(ge=0, le=50)
    no_contact_penalty: int = Field(ge=0, le=100)
    size: dict[Size, int]

    @property
    def lines(self) -> tuple[int, int, int]:
        """Where a firm qualifies, where B starts and where A starts."""
        return self.qualify_at, self.priority_b_at, self.priority_a_at

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.qualify_at <= self.priority_b_at <= self.priority_a_at:
            raise ValueError("need qualify_at <= priority_b_at <= priority_a_at")
        bands = (self.priority_b_at - self.qualify_at, self.priority_a_at - self.priority_b_at)
        if any(0 < width <= self.grade_margin for width in bands):
            raise ValueError(
                f"grade_margin must be smaller than each grade band (C {bands[0]} points wide, "
                f"B {bands[1]}), or a grade could outlast a whole band"
            )
        missing = [size for size in SIZES if size not in self.size]
        if missing:
            raise ValueError(f"size needs a value for every size; missing: {', '.join(missing)}")
        return self


class Profile(_Input):
    """Who the agency is, who it looks for, and how a firm is judged."""

    name: str = Field(pattern=ID_PATTERN)
    label: str = Field(min_length=1, max_length=80)
    agency: str = Field(min_length=1, max_length=1500)
    ideal_customer: str = Field(min_length=1, max_length=1500)
    osm: tuple[OsmTag, ...] = Field(min_length=1)
    exclude_chains: bool = True
    required_signals: tuple[RequiredSignal, ...] = ()
    # words that mark a firm as a competitor or as out of scope for the rules baseline
    exclude_keywords: tuple[str, ...] = ()
    pitches: tuple[Pitch, ...] = Field(min_length=1)
    scoring: Scoring
    opener_fallback: dict[str, str]
    recheck_after_days: int = Field(ge=1, le=365)
    recheck_unreachable_after_days: int = Field(ge=1, le=90)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        tags = [osm.tag for osm in self.osm]
        if len(set(tags)) != len(tags):
            raise ValueError("osm tags must be unique")
        ids = [pitch.id for pitch in self.pitches]
        if len(set(ids)) != len(ids) or "none" in ids:
            raise ValueError("pitch ids must be unique and must not be 'none'")
        if "en" not in self.opener_fallback:
            raise ValueError("opener_fallback needs an 'en' text")
        for language, template in self.opener_fallback.items():
            if not re.fullmatch(LANGUAGE_CODE, language):
                raise ValueError(
                    f"opener_fallback.{language}: use a two-letter language code, like uk"
                )
            try:
                template.format(name="Test")
            except (KeyError, IndexError, ValueError) as error:
                raise ValueError(
                    f"opener_fallback.{language}: only the {{name}} placeholder is allowed"
                ) from error
        return self

    def category_label(self, tag: str) -> str | None:
        return next((osm.label for osm in self.osm if osm.tag == tag), None)

    def find_pitch(self, pitch_id: str) -> Pitch | None:
        return next((pitch for pitch in self.pitches if pitch.id == pitch_id), None)


# --- a review of one run ----------------------------------------------------------------------


@dataclass(frozen=True)
class CallTotals:
    """The model calls of one run with one outcome."""

    outcome: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    average_ms: float


@dataclass(frozen=True)
class RunReview:
    """What one run decided, the model's own fit per firm key, and what its calls cost."""

    run_id: str
    results: tuple[LeadResult, ...]
    fits: Mapping[str, int]
    calls: tuple[CallTotals, ...]


# --- learning from mistakes ------------------------------------------------------------------

LessonSource = Literal["person", "outcome", "review", "check"]
LessonSetStatus = Literal["active", "replaced", "not kept", "pending", "off"]


@dataclass(frozen=True, slots=True)
class Review:
    """A stronger model's decision about a firm, made on the pages a run read from its site."""

    run_id: str
    profile: str
    key: str
    model: str
    result: LeadResult
    cost_usd: float | None
    reviewed_at: datetime


@dataclass(frozen=True, slots=True)
class Outcome:
    """The Stage the people working a lead gave it in Airtable."""

    profile: str
    key: str
    stage: str
    seen_at: datetime


@dataclass(frozen=True, slots=True)
class Lesson:
    """A lesson's text for the prompt, and where it was drawn from, for people: the firm and
    run, or none for a lesson from the code checks."""

    text: str
    source: LessonSource
    key: str | None = None
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class LessonTest:
    """How a new lesson set did against the set in use, on firms its lessons were not drawn
    from: a mistake is a decision against the firm's reference, or a reason the quote check
    dropped."""

    firms: int
    mistakes_in_use: int
    mistakes_new: int
    kept: bool
    why: str


@dataclass(frozen=True, slots=True)
class LessonSet:
    id: int
    profile: str
    run_id: str
    created_at: datetime
    status: LessonSetStatus
    lessons: tuple[Lesson, ...]
    test: LessonTest | None

    def for_prompt(self) -> Lessons:
        return Lessons(self.id, tuple(lesson.text for lesson in self.lessons))


class OutcomeIn(_Input):
    key: str = Field(min_length=1, max_length=300)
    stage: str = Field(min_length=1, max_length=60)


class LearnRequest(_Input):
    """What n8n sends after a run. `outcomes` is every lead with a Stage in Airtable; None when
    Airtable could not be read, so the stored outcomes stay as they are."""

    profile: str = Field(pattern=ID_PATTERN)
    run_id: str = Field(min_length=1, max_length=80, pattern=RUN_ID_PATTERN)
    outcomes: list[OutcomeIn] | None = Field(default=None, max_length=5000)


class LearnReport(BaseModel):
    """What one learning step did, and `text`, the same as a short note for a person."""

    run_id: str
    profile: str
    reviewed: int
    review_failures: int  # firms the reviewer gave no decision on (its calls failed)
    review_model: str | None
    review_cost_usd: float
    outcomes: int | None  # outcomes received; None when none were sent
    references: int  # firms of this run with a reference to compare with
    agreed: int  # of those, decided as the reference says
    false_leads: int  # qualified, the reference says not a lead
    missed_leads: int  # rejected, the reference says a lead
    dropped_quotes: int  # firms of this run with a reason dropped by the quote check
    # those reasons, by why; and the ones checked before 0.6.3, which did not record why
    dropped_reasons: Unbacked = Field(default_factory=Unbacked)
    dropped_unrecorded: int = 0
    invalid_answers: int  # answers of this run that did not parse
    # firms with a reason not in the opener's language; None when the run's results were not
    # checked for it (stored before 0.6.6)
    other_language_firms: int | None = None
    lesson_set: int | None  # the new set's id, when one was drawn
    lesson_status: LessonSetStatus | None
    test: str | None  # the test of the new set, in words
    test_cost_usd: float
    text: str
