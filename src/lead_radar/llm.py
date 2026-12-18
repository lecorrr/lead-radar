"""The models that assess a firm, all with one method: assess(dossier, profile, problem) returns
the raw answer text with its token counts, time and cost.

- OpenAIModel: the Responses API with a strict JSON schema; responses are not stored at OpenAI.
- OllamaModel: a local model in Ollama, its output held to the same schema by the server.
- BaselineModel: rules and no model. It is the baseline a model has to beat in the eval, and the
  stand-in that lets tests and demos run without a model.
"""

from __future__ import annotations

import json
import re
import time

import httpx
import openai
from openai import AsyncOpenAI, omit
from openai.types.shared import ReasoningEffort
from openai.types.shared_params import Reasoning

from lead_radar.contracts import (
    Dossier,
    Lessons,
    ModelError,
    ModelReply,
    PageText,
    Pitch,
    Profile,
    describe_error,
)
from lead_radar.qualify import (
    build_answer_schema,
    build_messages,
    opener_language,
    prompt_version,
)

# USD per million tokens (input, output), standard tier, checked on 2026-12-17 against
# https://developers.openai.com/api/docs/pricing. A model that is not listed gets no cost.
OPENAI_PRICES: dict[str, tuple[float, float]] = {
    "gpt-6-luna": (0.10, 0.50),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6.3-astra": (8.00, 40.00),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.4-mini": (0.75, 4.50),
}


def openai_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float | None:
    price = OPENAI_PRICES.get(model)
    if price is None:
        return None
    return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000


class OpenAIModel:
    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        *,
        reasoning_effort: ReasoningEffort,
        max_output_tokens: int,
    ) -> None:
        self._client = client
        self._model = model
        self._reasoning = Reasoning(effort=reasoning_effort) if reasoning_effort else None
        self._max_output_tokens = max_output_tokens

    @property
    def name(self) -> str:
        return f"openai:{self._model}"

    @property
    def deterministic(self) -> bool:
        return False  # its answers to the same prompt vary, so they are asked for more than once

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        system, user = build_messages(dossier, profile, problem, lessons)
        started = time.perf_counter()
        try:
            response = await self._client.responses.create(
                model=self._model,
                instructions=system,
                input=user,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": "assessment",
                        "schema": build_answer_schema(profile),
                        "strict": True,
                    }
                },
                reasoning=self._reasoning if self._reasoning is not None else omit,
                max_output_tokens=self._max_output_tokens,
                store=False,
            )
        except openai.OpenAIError as error:
            raise ModelError(f"{self.name}: {describe_error(error)}") from error
        duration_ms = round((time.perf_counter() - started) * 1000)
        if response.status == "incomplete":
            details = response.incomplete_details
            reason = details.reason if details is not None else "unknown reason"
            raise ModelError(f"{self.name}: the answer stopped early ({reason})")
        text = response.output_text
        if not text.strip():
            raise ModelError(f"{self.name}: the answer is empty (refused or no text)")
        usage = response.usage
        input_tokens = usage.input_tokens if usage is not None else 0
        output_tokens = usage.output_tokens if usage is not None else 0
        return ModelReply(
            text=text,
            model=self.name,
            prompt_version=prompt_version(lessons),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            duration_ms=duration_ms,
            cost_usd=openai_cost_usd(self._model, input_tokens, output_tokens),
        )


