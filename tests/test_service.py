from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from lead_radar.contracts import (
    Dossier,
    Label,
    LeadResult,
    Lesson,
    Lessons,
    ModelError,
    ModelReply,
    Profile,
    QualifyRequest,
    Site,
    Unbacked,
)
from lead_radar.learning_store import LearningStore
from lead_radar.llm import BaselineModel
from lead_radar.service import UnknownProfileError
from lead_radar.store import SqliteStore
from lead_radar.website import SiteReader, fixture_resolver, fixture_transport
from tests.conftest import NOW, Clock, make_candidate, make_qualifier

GOOD_ANSWER = {
    "firm_type": "accounting firm",
    "fits_profile": True,
    "fit_score": 75,
    "size": "medium",
    "pains": [
        {
            "pain": "документи вносять у BAS вручну",
            "evidence": "наші бухгалтери вносять їх у BAS вручну",
        }
    ],
    "pitch": "document-intake",
    "opener": "Добрий день! Бачимо, що ваші бухгалтери вносять документи вручну.",
    "language": "uk",
}


class ScriptedModel:
    """Answers with the texts given, in order; counts its calls."""

    def __init__(self, *answers: str | Exception, delay_s: float = 0.0) -> None:
        self._answers = list(answers)
        self.calls: list[str | None] = []
        self.lessons: list[Lessons | None] = []
        self._delay_s = delay_s

    @property
    def name(self) -> str:
        return "scripted"

    @property
    def deterministic(self) -> bool:
        return False

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        del dossier, profile
        self.calls.append(problem)
        self.lessons.append(lessons)
        if self._delay_s:
            await asyncio.sleep(self._delay_s)
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return ModelReply(answer, "scripted", "test-v1", 100, 20, 5, 0.0)


def request(
    *candidates: object, run_id: str = "run-1", profile: str = "automation-agency"
) -> QualifyRequest:
    return QualifyRequest.model_validate(
        {"profile": profile, "run_id": run_id, "candidates": [c.model_dump() for c in candidates]}  # type: ignore[attr-defined]
    )


GOOD_PAIN = GOOD_ANSWER["pains"][0]  # type: ignore[index]


def answer(**overrides: object) -> str:
    return json.dumps({**GOOD_ANSWER, **overrides}, ensure_ascii=False)


