from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import httpx
import openai
import pytest
from openai import AsyncOpenAI

from lead_radar.contracts import (
    Dossier,
    Lessons,
    ModelError,
    PageText,
    Profile,
    Signals,
    Unbacked,
    describe_error,
)
from lead_radar.letters import language_of
from lead_radar.llm import BaselineModel, OllamaModel, OpenAIModel, openai_cost_usd
from lead_radar.qualify import PROMPT_VERSION, parse_answer
from lead_radar.quotes import ground_pains
from tests.conftest import make_candidate

ANSWER = {
    "firm_type": "accounting firm",
    "fits_profile": True,
    "fit_score": 82,
    "size": "medium",
    "pains": [{"pain": "manual entry", "evidence": "бухгалтери вносять їх у BAS вручну"}],
    "pitch": "document-intake",
    "opener": "Добрий день!",
    "language": "uk",
}


def dossier(
    text: str = "Клієнти надсилають документи, а бухгалтери вносять їх у BAS вручну.",
) -> Dossier:
    signals = Signals(
        pages_read=1, language="uk", title=None, generic_emails=(), phones=(),
        has_contact_form=True, has_client_portal=False, has_careers_page=False,
        has_chat_widget=False, has_english_version=False,
    )  # fmt: skip
    return Dossier(
        candidate=make_candidate(),
        category_label="accounting firm",
        site_url="https://auditplus.com.ua/",
        texts=(PageText("https://auditplus.com.ua/", text),),
        signals=signals,
    )


def response_json(
    text: str, *, status: str = "completed", content_type: str = "output_text"
) -> dict[str, Any]:
    content: dict[str, Any] = {"type": content_type, "annotations": []}
    content["text" if content_type == "output_text" else "refusal"] = text
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1_764_900_000,
        "status": status,
        "model": "gpt-6-luna",
        "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "status": "completed",
                "role": "assistant",
                "content": [content],
            }
        ],
        "usage": {
            "input_tokens": 1000,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 200,
            "output_tokens_details": {"reasoning_tokens": 40},
            "total_tokens": 1200,
        },
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }


def openai_model(
    handler: Callable[[httpx.Request], httpx.Response], effort: str | None = "low"
) -> OpenAIModel:
    client = AsyncOpenAI(
        api_key="test-key",
        base_url="https://openai.test/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        max_retries=0,
    )
    return OpenAIModel(client, "gpt-6-luna", reasoning_effort=effort, max_output_tokens=2000)  # type: ignore[arg-type]


async def test_openai_asks_for_the_strict_schema_and_reports_tokens_and_cost(
    profile: Profile,
) -> None:
    sent: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=response_json(json.dumps(ANSWER, ensure_ascii=False)))

    reply = await openai_model(handle).assess(dossier(), profile)
    body = sent[0]
    assert body["text"]["format"]["type"] == "json_schema"
    assert body["text"]["format"]["strict"] is True
    assert body["store"] is False
    assert body["reasoning"] == {"effort": "low"}
    assert "<website>" in body["input"]
    assert parse_answer(reply.text).fit_score == 82
    assert (reply.input_tokens, reply.output_tokens) == (1000, 200)
    assert reply.cost_usd == pytest.approx(0.0002)
    assert reply.prompt_version == PROMPT_VERSION
    assert reply.model == "openai:gpt-6-luna"


async def test_openai_without_reasoning_effort_sends_none(profile: Profile) -> None:
    sent: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=response_json(json.dumps(ANSWER)))

    await openai_model(handle, effort=None).assess(dossier(), profile)
    assert "reasoning" not in sent[0]


@pytest.mark.parametrize(
    ("response", "problem"),
    [
        (httpx.Response(500, json={"error": {"message": "boom"}}), "InternalServerError"),
        (httpx.Response(401, json={"error": {"message": "bad key"}}), "AuthenticationError"),
        (httpx.Response(200, json=response_json("{}", status="incomplete")), "stopped early"),
        (httpx.Response(200, json=response_json("no", content_type="refusal")), "empty"),
    ],
)
async def test_openai_failures_are_model_errors(
    profile: Profile, response: httpx.Response, problem: str
) -> None:
    model = openai_model(lambda request: response)
    with pytest.raises(ModelError, match=problem):
        await model.assess(dossier(), profile)


async def test_openai_connection_failures_name_the_cause(profile: Profile) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno -3] Temporary failure in name resolution", request=request)

    with pytest.raises(
        ModelError, match=r"Connection error\.; caused by ConnectError: .*name resolution"
    ):
        await openai_model(unreachable).assess(dossier(), profile)


def test_describe_error_skips_causes_that_repeat_their_wrapper() -> None:
    low = OSError("[Errno 111] Connection refused")
    middle = httpx.ConnectError("[Errno 111] Connection refused")
    middle.__cause__ = low
    top = openai.APIConnectionError(request=httpx.Request("GET", "https://api.openai.test"))
    top.__cause__ = middle
    assert describe_error(top) == (
        "APIConnectionError: Connection error.; "
        "caused by ConnectError: [Errno 111] Connection refused"
    )


def test_describe_error_ends_on_a_loop_and_names_an_empty_error() -> None:
    first = ValueError()
    second = KeyError("missing")
    first.__cause__ = second
    second.__cause__ = first
    assert describe_error(first) == "ValueError; caused by KeyError: 'missing'"


def test_cost_is_known_only_for_listed_models() -> None:
    assert openai_cost_usd("gpt-5.4-mini", 1_000_000, 0) == pytest.approx(0.75)
    assert openai_cost_usd("gpt-unknown", 10, 10) is None


