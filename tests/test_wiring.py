"""Which reviewer the learning step gets, and what `doctor` says about it."""

from __future__ import annotations

from contextlib import AsyncExitStack

import pytest
from pydantic import SecretStr

from lead_radar.config import ConfigError, ReviewerKind, Settings
from lead_radar.llm import BaselineModel, OpenAIModel
from lead_radar.wiring import doctor, open_learner, open_reviewer, reviewer_kind

pytestmark = pytest.mark.usefixtures("isolated")
KEY = SecretStr("sk-test")


@pytest.mark.parametrize(
    ("setting", "key", "kind"),
    [("auto", KEY, "openai"), ("auto", None, "off"), ("openai", None, "openai"),
     ("baseline", KEY, "baseline"), ("off", KEY, "off")],
)  # fmt: skip
def test_auto_means_openai_when_its_key_is_set(
    setting: ReviewerKind, key: SecretStr | None, kind: str
) -> None:
    assert reviewer_kind(Settings(reviewer=setting, openai_api_key=key)) == kind


async def test_the_reviewer_is_the_stronger_openai_model_with_its_own_limits() -> None:
    settings = Settings(reviewer="auto", openai_api_key=KEY)
    async with AsyncExitStack() as stack:
        reviewer = await open_reviewer(settings, stack)
        assert isinstance(reviewer, OpenAIModel)
        assert reviewer.name == "openai:gpt-6.2-sol"
        assert isinstance(await open_reviewer(Settings(reviewer="baseline"), stack), BaselineModel)
        assert await open_reviewer(Settings(reviewer="off", openai_api_key=KEY), stack) is None


async def test_an_openai_reviewer_without_a_key_says_how_to_go_on() -> None:
    async with AsyncExitStack() as stack:
        with pytest.raises(ConfigError, match="LEAD_RADAR_REVIEWER=off"):
            await open_reviewer(Settings(reviewer="openai"), stack)


async def test_a_learner_opens_with_the_runs_model_and_the_reviewer() -> None:
    async with open_learner(Settings(model="baseline", reviewer="baseline")) as learner:
        assert learner.reviewer_name == "baseline:rules-v1"
    async with open_learner(Settings(model="baseline")) as learner:
        assert learner.reviewer_name is None


async def test_doctor_names_the_reviewer_and_the_lessons_in_use() -> None:
    checks = await doctor(Settings(model="baseline"))
    assert (True, "reviewer: off") in checks
    assert (True, "lessons: none in use yet") in checks
    without_key = await doctor(Settings(model="baseline", reviewer="openai"))
    assert (False, "reviewer: needs OPENAI_API_KEY; or set LEAD_RADAR_REVIEWER=off") in without_key
