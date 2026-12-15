import os
import random

import pytest

from swiftarena.annotate.annotators import RunContext, Score
from swiftarena.annotate.judges import CodeJudge, code_judge
from swiftarena.annotate.testing import assert_deterministic
from swiftarena.components import ComponentSpec, build
from swiftarena.types import Item, Output


class Answer(Item):
    text: str


ITEMS = [Answer(id=str(n), text=f"answer {n}") for n in range(5)]


@code_judge(version="1")
def longer_than(item: Answer, *, words: int = 1) -> Score:
    count = len(item.text.split())
    return Score(value=float(count > words), reason=f"{count} words")


@code_judge(version="1")
def coin_flip(item: Answer) -> Score:
    return Score(value=random.random(), reason="random")


@code_judge(version="1", run_in="process")
def worker_pid(item: Answer) -> Score:
    return Score(value=1.0, reason=str(os.getpid()))


def plain_function(item: Answer) -> Score:
    return Score(value=1.0, reason="not decorated")


async def test_code_judge_returns_its_score_with_zero_usage() -> None:
    output = await longer_than.annotate(ITEMS[0], RunContext("0"))

    assert output == Output(Score(value=1.0, reason="2 words"))
    assert longer_than.deterministic
    assert longer_than.name == "longer_than"


async def test_options_reach_the_function_as_keyword_arguments() -> None:
    strict = longer_than.with_options(words=5)

    assert strict(ITEMS[0]) == Score(value=0.0, reason="2 words")
    assert longer_than(ITEMS[0]).value == 1.0


def test_unknown_options_fail_when_configured() -> None:
    with pytest.raises(TypeError):
        longer_than.with_options(characters=5)


async def test_process_judges_run_in_another_process() -> None:
    output = await worker_pid.annotate(ITEMS[0], RunContext("0"))

    assert output.value.reason != str(os.getpid())


async def test_assert_deterministic_passes_a_pure_judge() -> None:
    await assert_deterministic(longer_than, ITEMS)


async def test_assert_deterministic_fails_a_judge_that_reads_randomness() -> None:
    with pytest.raises(AssertionError):
        await assert_deterministic(coin_flip, ITEMS)


def test_spec_names_the_function_version_and_options() -> None:
    spec = longer_than.with_options(words=3).spec()

    assert spec == ComponentSpec(
        type="code_judge",
        version="1",
        params={"function": f"{__name__}:longer_than", "options": {"words": 3}},
    )
    assert build(spec)(ITEMS[0]) == Score(value=0.0, reason="2 words")


def test_build_refuses_a_spec_from_another_judge_version() -> None:
    spec = CodeJudge(longer_than.function, version="0").spec()

    with pytest.raises(ValueError, match="version"):
        build(spec)


def test_build_refuses_a_function_that_is_not_a_code_judge() -> None:
    with pytest.raises(TypeError):
        build(CodeJudge(plain_function, version="1").spec())