class OllamaModel:
    def __init__(self, http: httpx.AsyncClient, model: str, *, num_ctx: int) -> None:
        self._http = http
        self._model = model
        self._num_ctx = num_ctx

    @property
    def name(self) -> str:
        return f"ollama:{self._model}"

    @property
    def deterministic(self) -> bool:
        return True  # temperature 0: the same prompt gets the same answer

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        system, user = build_messages(dossier, profile, problem, lessons)
        body = {
            "model": self._model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "format": build_answer_schema(profile),
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "num_ctx": self._num_ctx},
        }
        try:
            response = await self._http.post("/api/chat", json=body)
        except httpx.HTTPError as error:
            raise ModelError(f"{self.name}: {describe_error(error)}") from error
        if response.status_code != 200:
            raise ModelError(f"{self.name}: HTTP {response.status_code}: {response.text[:300]}")
        try:
            data = response.json()
        except ValueError as error:
            raise ModelError(f"{self.name}: the answer is not JSON") from error
        content = (data.get("message") or {}).get("content") if isinstance(data, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ModelError(f"{self.name}: the answer is empty")
        return ModelReply(
            text=content,
            model=self.name,
            prompt_version=prompt_version(lessons),
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
            duration_ms=round(int(data.get("total_duration") or 0) / 1_000_000),
            cost_usd=0.0,
        )

    async def check(self) -> str:
        """Says whether Ollama answers and has the model, for `lead-radar doctor`."""
        try:
            response = await self._http.get("/api/tags")
            response.raise_for_status()
            names = {model.get("name") for model in response.json().get("models", [])}
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            raise ModelError(f"Ollama at {self._http.base_url}: {describe_error(error)}") from error
        wanted = self._model if ":" in self._model else f"{self._model}:latest"
        if wanted not in names:
            raise ModelError(f"Ollama has no {self._model}; run `ollama pull {self._model}`")
        return f"Ollama has {self._model}"


# --- the rules baseline ---------------------------------------------------------------------

BASELINE_VERSION = "rules-v1"
_SENTENCE_END = re.compile(r"\n+|(?<=[.!?\u2026])\s+")  # a sentence end, or a block end
# A one-person practice is a small budget; these phrases say so on Ukrainian and English sites.
# The rules weigh the facts the model is shown in its prompt: a careers page and no client portal
# make a firm a likelier buyer. The score adds nothing for them again (see qualify.score_firm).
_CAREERS_PAGE_WEIGHT = 10
_NO_CLIENT_PORTAL_WEIGHT = 5
# The rules' one reason, in the opener's language: the reasons follow the opener's language,
# which the code checks.
_BASELINE_REASONS = {
    "uk": "на сайті описано цю роботу",
    "ru": "на сайте описана эта работа",
    "en": "the site describes this work",
}
_SOLO_PHRASES = (
    "приватний нотаріус", "приватна нотаріальна", "фізична особа-підприємець",
    "самозайнят", "працюю самостійно", "sole practitioner", "solo practice",
)  # fmt: skip


class BaselineModel:
    """Rules instead of a model: a pitch wins by keyword hits, reasons are sentences of the site
    that contain them, and the opener is the profile's stock text."""

    @property
    def name(self) -> str:
        return f"baseline:{BASELINE_VERSION}"

    @property
    def deterministic(self) -> bool:
        return True

    async def assess(
        self,
        dossier: Dossier,
        profile: Profile,
        problem: str | None = None,
        lessons: Lessons | None = None,
    ) -> ModelReply:
        del problem, lessons  # the rules always answer in the schema, and learn nothing
        sentences = _sentences(dossier.texts)
        lowered = " ".join(text.text for text in dossier.texts).casefold()
        pitch, evidence = _best_pitch(profile.pitches, sentences)
        excluded = any(word.casefold() in lowered for word in profile.exclude_keywords)
        hits = len(evidence)
        language = dossier.signals.language or "en"
        opener = opener_language(language, profile)
        reason = _BASELINE_REASONS.get(opener, _BASELINE_REASONS["en"])
        answer = {
            "firm_type": dossier.category_label,
            "fits_profile": not excluded,
            "fit_score": 15 if excluded else min(100, 45 + 12 * hits + _signal_weight(dossier)),
            "size": "solo" if any(phrase in lowered for phrase in _SOLO_PHRASES) else "unknown",
            "pains": [{"pain": reason, "evidence": sentence} for sentence in evidence]
            if pitch is not None
            else [],
            "pitch": pitch.id if pitch is not None else "none",
            "opener": profile.opener_fallback[opener].format(name=dossier.candidate.name),
            "language": language if re.fullmatch(r"[a-z]{2}", language) else "en",
        }
        return ModelReply(
            text=json.dumps(answer, ensure_ascii=False),
            model=self.name,
            prompt_version=BASELINE_VERSION,
            input_tokens=0,
            output_tokens=0,
            duration_ms=0,
            cost_usd=0.0,
        )


def _signal_weight(dossier: Dossier) -> int:
    signals = dossier.signals
    weight = _CAREERS_PAGE_WEIGHT if signals.has_careers_page else 0
    return weight + (0 if signals.has_client_portal else _NO_CLIENT_PORTAL_WEIGHT)


def _sentences(texts: tuple[PageText, ...]) -> list[str]:
    found: list[str] = []
    for text in texts:
        for sentence in _SENTENCE_END.split(text.text):
            words = len(sentence.split())
            if 4 <= words <= 30 and sentence not in found:
                found.append(sentence)
    return found


def _best_pitch(pitches: tuple[Pitch, ...], sentences: list[str]) -> tuple[Pitch | None, list[str]]:
    """The pitch whose keywords appear in the most sentences, with up to three of them."""
    best: Pitch | None = None
    best_evidence: list[str] = []
    for pitch in pitches:
        words = [keyword.casefold() for keyword in pitch.keywords]
        evidence = [s for s in sentences if any(word in s.casefold() for word in words)][:3]
        if len(evidence) > len(best_evidence):
            best, best_evidence = pitch, evidence
    return best, best_evidence