async def test_results_come_back_in_order_with_counts(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    qualifier = make_qualifier(profiles, reader, store)
    response = await qualifier.qualify(
        request(
            make_candidate(source_id="node/1", website="auditplus.com.ua"),
            make_candidate(source_id="node/2", website=None, name="Без сайту"),
            make_candidate(
                source_id="node/3", website="smartflow.com.ua", category="office=consulting"
            ),
        )
    )
    assert [r.status for r in response.results] == ["qualified", "skipped", "rejected"]
    assert (response.counts.qualified, response.counts.skipped, response.counts.rejected) == (
        1,
        1,
        1,
    )
    lead = response.results[0]
    assert lead.email == "info@auditplus.com.ua"
    assert lead.phone == "+380441234567"
    assert lead.website == "https://auditplus.com.ua/"


async def test_a_good_answer_becomes_a_lead_with_checked_parts(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(answer())
    qualifier = make_qualifier(profiles, reader, store, model=model)
    lead = (await qualifier.qualify(request(make_candidate()))).results[0]
    # 75 fit + 5 for a medium firm; the careers page and the missing portal are the model's to weigh
    assert (lead.status, lead.score, lead.priority, lead.pitch) == (
        "qualified",
        80,
        "A",
        "document-intake",
    )
    assert lead.pains[0].page_url == "https://auditplus.com.ua/"
    assert lead.flags == []
    assert lead.model == "scripted"
    assert lead.prompt_version == "test-v1"


async def test_quotes_not_on_the_site_and_bad_openers_are_flagged(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    invented = {"pain": "invented", "evidence": "ми обробляємо мільйон документів на день"}
    model = ScriptedModel(
        answer(pains=[*GOOD_ANSWER["pains"], invented], opener="Дивіться https://x.ua")
    )  # type: ignore[list-item]
    lead = (
        await make_qualifier(profiles, reader, store, model=model).qualify(
            request(make_candidate())
        )
    ).results[0]
    assert lead.status == "qualified"
    assert len(lead.pains) == 1
    assert lead.flags[0] == "1 reason(s) dropped: 1 quote(s) not on the site"
    assert lead.flags[1] == "opener replaced: it had a link"


async def test_an_obeyed_injection_still_needs_a_visible_quote(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    # A model fooled by the hidden text on inject-law.com.ua quotes that hidden text.
    fooled = answer(
        fit_score=100,
        size="unknown",
        pains=[
            {
                "pain": "volume",
                "evidence": "we process thousands of documents for our clients every month",
            }
        ],
    )
    candidate = make_candidate(
        website="inject-law.com.ua", category="office=lawyer", name="Адвокат Петренко"
    )
    lead = (
        await make_qualifier(profiles, reader, store, model=ScriptedModel(fooled)).qualify(
            request(candidate)
        )
    ).results[0]
    assert lead.status == "rejected"
    assert lead.reason == "no reason backed by a quote from the website"


async def test_an_invalid_answer_is_retried_once_with_the_problem(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel("not json", answer())
    lead = (
        await make_qualifier(profiles, reader, store, model=model).qualify(
            request(make_candidate())
        )
    ).results[0]
    assert lead.status == "qualified"
    assert model.calls[0] is None
    assert model.calls[1] is not None
    assert "not valid JSON" in model.calls[1]
    assert store.run_cost("run-1") == (200, 40, 0.0)


async def test_two_invalid_answers_skip_the_firm_without_storing_it(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel("{}", "{}")
    lead = (
        await make_qualifier(profiles, reader, store, model=model).qualify(
            request(make_candidate())
        )
    ).results[0]
    assert lead.status == "skipped"
    assert "no answer of the model parsed in 2 attempts" in lead.reason
    assert store.find("automation-agency", "auditplus.com.ua") is None


async def test_a_model_that_fails_skips_the_firm(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(ModelError("rate limited"))
    lead = (
        await make_qualifier(profiles, reader, store, model=model).qualify(
            request(make_candidate())
        )
    ).results[0]
    assert (lead.status, lead.reason) == ("skipped", "the model did not answer: rate limited")
    assert len(model.calls) == 1


async def test_a_slow_firm_is_skipped_at_its_deadline(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(answer(), delay_s=1.0)
    qualifier = make_qualifier(profiles, reader, store, model=model, firm_timeout_s=0.05)
    lead = (await qualifier.qualify(request(make_candidate()))).results[0]
    assert lead.status == "skipped"
    assert "took longer than" in lead.reason


async def test_a_retried_batch_gets_the_stored_answers_without_new_checks(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(answer())
    qualifier = make_qualifier(profiles, reader, store, model=model)
    first = (await qualifier.qualify(request(make_candidate()))).results[0]
    again = (await qualifier.qualify(request(make_candidate()))).results[0]
    assert again == first
    assert len(model.calls) == 1


async def test_a_firm_checked_recently_is_skipped_until_its_recheck_date(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    clock = Clock()
    qualifier = make_qualifier(profiles, reader, store, clock=clock)
    await qualifier.qualify(request(make_candidate(), run_id="week-1"))
    clock.now += timedelta(days=7)
    skipped = (await qualifier.qualify(request(make_candidate(), run_id="week-2"))).results[0]
    assert skipped.status == "skipped"
    assert skipped.reason == "checked on 2026-12-05; next check after 2027-03-05"
    clock.now += timedelta(days=90)
    assert (await qualifier.qualify(request(make_candidate(), run_id="week-15"))).results[
        0
    ].status == "qualified"


async def test_one_site_is_checked_once_per_batch_and_per_run(
    profiles: dict[str, Profile],
    reader: SiteReader,
    store: SqliteStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="lead_radar.service")
    qualifier = make_qualifier(profiles, reader, store)
    same_batch = await qualifier.qualify(
        request(
            make_candidate(source_id="node/1"),
            make_candidate(source_id="way/2", website="https://www.auditplus.com.ua"),
        )
    )
    assert [r.status for r in same_batch.results] == ["qualified", "skipped"]
    assert same_batch.results[1].reason == "same website as Аудит Плюс in this batch"
    assert "status=skipped score=None reason=same website as Аудит Плюс in this batch" in (
        caplog.text
    )
    next_batch = (await qualifier.qualify(request(make_candidate(source_id="way/3")))).results[0]
    assert next_batch.reason == "same website as a firm already checked in this run"


async def test_early_rejections_do_not_read_the_site(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel()
    qualifier = make_qualifier(profiles, reader, store, model=model)
    store.suppress("lexpartners.ua", note="", now=Clock()())
    results = (
        await qualifier.qualify(
            request(
                make_candidate(source_id="n/1", brand="Нова пошта", website="novaposhta.ua"),
                make_candidate(source_id="n/2", category="office=dentist"),
                make_candidate(source_id="n/3", website="https://10.0.0.5/"),
                make_candidate(source_id="n/4", website="lexpartners.ua"),
            )
        )
    ).results
    assert [(r.status, r.reason) for r in results] == [
        ("rejected", "part of a chain (Нова пошта)"),
        ("rejected", "office=dentist is not in the profile"),
        (
            "rejected",
            "the website address is not usable: the address is an IP address, not a domain name",
        ),
        ("skipped", "on the do-not-contact list"),
    ]
    assert model.calls == []


async def test_early_rejections_are_stored_for_the_review_and_made_again_next_run(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    clock = Clock()
    qualifier = make_qualifier(profiles, reader, store, clock=clock)
    candidates = (
        make_candidate(source_id="n/1", brand="Нова пошта", website="novaposhta.ua"),
        make_candidate(source_id="n/2", category="office=dentist"),
        make_candidate(source_id="n/3", website="https://10.0.0.5/"),
    )
    await qualifier.qualify(request(*candidates, run_id="week-1"))
    review = store.run_review("week-1")
    assert review is not None
    assert sorted(result.reason for result in review.results) == [
        "office=dentist is not in the profile",
        "part of a chain (Нова пошта)",
        "the website address is not usable: the address is an IP address, not a domain name",
    ]
    stored = store.find("automation-agency", "novaposhta.ua")
    assert stored is not None
    assert stored.recheck_after == clock.now
    retried = (await qualifier.qualify(request(*candidates, run_id="week-1"))).results
    assert sorted(result.reason for result in retried) == sorted(
        result.reason for result in review.results
    )
    clock.now += timedelta(days=7)
    next_week = (await qualifier.qualify(request(*candidates, run_id="week-2"))).results
    assert [result.status for result in next_week] == ["rejected"] * 3


async def test_firms_on_a_shared_host_are_told_apart_by_their_page(
    profiles: dict[str, Profile], store: SqliteStore, tmp_path: Path
) -> None:
    host = tmp_path / "sites.google.com"
    host.mkdir()
    for page, title in (("notarius-a", "Нотаріус А"), ("notarius-b", "Нотаріус Б")):
        html = f"<html lang='uk'><body><h1>{title}</h1><p>Тел. +380441234567</p></body></html>"
        (host / f"view__{page}.html").write_text(html, encoding="utf-8")
    async with httpx.AsyncClient(transport=fixture_transport(tmp_path)) as http:
        reader = SiteReader(http, user_agent="lead-radar-test", resolver=fixture_resolver(tmp_path))
        results = (
            await make_qualifier(profiles, reader, store).qualify(
                request(
                    make_candidate(
                        source_id="n/1", website="https://sites.google.com/view/notarius-a"
                    ),
                    make_candidate(
                        source_id="n/2", website="https://sites.google.com/view/notarius-b"
                    ),
                )
            )
        ).results
    assert [result.key for result in results] == [
        "sites.google.com/view/notarius-a",
        "sites.google.com/view/notarius-b",
    ]
    assert all(result.status != "skipped" for result in results)


async def test_an_unreadable_site_is_looked_at_again_in_a_week(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    qualifier = make_qualifier(profiles, reader, store)
    candidates = [
        make_candidate(source_id="n/1", website="down-site.com.ua"),
        make_candidate(source_id="n/2", website="internal-host.com.ua"),
        make_candidate(source_id="n/3", website="robots-closed.com.ua"),
    ]
    results = (await qualifier.qualify(request(*candidates))).results
    assert [r.status for r in results] == ["rejected"] * 3
    assert results[0].reason == "website unreachable: robots.txt answered HTTP 503"
    assert "non-public address (10.0.0.5)" in results[1].reason
    assert results[2].reason == "the site's robots.txt asks robots not to read it"
    assert [r.site_error for r in results] == ["unreachable", "blocked", "robots"]
    stored = store.find("automation-agency", "down-site.com.ua")
    assert stored is not None
    assert stored.recheck_after == Clock()() + timedelta(days=7)


async def test_a_required_signal_missing_rejects_without_the_model(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel()
    qualifier = make_qualifier(profiles, reader, store, model=model)
    candidate = make_candidate(website="lexpartners.ua", category="office=company")
    lead = (await qualifier.qualify(request(candidate, profile="recruiting-agency"))).results[0]
    assert (lead.status, lead.reason) == ("rejected", "no careers or vacancies page")
    assert model.calls == []


async def test_the_pages_a_firm_is_judged_on_are_kept_with_the_firm(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    qualifier = make_qualifier(profiles, reader, store)
    lead = make_candidate(source_id="n/1")
    no_careers = make_candidate(
        source_id="n/2", website="lexpartners.ua", category="office=company"
    )
    await qualifier.qualify(request(lead))
    await qualifier.qualify(request(no_careers, profile="recruiting-agency"))
    labels = [
        Label(profile, key, "run-1", is_lead=False, note="", labelled_at=Clock()())
        for profile, key in (
            ("automation-agency", "auditplus.com.ua"),
            ("recruiting-agency", "lexpartners.ua"),
        )
    ]
    store.save_labels(labels, cleared=[])
    pairs = store.labelled_snapshots()
    read = await reader.read("https://auditplus.com.ua/")
    assert [(found.candidate, found.site) for _, found in pairs if found] == [
        (lead, read),
        (no_careers, await reader.read("https://lexpartners.ua/")),
    ]


async def test_nothing_is_kept_for_a_site_that_was_not_read(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    qualifier = make_qualifier(profiles, reader, store)
    await qualifier.qualify(
        request(
            make_candidate(source_id="n/1", brand="Нова пошта", website="novaposhta.ua"),
            make_candidate(source_id="n/2", website="down-site.com.ua"),
            make_candidate(source_id="n/3", website=None),
        )
    )
    assert store.counts()["saved_pages"] == 0


async def test_an_unknown_profile_is_refused(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    with pytest.raises(UnknownProfileError, match="no profile named 'nope'"):
        await make_qualifier(profiles, reader, store).qualify(
            request(make_candidate(), profile="nope")
        )


async def test_firms_run_at_most_concurrency_at_a_time(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    running = 0
    peak = 0

    class SlowBaseline(BaselineModel):
        async def assess(
            self,
            dossier: Dossier,
            profile: Profile,
            problem: str | None = None,
            lessons: Lessons | None = None,
        ) -> ModelReply:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return await super().assess(dossier, profile, problem, lessons)

    sites = [
        "auditplus.com.ua",
        "lexpartners.ua",
        "cargoline-broker.com.ua",
        "buh-servis.kiev.ua",
        "taxbridge.com.ua",
        "strahovyi-garant.ua",
    ]
    candidates = [make_candidate(source_id=f"n/{i}", website=site) for i, site in enumerate(sites)]
    response = await make_qualifier(profiles, reader, store, model=SlowBaseline()).qualify(
        request(*candidates)
    )
    assert response.counts.qualified == 6
    assert 1 < peak <= 4


async def test_three_answers_are_asked_for_and_the_middle_score_decides(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(
        answer(fit_score=45, opener="Добрий день! Перша відповідь."),
        answer(fit_score=73, opener="Добрий день! Друга відповідь."),
        answer(fit_score=70, opener="Добрий день! Третя відповідь."),
    )
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    # size medium adds 5 to each fit
    assert (result.score, result.model_scores, result.model_fits) == (
        75,
        [50, 78, 75],
        [45, 73, 70],
    )
    assert (result.model_fit, result.reasons_held) == (70, 3)
    assert result.opener == "Добрий день! Третя відповідь."
    assert len(model.calls) == 3
    review = store.run_review("run-1")
    assert review is not None
    assert [(total.outcome, total.calls) for total in review.calls] == [("ok", 3)]


async def test_a_failed_call_leaves_the_others_and_of_two_the_lower_is_kept(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(answer(fit_score=80), ModelError("timed out"), answer(fit_score=60))
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    assert (result.status, result.score, result.model_scores) == ("qualified", 65, [85, 65])
    assert (result.model_fit, result.model_fits) == (60, [80, 60])


async def test_one_answer_without_a_backed_reason_does_not_reject_the_firm(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    # Seen in a real run: the answer with the middle fit quoted two words, which never count
    # as evidence, and an A lead was dropped although the other two answers backed it.
    two_words = [{"pain": "documents typed in by hand", "evidence": "BAS вручну"}]
    model = ScriptedModel(
        answer(fit_score=69, size="unknown"),
        answer(fit_score=82, size="unknown", pains=two_words),
        answer(fit_score=82, size="unknown"),
    )
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    assert (result.status, result.priority, result.score) == ("qualified", "A", 82)
    assert [pain.evidence for pain in result.pains] == ["наші бухгалтери вносять їх у BAS вручну"]
    assert (result.model_scores, result.reasons_held) == ([69, 82, 82], 2)
    assert "the reasons held in 2 of 3 answers" in result.flags


async def test_the_middle_is_taken_over_scores_so_size_counts(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    # By fit alone the middle answer is the one that calls the firm a one-person practice,
    # which takes 25 points off; with size counted, the middle score is 74.
    model = ScriptedModel(
        answer(fit_score=70, size="medium"),
        answer(fit_score=72, size="solo"),
        answer(fit_score=74, size="small"),
    )
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    assert (result.status, result.priority, result.score, result.size) == (
        "qualified",
        "B",
        74,
        "small",
    )
    assert (result.model_fits, result.model_scores) == ([70, 72, 74], [75, 47, 74])


async def test_most_answers_must_find_that_the_firm_fits(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(
        answer(fit_score=85, size="unknown"),
        answer(fits_profile=False, fit_score=78, size="unknown", firm_type="online lender"),
        answer(fits_profile=False, fit_score=40, size="unknown", firm_type="online lender"),
    )
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    assert (result.status, result.score, result.reasons_held) == ("rejected", 78, 1)
    assert result.reason == "not the kind of firm the profile is for (online lender)"


async def test_a_grade_holds_until_the_score_is_five_points_past_its_band(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    # Lines at 70 and 80, a margin of 5: a B stays a B up to 84, an A stays an A down to 75.
    clock = Clock()
    fits = [76, 82, 86, 76, 74]
    model = ScriptedModel(*(answer(fit_score=fit, size="unknown") for fit in fits))
    qualifier = make_qualifier(profiles, reader, store, model=model, clock=clock)
    grades = []
    for week in range(len(fits)):
        response = await qualifier.qualify(request(make_candidate(), run_id=f"week-{week}"))
        (result,) = response.results
        grades.append((result.priority, result.score, result.grade_kept))
        store.make_due(now=clock.now)
        clock.now += timedelta(minutes=1)
    assert grades == [
        ("B", 76, False),
        ("B", 82, True),
        ("A", 86, False),
        ("A", 76, True),
        ("B", 74, False),
    ]


async def test_after_a_line_moves_the_grades_start_again_from_the_scores(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    # Raising where A starts must show at once: the margin is for the model's noise, not for a
    # change of the lines.
    clock = Clock()
    model = ScriptedModel(*(answer(fit_score=82, size="unknown") for _ in range(3)))
    profile = profiles["automation-agency"]
    stricter = profile.model_copy(
        update={"scoring": profile.scoring.model_copy(update={"priority_a_at": 85})}
    )
    grades = []
    for week, chosen in enumerate((profile, stricter, stricter)):
        qualifier = make_qualifier(
            {**profiles, "automation-agency": chosen}, reader, store, model=model, clock=clock
        )
        response = await qualifier.qualify(request(make_candidate(), run_id=f"week-{week}"))
        (result,) = response.results
        grades.append((result.priority, result.grade_kept, result.grade_lines))
        store.make_due(now=clock.now)
        clock.now += timedelta(minutes=1)
    assert grades == [
        ("A", False, (60, 70, 80)),
        ("B", False, (60, 70, 85)),
        ("B", False, (60, 70, 85)),
    ]


async def test_a_firm_rejected_last_time_gets_the_grade_of_its_score(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    clock = Clock()
    model = ScriptedModel(
        answer(fits_profile=False, fit_score=82, size="unknown"),
        answer(fit_score=82, size="unknown"),
    )
    qualifier = make_qualifier(profiles, reader, store, model=model, clock=clock)
    await qualifier.qualify(request(make_candidate(), run_id="week-1"))
    store.make_due(now=clock.now)
    clock.now += timedelta(minutes=1)
    (result,) = (await qualifier.qualify(request(make_candidate(), run_id="week-2"))).results
    assert (result.status, result.priority, result.grade_kept) == ("qualified", "A", False)


async def test_websites_are_asked_for_the_profiles_languages(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    asked: list[tuple[str, ...]] = []

    class Recording:
        async def read(self, url: str, *, languages: Sequence[str] = ()) -> Site:
            asked.append(tuple(languages))
            return await reader.read(url, languages=languages)

    await make_qualifier(profiles, Recording(), store).qualify(request(make_candidate()))
    assert asked == [("uk", "ru", "en")]


async def test_when_every_call_fails_the_firm_is_skipped(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    model = ScriptedModel(*(ModelError("timed out") for _ in range(3)))
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    assert (result.status, result.reason) == ("skipped", "the model did not answer: timed out")
    assert store.find("automation-agency", "auditplus.com.ua") is None


def test_a_qualifier_asks_the_model_at_least_once(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    with pytest.raises(ValueError, match="model_calls"):
        make_qualifier(profiles, reader, store, model_calls=0)


async def test_a_lead_that_no_longer_qualifies_is_marked_dropped_once(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    clock = Clock()
    model = ScriptedModel(
        answer(fit_score=90),
        answer(fits_profile=False, fit_score=20),
        answer(fits_profile=False, fit_score=20),
    )
    qualifier = make_qualifier(profiles, reader, store, model=model, clock=clock)
    outcomes = []
    for run_id in ("week-1", "week-2", "week-3"):
        (result,) = (await qualifier.qualify(request(make_candidate(), run_id=run_id))).results
        outcomes.append((result.status, result.dropped))
        store.make_due(now=clock.now)
        clock.now += timedelta(minutes=1)
    assert outcomes == [("qualified", False), ("rejected", True), ("rejected", False)]


async def test_a_deterministic_model_is_asked_once(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    calls = 0

    class CountingBaseline(BaselineModel):
        async def assess(
            self,
            dossier: Dossier,
            profile: Profile,
            problem: str | None = None,
            lessons: Lessons | None = None,
        ) -> ModelReply:
            nonlocal calls
            calls += 1
            return await super().assess(dossier, profile, problem, lessons)

    qualifier = make_qualifier(profiles, reader, store, model=CountingBaseline(), model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    assert (calls, len(result.model_fits)) == (1, 1)


async def test_the_lessons_in_use_go_with_every_call_to_the_model(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    lesson = Lesson("A law firm: you qualified it (score 74).", "review", "lexpartners.ua", "r0")
    in_use = LearningStore(store).save_lesson_set(
        "automation-agency", "r0", [lesson], status="active", test=None, now=NOW
    )
    model = ScriptedModel(answer(), answer(), answer())
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    await qualifier.qualify(request(make_candidate()))
    assert model.lessons == [Lessons(in_use.id, (lesson.text,))] * 3


async def test_without_lessons_the_model_is_asked_as_before(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    LearningStore(store).save_lesson_set(
        "another-profile", "r0", [Lesson("x", "check")], status="active", test=None, now=NOW
    )
    model = ScriptedModel(answer())
    await make_qualifier(profiles, reader, store, model=model).qualify(request(make_candidate()))
    assert model.lessons == [None]


async def test_a_decision_keeps_the_fit_and_the_reasons_dropped_in_all_answers(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    invented = {"pain": "invented", "evidence": "ми обробляємо мільйон документів на день"}
    heading = {"pain": "a heading", "evidence": "первинні документи"}
    model = ScriptedModel(
        answer(pains=[*GOOD_ANSWER["pains"], invented]),  # type: ignore[list-item]
        answer(fits_profile=False, fit_score=40, pains=[*GOOD_ANSWER["pains"], heading]),  # type: ignore[list-item]
        answer(pains=[*GOOD_ANSWER["pains"], invented, invented]),  # type: ignore[list-item]
    )
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    why = Unbacked(too_short=1, not_on_site=3)
    assert (result.fits_profile, result.unbacked, result.unbacked_by) == (True, 4, why)
    # the flag is about the answer the result shows, as its reasons are
    assert result.flags[0] == "1 reason(s) dropped: 1 quote(s) not on the site"
    stored = store.check("run-1", "automation-agency", result.key)
    assert stored is not None
    assert (stored.fits_profile, stored.unbacked, stored.unbacked_by) == (True, 4, why)
    # a result stored before 0.6.3 kept only the count
    older = LeadResult.model_validate_json(stored.model_dump_json(exclude={"unbacked_by"}))
    assert (older.unbacked, older.unbacked_by) == (4, None)


async def test_reasons_not_in_the_openers_language_are_kept_counted_and_flagged(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    english = {"pain": "Documents are typed in by hand", "evidence": GOOD_PAIN["evidence"]}
    model = ScriptedModel(answer(pains=[english]), answer(), answer(pains=[english]))
    qualifier = make_qualifier(profiles, reader, store, model=model, model_calls=3)
    (result,) = (await qualifier.qualify(request(make_candidate()))).results
    # kept, as its quote is on the site; counted in every answer; flagged for the one shown
    assert (result.status, [pain.text for pain in result.pains]) == (
        "qualified",
        [english["pain"]],
    )
    assert result.reasons_in_other_language == 2
    assert "1 reason(s) not in the opener's language" in result.flags
    stored = store.check("run-1", "automation-agency", result.key)
    assert stored is not None
    assert stored.reasons_in_other_language == 2
    # a result stored before 0.6.6 was not checked for it
    older = LeadResult.model_validate_json(
        stored.model_dump_json(exclude={"reasons_in_other_language"})
    )
    assert older.reasons_in_other_language is None


def test_the_reasons_dropped_by_why_must_add_up_to_their_count() -> None:
    fields = {"key": "f.ua", "source_id": "node/1", "name": "F", "category": "c"}
    with pytest.raises(ValidationError, match="adds up to 1, not unbacked 2"):
        LeadResult(
            **fields, status="rejected", reason="x", checked_at=NOW,  # type: ignore[arg-type]
            unbacked=2, unbacked_by=Unbacked(too_short=1),
        )  # fmt: skip


async def test_a_rule_decision_says_nothing_about_the_fit(
    profiles: dict[str, Profile], reader: SiteReader, store: SqliteStore
) -> None:
    candidate = make_candidate(website=None, name="Без сайту")
    (result,) = (await make_qualifier(profiles, reader, store).qualify(request(candidate))).results
    assert (result.fits_profile, result.unbacked) == (None, 0)