async def test_ollama_holds_the_answer_to_the_schema(profile: Profile) -> None:
    sent: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = {
            "message": {"content": json.dumps(ANSWER)},
            "prompt_eval_count": 900,
            "eval_count": 150,
            "total_duration": 2_500_000_000,
        }
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(handle)
    ) as http:
        reply = await OllamaModel(http, "gemma4:12b", num_ctx=12288).assess(dossier(), profile)
    assert sent[0]["format"]["properties"]["pitch"]["enum"][-1] == "none"
    assert sent[0]["think"] is False
    assert sent[0]["options"] == {"temperature": 0, "num_ctx": 12288}
    assert (reply.input_tokens, reply.output_tokens, reply.duration_ms, reply.cost_usd) == (
        900,
        150,
        2500,
        0.0,
    )


@pytest.mark.parametrize(
    ("response", "problem"),
    [
        (httpx.Response(500, text="model not loaded"), "HTTP 500"),
        (httpx.Response(200, text="not json"), "not JSON"),
        (httpx.Response(200, json={"message": {"content": "  "}}), "empty"),
    ],
)
async def test_ollama_failures_are_model_errors(
    profile: Profile, response: httpx.Response, problem: str
) -> None:
    async with httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(lambda r: response)
    ) as http:
        with pytest.raises(ModelError, match=problem):
            await OllamaModel(http, "gemma4:12b", num_ctx=4096).assess(dossier(), profile)


async def test_ollama_check_names_a_missing_model() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "llama3:latest"}]})

    async with httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(handle)
    ) as http:
        with pytest.raises(ModelError, match="ollama pull gemma4:12b"):
            await OllamaModel(http, "gemma4:12b", num_ctx=4096).check()


async def test_baseline_answers_in_the_schema_with_quotes_from_the_site(profile: Profile) -> None:
    text = (
        "Щомісяця ми обробляємо тисячі первинних документів.\n"
        "Клієнти надсилають рахунки на пошту.\nКонтакти"
    )
    reply = await BaselineModel().assess(dossier(text), profile)
    answer = parse_answer(reply.text)
    kept, dropped = ground_pains(answer.pains, dossier(text).texts)
    assert answer.pitch == "document-intake"
    assert answer.fits_profile is True
    assert len(kept) == 2
    assert dropped == Unbacked()
    assert answer.fit_score == 74  # 45 + 12 per quoted sentence + 5 for no client portal


@pytest.mark.parametrize(
    ("language", "written_in"),
    [("uk", "Ukrainian"), ("ru", "Russian"), ("en", "English"), ("de", "English")],
)
async def test_the_baseline_writes_its_reasons_in_the_openers_language(
    profile: Profile, language: str, written_in: str
) -> None:
    site = dossier()
    site = replace(site, signals=site.signals.model_copy(update={"language": language}))
    answer = parse_answer((await BaselineModel().assess(site, profile)).text)
    assert answer.pains
    assert {language_of(pain.pain) for pain in answer.pains} == {written_in}


@pytest.mark.parametrize(
    ("careers_page", "client_portal", "weight"),
    [(False, True, 0), (False, False, 5), (True, True, 10), (True, False, 15)],
)
async def test_baseline_weighs_the_facts_the_model_is_shown(
    profile: Profile, careers_page: bool, client_portal: bool, weight: int
) -> None:
    text = "Щомісяця ми обробляємо тисячі первинних документів."
    plain = dossier(text)
    signals = plain.signals.model_copy(
        update={"has_careers_page": careers_page, "has_client_portal": client_portal}
    )
    reply = await BaselineModel().assess(replace(plain, signals=signals), profile)
    assert parse_answer(reply.text).fit_score == 45 + 12 + weight


async def test_baseline_rejects_what_the_profile_excludes(profile: Profile) -> None:
    text = "Розробка програмного забезпечення та впровадження документообігу для бізнесу."
    answer = parse_answer((await BaselineModel().assess(dossier(text), profile)).text)
    assert answer.fits_profile is False


async def test_only_the_openai_model_varies_and_is_asked_more_than_once() -> None:
    async with httpx.AsyncClient() as http:
        ollama = OllamaModel(http, "gemma4:12b", num_ctx=4096)
        never_called = openai_model(lambda request: httpx.Response(500))
        assert (never_called.deterministic, ollama.deterministic) == (False, True)
    assert BaselineModel().deterministic is True


async def test_openai_and_ollama_show_the_lessons_and_name_them_in_the_version(
    profile: Profile,
) -> None:
    lessons = Lessons(7, ("A law firm: you qualified it (score 74).",))
    sent: list[dict[str, Any]] = []

    def handle_openai(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=response_json(json.dumps(ANSWER)))

    def handle_ollama(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": json.dumps(ANSWER)}})

    by_openai = await openai_model(handle_openai).assess(dossier(), profile, lessons=lessons)
    async with httpx.AsyncClient(
        base_url="http://ollama.test", transport=httpx.MockTransport(handle_ollama)
    ) as http:
        by_ollama = await OllamaModel(http, "gemma4:12b", num_ctx=8192).assess(
            dossier(), profile, lessons=lessons
        )
    assert (by_openai.prompt_version, by_ollama.prompt_version) == ("qualify-v2+L7",) * 2
    assert lessons.items[0] in sent[0]["instructions"]
    assert lessons.items[0] in sent[1]["messages"][0]["content"]


async def test_the_rules_baseline_is_not_taught(profile: Profile) -> None:
    lessons = Lessons(7, ("A law firm: you qualified it (score 74).",))
    taught = await BaselineModel().assess(dossier(), profile, lessons=lessons)
    plain = await BaselineModel().assess(dossier(), profile)
    assert (taught.text, taught.prompt_version) == (plain.text, plain.prompt_version)


def test_the_reviewer_models_have_prices() -> None:
    assert openai_cost_usd("gpt-6.2-sol", 1_000_000, 100_000) == pytest.approx(3.0)
